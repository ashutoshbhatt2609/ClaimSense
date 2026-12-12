"""Split extracted blocks into clause-sized sections.

Two inputs are understood:
* the structured ClaimSense format (``## TRV-3.1 | Hotel stay`` plus optional ``applies:`` / ``supersedes:`` lines),
  where HR states applicability explicitly; and
* ordinary HR documents (numbered or styled headings, paragraphs, bullets, tables), where applicability is
  inferred later by the annotator.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .extract import Block

_KEYED = re.compile(r"^([A-Z]{2,8}-[A-Za-z0-9.\-]+)\s*[|:–—]\s*(.+)$")
_KEYED_SPACE = re.compile(r"^([A-Z]{2,8}-\d+(?:\.\d+)*[A-Z]?)\s+(.+)$")
_NUMBERED = re.compile(r"^(?:(?:section|clause|article|part)\s+)?(\d+(?:\.\d+)*)[.):]?\s+(.+)$", re.I)
_META = re.compile(r"^(policy|version|code|title|effective|owner)\s*:\s*(.+)$", re.I)

MAX_CHARS = 1400
TARGET_CHARS = 900


@dataclass
class Section:
    title: str
    body: str
    key: str | None = None            # explicit id from the heading (TRV-3.1) or section number (3.1)
    numbered: bool = False            # key is a bare section number that needs the document prefix
    path: list[str] = field(default_factory=list)
    explicit: dict = field(default_factory=dict)   # applies/supersedes given in the document itself


@dataclass
class ParsedDoc:
    title: str
    meta: dict
    sections: list[Section]
    structured: bool


def _split_heading(text: str) -> tuple[str | None, bool, str]:
    t = text.strip().strip("#").strip()
    m = _KEYED.match(t) or _KEYED_SPACE.match(t)
    if m:
        return m.group(1), False, m.group(2).strip()
    m = _NUMBERED.match(t)
    if m and m.group(2)[:1].isalpha():
        return m.group(1), True, m.group(2).strip().rstrip(":")
    return None, False, t


def _parse_applies(line: str) -> dict:
    out = {}
    for part in line.split(":", 1)[1].split(";"):
        if "=" not in part:
            continue
        k, v = (x.strip().lower() for x in part.split("=", 1))
        if k in ("grade", "grades"):
            out["grades"] = v
        elif k in ("city", "tier", "tiers"):
            out["tiers"] = v
        elif k in ("claim", "category"):
            out["category"] = v.split(",")[0].strip()
    return out


def _chunk(body: str) -> list[str]:
    if len(body) <= MAX_CHARS:
        return [body]
    sents = re.split(r"(?<=[.!?])\s+", body)
    chunks, cur = [], ""
    for s in sents:
        if cur and len(cur) + len(s) > TARGET_CHARS:
            chunks.append(cur.strip())
            cur = ""
        cur += " " + s
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def segment(blocks: list[Block], fallback_title: str) -> ParsedDoc:
    meta: dict[str, str] = {}
    title = ""
    sections: list[Section] = []
    path: list[tuple[int, str]] = []
    cur: Section | None = None
    lines: list[str] = []
    preamble: list[str] = []
    structured = False
    seen_heading = False

    def close():
        nonlocal cur, lines
        if cur is not None:
            body = " ".join(" ".join(lines).split())
            if body:
                parts = _chunk(body)
                for i, part in enumerate(parts):
                    s = Section(cur.title if len(parts) == 1 else f"{cur.title} (part {i + 1})", part,
                                cur.key if i == 0 else (f"{cur.key}-p{i + 1}" if cur.key else None),
                                cur.numbered, list(cur.path), dict(cur.explicit) if i == 0 else {})
                    if i:
                        s.explicit = {k: v for k, v in cur.explicit.items() if k != "supersedes"}
                    sections.append(s)
        cur, lines = None, []

    for b in blocks:
        if b.kind == "heading":
            text = b.text.strip()
            first = not seen_heading and not preamble and not meta
            if not seen_heading and (b.level == 1 or first) and not _KEYED.match(text) and not _NUMBERED.match(text):
                title = text
                seen_heading = True
                path = [(1, text)]
                continue
            seen_heading = True
            close()
            key, numbered, heading = _split_heading(text)
            if key and not numbered and "|" in text:
                structured = True
            path = [(lv, t) for lv, t in path if lv < b.level]
            cur = Section(heading, "", key, numbered, [t for _, t in path])
            path.append((b.level, heading))
            continue
        line = b.text.strip()
        if not line:
            continue
        low = line.lower()
        if cur is None:
            m = _META.match(line)
            if m and len(line) < 120:
                meta[m.group(1).lower()] = m.group(2).strip()
            else:
                preamble.append(line)
            continue
        if low.startswith("applies:"):
            cur.explicit.update(_parse_applies(line))
            structured = True
        elif low.startswith("supersedes:"):
            cur.explicit["supersedes"] = [s.strip() for s in line.split(":", 1)[1].split(",") if s.strip()]
            structured = True
        elif low.startswith("effective:") and len(line) < 80:
            cur.explicit["effective_from"] = line.split(":", 1)[1].strip()
        else:
            lines.append(line)
    close()

    intro = " ".join(" ".join(preamble).split())
    if len(intro) >= 60 and sections:
        sections.insert(0, Section("Overview", intro))
    elif intro and title and not sections:
        sections.append(Section(title, intro))
    if not sections and intro:
        # no headings at all: fixed-size chunks titled by their first words
        for i, part in enumerate(_chunk(intro) if len(intro) > MAX_CHARS else [intro]):
            words = re.sub(r"[^\w\s-]", "", part).split()[:8]
            sections.append(Section(" ".join(words) or f"Part {i + 1}", part))
    return ParsedDoc(meta.get("title") or title or fallback_title, meta, sections, structured)
