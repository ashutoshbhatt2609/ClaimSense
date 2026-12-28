"""Turn whatever HR uploads (PDF, Word, Excel, CSV, Markdown, plain text) into a list of structural blocks."""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
import zipfile
from dataclasses import dataclass

SUPPORTED = {".pdf": "pdf", ".docx": "docx", ".md": "md", ".markdown": "md", ".txt": "txt",
             ".xlsx": "xlsx", ".csv": "csv"}


class ExtractionError(ValueError):
    pass


class NoTextError(ExtractionError):
    """The file opens, but has no text in it: usually a scan."""


@dataclass
class Block:
    kind: str            # heading | text
    text: str
    level: int = 0


# ---------------------------------------------------------------------------------------------------------------
def detect_type(filename: str, data: bytes) -> str:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    kind = SUPPORTED.get(ext)
    if not kind:
        raise ExtractionError(f"Unsupported file type '{ext or filename}'. Upload PDF, DOCX, XLSX, CSV, MD or TXT.")
    if kind == "pdf" and not data.startswith(b"%PDF"):
        raise ExtractionError("The file does not look like a PDF")
    if kind in ("docx", "xlsx") and not data.startswith(b"PK"):
        raise ExtractionError(f"The file does not look like a {kind.upper()} document")
    if kind in ("md", "txt", "csv") and b"\x00" in data[:4096]:
        raise ExtractionError("The file looks binary, not text")
    return kind


def extract(filename: str, data: bytes) -> tuple[str, list[Block]]:
    kind = detect_type(filename, data)
    fn = {"pdf": _pdf, "docx": _docx, "xlsx": _xlsx, "csv": _csv, "md": _markdown, "txt": _plain}[kind]
    blocks = fn(data)
    if not any(b.kind == "text" and b.text.strip() for b in blocks):
        raise NoTextError("No readable text was found. If this is a scanned PDF, upload a text-based copy.")
    return kind, blocks


# ---------------------------------------------------------------------------------------------------------------
def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


_NUMBERED = re.compile(r"^(?:(?:section|clause|article|part)\s+)?(\d+(?:\.\d+)*|[A-Z]{2,8}-\d+(?:\.\d+)*)[.):]?\s+(\S.*)$",
                       re.I)
_BULLET = re.compile(r"^\s*(?:[-*•▪◦●–]|\(?[a-z0-9]{1,2}[.)])\s+")
_SMALL = {"a", "an", "and", "the", "of", "for", "to", "in", "on", "at", "by", "or", "with", "from", "per"}


def _heading_level(line: str, prev: str | None = None) -> int:
    """0 if the line is body text, else a heading level guessed from numbering or casing.

    ``prev`` is the previous non-empty line (None at a paragraph start). A Title Case line only counts as a heading
    when it starts a paragraph, so a wrapped PDF line such as "Bengaluru, Mumbai" is not mistaken for one.
    """
    s = line.strip()
    if not s or len(s) > 90 or s.endswith((".", ",", ";")) or "₹" in s:
        return 0
    words = s.split()
    m = _NUMBERED.match(s)
    if m and len(words) <= 14 and m.group(2)[:1].isupper() and not re.search(r"\d{3,}", m.group(2)):
        num = m.group(1)
        return 1 + num.count(".") if num[0].isdigit() else 2
    starts_paragraph = prev is None or prev.rstrip().endswith((".", ":", "!", "?"))
    if s.isupper() and re.search(r"[A-Z]{3}", s) and len(words) <= 10 and starts_paragraph:
        return 1
    caps = [w for w in words if w[0].isalpha() and w.lower() not in _SMALL]
    if (1 <= len(words) <= 8 and caps and all(w[0].isupper() for w in caps) and not s.endswith(":")
            and "," not in s and starts_paragraph):
        return 2
    return 0


def _lines_to_blocks(lines: list[str], detect_headings: bool = True) -> list[Block]:
    blocks: list[Block] = []
    prev: str | None = None
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            blocks.append(Block("text", ""))
            prev = None
            continue
        lvl = _heading_level(line, prev) if detect_headings else 0
        prev = None if lvl else line
        if lvl:
            blocks.append(Block("heading", line.strip(), lvl))
        elif _BULLET.match(line):
            item = _BULLET.sub("", line).strip()
            blocks.append(Block("text", item if item.endswith((".", ":", ";")) else item + "."))
        else:
            blocks.append(Block("text", line.strip()))
    return blocks


# ---------------------------------------------------------------------------------------------------------------
MAX_UNZIPPED = 150 * 1024 * 1024     # Office files are zip archives; refuse "zip bombs" before parsing them
MAX_ZIP_ENTRIES = 5000
MAX_PDF_PAGES = 600


def check_office_zip(data: bytes, what: str = "file") -> None:
    """Reject a DOCX/XLSX that is not a sane zip: too many parts, or far more data inside than the upload."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
    except zipfile.BadZipFile:
        raise ExtractionError(f"The {what} is damaged or is not a real Office file") from None
    total = sum(i.file_size for i in infos)
    if len(infos) > MAX_ZIP_ENTRIES or total > MAX_UNZIPPED or (len(data) and total / len(data) > 200):
        raise ExtractionError(f"The {what} expands to far more data than it contains, so it was not opened")


def pdf_pages(data: bytes) -> list[str]:
    """The text inside a PDF, page by page. A scanned page is empty."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionError("The PDF is password-protected. Upload an unprotected copy.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ExtractionError(f"The PDF has more than {MAX_PDF_PAGES} pages. Split it into separate policies.")
        return [(p.extract_text() or "") for p in reader.pages]
    except ExtractionError:
        raise
    except Exception as e:  # pypdf raises many types for malformed files
        raise ExtractionError(f"Could not read the PDF ({type(e).__name__})") from e


