"""A stand-in SIE server for testing the connection on your own computer (add-on).

It speaks the same HTTP API as SIE (/readyz, /v1/encode/<model>, /v1/score/<model>) but answers with ClaimSense's
own built-in hashing embedder and word-match reranker. It proves the wiring and the fallbacks work; it says
nothing about how good SIE's real models are. For that, run the real SIE (see addons/deploy/sie-space).

    python -m addons.fake_sie --port 8080
    then in .env:  SIE_URL=http://127.0.0.1:8080
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402


def make_app(fail: dict | None = None) -> FastAPI:
    """`fail` lets tests switch the server off: {"down": True} makes every call answer 503."""
    from claimsense.rag.embed import HashEmbedder
    from claimsense.rag.retrieval import LexicalReranker

    emb, rr = HashEmbedder(), LexicalReranker()
    state = fail if fail is not None else {}
    app = FastAPI(title="fake SIE")

    def down():
        return JSONResponse({"detail": {"code": "MODEL_LOADING", "message": "stand-in is switched off"}},
                            status_code=503, headers={"Retry-After": "1"})

    @app.get("/readyz")
    def readyz():
        return down() if state.get("down") else "ok"

    @app.post("/v1/encode/{model:path}")
    async def encode(model: str, request: Request):
        if state.get("down"):
            return down()
        body = await request.json()
        vecs = emb.embed_docs([it["text"] for it in body["items"]])
        state["encode_calls"] = state.get("encode_calls", 0) + 1
        return {"model": model, "items": [{"dense": {"dims": int(v.shape[0]), "dtype": "float32",
                                                     "values": [float(x) for x in v]}} for v in vecs]}

    @app.post("/v1/score/{model:path}")
    async def score(model: str, request: Request):
        if state.get("down"):
            return down()
        body = await request.json()
        items = body["items"]

        class _C:  # LexicalReranker reads .title and .body
            def __init__(self, text):
                self.title, self.body = "", text

        sc = rr.score(body["query"]["text"], [_C(it["text"]) for it in items])
        # real cross-encoders return logits; send logits so the connector's 0..1 squash is exercised
        logits = [(s - 0.5) * 10 for s in sc]
        order = sorted(range(len(items)), key=lambda i: -logits[i])
        state["score_calls"] = state.get("score_calls", 0) + 1
        return {"model": model, "scores": [{"item_id": items[i].get("id", str(i)), "score": logits[i], "rank": r}
                                           for r, i in enumerate(order)]}

    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args(argv)
    import uvicorn

    uvicorn.run(make_app(), host="127.0.0.1", port=a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
