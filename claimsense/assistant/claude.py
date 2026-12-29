"""Claude, through Anthropic's official Python SDK. Used when LLM_PROVIDER=claude; Gemini stands behind it.

Claude is asked in five places only: reading a policy PDF into clauses, checking a new claim for HR, looking up on the web
whether the business on that claim's bill exists, reading a receipt into the claim form, and chat questions that the saved
answers and the limits table cannot settle.

The small model (Haiku) answers simple questions and reads receipts, without thinking first. The strong model (Opus)
does the rest. It always thinks, and its thinking counts towards max_tokens, so its limits are far larger than the
answers. If Opus declines a request, `fallbacks="default"` lets Anthropic retry it on another Claude model in the same
call (it is then costed here at the Opus price).

Signing in: ANTHROPIC_API_KEY, or on a developer's own computer the browser sign-in of `ant auth login`.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time

from ..rag.text import est_tokens
from .llm import LLMResult, LLMUnavailable
from .quota import Quota, QuotaExceeded, retry_after

_CITE = re.compile(r"\b[A-Z]{2,8}-[\w.\-]+\b")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_HAS_FALLBACK = ("claude-opus-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-5")

ANSWER = {"type": "object", "additionalProperties": False, "required": ["answer", "citations"],
          "properties": {"answer": {"type": "string"}, "citations": {"type": "array", "items": {"type": "string"}}}}


# The grounding check withholds an answer with a figure that no cited clause contains, so a worked-out one would be lost.
PRINTED_FIGURES = ("\nUse only figures printed in the clauses. Never add one you worked out, such as a total or a difference: "
                   "give the printed figures side by side.")


class ClaudeFailed(LLMUnavailable):
    """Claude replied, but not with something usable. `tokens` were still paid for."""

    def __init__(self, why: str, tokens: tuple[int, int] = (0, 0)):
        super().__init__(why)
        self.tokens = tokens
        self.reason = _STOPPED.get(why, "Claude's reply could not be used. Use Re-run to try again")


def _unavailable(e: Exception, model: str, kind: type[LLMUnavailable] = LLMUnavailable) -> LLMUnavailable:
    """An SDK error as ours: the short cause for the log, and in `reason` what HR can do about it."""
    import anthropic

    status = getattr(e, "status_code", None)
    said = getattr(e, "body", None)
    said = said.get("error", said) if isinstance(said, dict) else {}
    said = " ".join(str(said.get("message") or "").split())[:200] if isinstance(said, dict) else ""
    if status == 401 or isinstance(e, TypeError):                 # the SDK raises TypeError when there is no key at all
        reason = "the Claude API key is missing or not accepted. Check ANTHROPIC_API_KEY on the server"
    elif status == 402:
        reason = "the Claude account has a billing problem. Check it in the Claude Console"
    elif status == 429:
        reason = "the Claude account is over its request or spend limit. Wait a minute, then use Re-run"
    elif status in (400, 403, 404, 413):
        reason = f"Claude refused the request for {model} (error {status})" + (f": {said}" if said else "")
    elif isinstance(e, anthropic.APITimeoutError):
        reason = "Claude took too long to reply. Use Re-run to try again"
    elif isinstance(e, anthropic.APIConnectionError):
        reason = "the server could not reach Claude. Use Re-run to try again"
    elif isinstance(e, anthropic.APIStatusError):
        reason = "Claude is busy right now. Wait a few minutes, then use Re-run"
    else:
        reason = "the connection to Claude broke. Use Re-run to try again"
    out = kind(f"HTTP {status}" + (f": {said}" if said else "") if status else type(e).__name__)
    out.reason = reason.rstrip(".")
    return out


_STOPPED = {"max_tokens": "the policy is too long for one reply. Split it into separate files",
            "took too long": "Claude took too long to finish. Use Re-run to try again, or split the file",
            "refusal": "Claude declined to read it"}


class ClaudeLLM:
    name = "claude"

    def __init__(self, api_key: str = "", max_concurrency: int = 32, timeout: float = 20.0, per_minute: int = 0,
                 sdk=None):
        import anthropic
        import httpx2

        # The SDK drops a connection after 5 idle seconds, and opening the next one makes someone wait about 0.15 s more.
        pool = httpx2.Limits(max_connections=max_concurrency, max_keepalive_connections=max_concurrency, keepalive_expiry=60)
        self.sdk = sdk or anthropic.Anthropic(api_key=api_key or None, max_retries=1,
                                              timeout=anthropic.Timeout(timeout, connect=5.0),
                                              http_client=anthropic.DefaultHttpxClient(limits=pool))
        self.slots = threading.BoundedSemaphore(max_concurrency)
        self.quota = Quota(per_minute)

    # ------------------------------------------------------------------ one request
    def _call(self, system: str, content, model: str, max_tokens: int, effort: str = "low", schema: dict | None = None,
              timeout: float | None = None, deadline: float | None = None, tools: list | None = None):
        """(text, tokens in, tokens out, how many of those in were written to or read from the prompt cache). `timeout` is how long to wait for a reply. With `deadline` the reply is streamed,
        for long ones: it may take that many seconds in all. With `tools` the whole reply is returned in place of its text."""
        import anthropic

        small = model.startswith("claude-haiku")
        request = {"model": model, "max_tokens": max_tokens, "system": system,
                   "messages": [{"role": "user", "content": content}],
                   "output_config": {"effort": effort} | ({"format": {"type": "json_schema", "schema": schema}} if schema else {})}
        if small:
            request["thinking"] = {"type": "disabled"}
        if model.startswith(_HAS_FALLBACK):
            request |= {"betas": [_FALLBACK_BETA], "fallbacks": "default"}
        if timeout:
            request["timeout"] = timeout
        if tools:
            request["tools"] = tools

        if not self.slots.acquire(timeout=10):          # back-pressure: never queue forever behind a slow provider
            raise LLMUnavailable("too many model calls in flight")
        try:
            self.quota.take(model)
            messages = self.sdk.beta.messages
            reply = self._stream(messages, request, deadline) if deadline else messages.create(**request)
        except LLMUnavailable:
            raise
        except anthropic.RateLimitError as e:
            self.quota.over(model, retry_after(e.response))
            raise _unavailable(e, model, QuotaExceeded) from None
        except Exception as e:  # noqa: BLE001  (an error status, network, timeout, or not signed in)
            raise _unavailable(e, model) from None
        finally:
            self.slots.release()
        self.quota.ok(model)
        used = reply.usage
        tokens = (used.input_tokens + (used.cache_creation_input_tokens or 0) + (used.cache_read_input_tokens or 0),
                  used.output_tokens)
        if reply.stop_reason != "end_turn":             # refusal, max_tokens, schema_enforcement_failed: do not use it
            raise ClaudeFailed(str(reply.stop_reason), tokens)
        text = "".join(b.text for b in reply.content if b.type == "text")
        if not text.strip():
            raise ClaudeFailed("empty reply", tokens)
        return (reply if tools else text), *tokens, {"written": used.cache_creation_input_tokens or 0,
                                                     "read": used.cache_read_input_tokens or 0}

    @staticmethod
    def _stream(messages, request: dict, deadline: float):
        end = time.monotonic() + deadline
        with messages.stream(**request) as stream:
            for _ in stream:
                if time.monotonic() > end:
                    so_far = stream.current_message_snapshot
                    written = "".join(b.text for b in so_far.content if b.type == "text")
                    raise ClaudeFailed("took too long", (so_far.usage.input_tokens, est_tokens(written)))
            return stream.get_final_message()

    @staticmethod
    def _file(data: bytes, mime: str) -> dict:
        return {"type": "document" if mime == "application/pdf" else "image",
                "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}

    @staticmethod
    def _json(text: str) -> str:
        """The JSON object in a reply written without a schema (it may come inside a code fence)."""
        a, b = text.find("{"), text.rfind("}")
        return text[a:b + 1] if 0 <= a < b else text

    # ------------------------------------------------------------------ interface used by the app
    def generate(self, system: str, user: str, model: str, **_) -> LLMResult:
        """A chat answer."""
        limit = 600 if model.startswith("claude-haiku") else 6000
        text, pt, ot, _ = self._call(system + PRINTED_FIGURES, user, model, limit, schema=ANSWER)
        try:
            obj = json.loads(text)
            answer, cites = str(obj["answer"]), [str(c) for c in obj["citations"]]
        except (json.JSONDecodeError, KeyError, TypeError):
            answer, cites = text, _CITE.findall(text)
        if not answer.strip():
            raise ClaudeFailed("empty answer", (pt, ot))
        return LLMResult(answer, cites, model, pt, ot, [{"model": model, "in": pt, "out": ot}])

    def complete(self, system: str, user: str, model: str, max_tokens: int = 1024) -> tuple[str, int, int]:
        """Raw JSON completion, used to tag uploaded Word, Excel and text policies."""
        text, pt, ot, _ = self._call(system, user, model, max_tokens, timeout=60)
        return self._json(text), pt, ot

    def read_file(self, system: str, user: str, model: str, data: bytes, mime: str, max_tokens: int = 300,
                  schema: dict | None = None, timeout: float | None = None, shared: str = "",
                  keep: bool = False) -> tuple:
        """Raw JSON completion about one image or PDF (receipts and bill checks). `shared` is text that other requests
        start with too, so it goes first; `keep` asks Claude to hold it for five minutes, which makes the next one cheaper."""
        if not model.startswith("claude-haiku"):
            max_tokens = max(max_tokens, 8000)          # room to think
        first = [{"type": "text", "text": shared} | ({"cache_control": {"type": "ephemeral"}} if keep else {})] if shared else []
        content = [*first, self._file(data, mime), {"type": "text", "text": user}]
        text, pt, ot, cached = self._call(system, content, model, max_tokens, "low", schema, timeout)
        return self._json(text), pt, ot, cached

    def look_up(self, system: str, user: str, model: str, searches: int = 2, timeout: float = 60) -> tuple[str, int, int]:
        """Answer with the help of a web search. Returns JSON: the reply's own object under "reply", the pages the search
        really returned under "pages", and how many searches were paid for. No schema is sent, because search results
        come with citations. A reply cannot pause for long with so few searches, so a paused one counts as failed."""
        tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": searches,
                "user_location": {"type": "approximate", "country": "IN"}}
        reply, pt, ot, _ = self._call(system, user, model, 1000 if model.startswith("claude-haiku") else 8000,
                                   "medium", timeout=timeout, tools=[tool])
        pages = {}
        for block in reply.content:
            if block.type == "web_search_tool_result" and isinstance(block.content, list):     # an error is not a list
                pages |= {r.url: r.title for r in block.content}
        used = getattr(reply.usage, "server_tool_use", None)
        try:
            said = json.loads(self._json("".join(b.text for b in reply.content if b.type == "text")))
        except json.JSONDecodeError:
            said = {}
        return json.dumps({"reply": said, "pages": pages, "searches": used.web_search_requests if used else 0}), pt, ot

    def read_policy(self, system: str, user: str, model: str, data: bytes, schema: dict,
                    deadline: float) -> tuple[str, int, int]:
        """A whole policy PDF, answered with every clause in it. Takes minutes, so the reply is streamed."""
        content = [self._file(data, "application/pdf"), {"type": "text", "text": user}]
        return self._call(system, content, model, 64000, "medium", schema, timeout=120, deadline=deadline)[:3]