def _pdf(data: bytes) -> list[Block]:
    pages = pdf_pages(data)
    # drop running headers/footers (lines repeated on most pages) and page numbers
    per_page = [[ln.strip() for ln in p.splitlines()] for p in pages]
    counts = Counter(ln for page in per_page for ln in set(page) if ln)
    repeated = {ln for ln, n in counts.items() if len(per_page) >= 3 and n >= 0.6 * len(per_page)}
    lines: list[str] = []
    for page in per_page:
        for ln in page:
            if ln in repeated or re.fullmatch(r"(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?", ln, re.I):
                continue
            lines.append(ln)
        lines.append("")
    return _lines_to_blocks(lines)


def _docx(data: bytes) -> list[Block]:
    from docx import Document as Docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    check_office_zip(data, "Word document")
    try:
        doc = Docx(io.BytesIO(data))
    except Exception as e:
        raise ExtractionError(f"Could not read the Word document ({type(e).__name__})") from e
    blocks: list[Block] = []
    for el in doc.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, doc)
            text = p.text.strip()
            if not text:
                blocks.append(Block("text", ""))
                continue
            style = (p.style.name if p.style is not None else "") or ""
            m = re.match(r"Heading\s*(\d)", style)
            if style == "Title":
                blocks.append(Block("heading", text, 1))
            elif m:
                blocks.append(Block("heading", text, int(m.group(1))))
            elif "List" in style:
                blocks.append(Block("text", text if text.endswith((".", ":", ";")) else text + "."))
            else:
                bold = p.runs and all(r.bold for r in p.runs if r.text.strip())
                if bold and len(text) <= 90 and not text.endswith("."):
                    blocks.append(Block("heading", text, 2))
                else:
                    blocks += _lines_to_blocks([text], detect_headings=False)
        elif tag == "tbl":
            rows = [[c.text.strip() for c in r.cells] for r in Table(el, doc).rows]
            blocks += [Block("text", s) for s in table_sentences(rows)]
            blocks.append(Block("text", ""))
    return blocks


def _xlsx(data: bytes) -> list[Block]:
    from openpyxl import load_workbook

    check_office_zip(data, "Excel workbook")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ExtractionError(f"Could not read the Excel workbook ({type(e).__name__})") from e
    blocks: list[Block] = []
    for ws in wb.worksheets:
        rows = [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        blocks.append(Block("heading", ws.title, 2))
        blocks += [Block("text", s) for s in table_sentences(rows)]
        blocks.append(Block("text", ""))
    wb.close()
    return blocks


def _csv(data: bytes) -> list[Block]:
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(_decode(data)))]
    rows = [r for r in rows if any(r)]
    return [Block("heading", "Table", 2)] + [Block("text", s) for s in table_sentences(rows)]


def _markdown(data: bytes) -> list[Block]:
    blocks: list[Block] = []
    for raw in _decode(data).splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)$", raw.strip())
        if m:
            blocks.append(Block("heading", m.group(2).strip(), len(m.group(1))))
        elif raw.strip().startswith("|") and raw.strip().endswith("|"):
            cells = [c.strip() for c in raw.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                blocks.append(Block("text", " | ".join(cells)))
        else:
            blocks += _lines_to_blocks([raw], detect_headings=False)
    if not any(b.kind == "heading" for b in blocks):
        return _plain(data)
    return blocks


def _plain(data: bytes) -> list[Block]:
    return _lines_to_blocks(_decode(data).splitlines())


# ---------------------------------------------------------------------------------------------------------------
_MONEY_HEAD = re.compile(r"₹|\brs\b|\binr\b|amount|cap|limit|allowance|rate|fare|cost|per diem|reimburs|budget|ceiling",
                         re.I)
_NOT_MONEY_HEAD = re.compile(r"\bkm\b|days?\b|nights?\b|hours?\b|%|count|number|\bno\.|years?\b|months?\b|class", re.I)


def inr(value: float) -> str:
    """Format a number the Indian way: 100000 -> ₹1,00,000."""
    neg, n = value < 0, abs(value)
    whole, frac = divmod(round(n * 100), 100)
    s = str(int(whole))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        s = f"{head},{tail}"
    return f"{'-' if neg else ''}₹{s}" + (f".{frac:02d}" if frac else "")


def _cell(header: str, value: str) -> str:
    v = value.strip()
    num = re.fullmatch(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)", v, re.I)
    explicit = re.search(r"₹|\brs\.?\b|\binr\b", header, re.I)
    if num and (explicit or (_MONEY_HEAD.search(header) and not _NOT_MONEY_HEAD.search(header))):
        return inr(float(num.group(1).replace(",", "")))
    return v


def table_sentences(rows: list[list[str]]) -> list[str]:
    """Render a table as sentences so it can be retrieved and quoted: one sentence per row."""
    if not rows:
        return []
    if len(rows) == 1:
        return [" | ".join(c for c in rows[0] if c) + "."]
    header = [h or f"Column {i + 1}" for i, h in enumerate(rows[0])]
    label_kind = header[0].strip().lower()
    out = []
    for row in rows[1:]:
        cells = row + [""] * (len(header) - len(row))
        if not any(cells[1:]):
            out.append(cells[0].rstrip(".") + ".")
            continue
        who = cells[0]
        if re.search(r"grade|band|level", label_kind) and who and not re.search(r"grade|band|level", who, re.I):
            who = f"grade {who}"
        parts = [f"{h.strip()} is {_cell(h, c)}" for h, c in zip(header[1:], cells[1:]) if c.strip()]
        lead = f"For {who}, " if who else ""
        out.append(lead + "; ".join(parts) + ".")
    return out
