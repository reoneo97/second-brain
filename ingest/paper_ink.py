#!/usr/bin/env python3
"""paper_ink — turn what you write on papers (iPad Pencil, highlights, photos) into vault notes.

Spec: "iPad research and remote work setup" (Claude Doc) → Handwritten notes pipeline.
Runs on the home Mac. Reads three sources, writes into the second-brain vault (notes/):

  library  iCloud Drive/Papers/**.pdf — highlights + comments → ## Highlights,
           pages with pen strokes → transcribed into ## Handwritten notes
  inbox    iCloud Drive/Paper Notes Inbox — photos / GoodNotes / Notability exports,
           transcribed once, then moved to processed/
  zotero   (optional) pen + highlight annotations in Zotero's reader

Each paper maps to ONE `type: paper` note (in knowledge/ or _inbox/), found by an
earlier paper-ink block, zotero key, arXiv id or title — so it survives /librarian
moves. Otherwise a new note is made in _inbox/ from the vault's paper template.
Only text between paper-ink markers is ever rewritten. It makes no flashcards: that
is EchoVault's job (`--generate` just asks EchoVault to run now).

    python paper_ink.py init                 # write ~/.config/paper-ink/config.toml
    python paper_ink.py ingest --dry-run     # list each page and the note it would go to
    python paper_ink.py ingest               # transcribe + write
    python paper_ink.py ingest --generate    # ... then ask EchoVault to card updated notes
    python paper_ink.py ingest --reprocess --only library
    python paper_ink.py status
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Iterable, Protocol

import warnings

try:
    import pymupdf
except ImportError:  # pragma: no cover
    sys.exit("paper_ink needs PyMuPDF: pip install -r requirements.txt")

# PyMuPDF 2.x warns on every markup/ink annotation read; harmless, and it floods the cron log
warnings.filterwarnings("ignore", message="Annot.rect: using annot bounds")

# ── Config ────────────────────────────────────────────────────────────────────

CONFIG_PATH = Path(os.environ.get("PAPER_INK_CONFIG", "~/.config/paper-ink/config.toml")).expanduser()
ICLOUD = "~/Library/Mobile Documents/com~apple~CloudDocs"

DEFAULT_CONFIG = f'''# paper-ink config — see second-brain/ingest/README.md
# The second-brain knowledge vault (second-brain/notes)
vault = "{{vault}}"
# Your paper PDFs (iCloud Drive/Papers). Right-click it in Finder > Keep Downloaded.
library = "{ICLOUD}/Papers"
# Photos of paper notes + GoodNotes/Notability PDF exports
inbox = "{ICLOUD}/Paper Notes Inbox"
# Which sources to read. Add "zotero" to also read Zotero's pen annotations.
sources = ["library", "inbox"]

# Claude access:
#   "claude-cli" uses your logged-in Claude Code (claude -p) and counts against your plan
#   "api"        uses the Anthropic API (ant auth login, or ANTHROPIC_API_KEY), billed per page
backend = "claude-cli"
model = "claude-opus-5-5"
effort = "medium"

# echo-vault checkout, for `ingest --generate` (leave empty to skip)
echovault_repo = ""

# Zotero (only used when "zotero" is in sources)
zotero_dir = "~/Zotero"
'''


@dataclasses.dataclass
class Config:
    vault: Path
    library: Path
    inbox: Path
    sources: list[str]
    backend: str = "claude-cli"
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    echovault_repo: Path | None = None
    zotero_dir: Path = Path("~/Zotero").expanduser()
    state_dir: Path = Path("~/.local/state/paper-ink").expanduser()

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        if not path.exists():
            sys.exit(f"No config at {path}. Run: python paper_ink.py init")
        raw = tomllib.loads(path.read_text())
        exp = lambda v: Path(v).expanduser() if v else None  # noqa: E731
        cfg = cls(
            vault=exp(raw["vault"]),
            library=exp(raw.get("library", f"{ICLOUD}/Papers")),
            inbox=exp(raw.get("inbox", f"{ICLOUD}/Paper Notes Inbox")),
            sources=list(raw.get("sources", ["library", "inbox"])),
            backend=raw.get("backend", "claude-cli"),
            model=raw.get("model", "claude-opus-5-5"),
            effort=raw.get("effort", "medium"),
            echovault_repo=exp(raw.get("echovault_repo", "")),
            zotero_dir=exp(raw.get("zotero_dir", "~/Zotero")),
            state_dir=exp(raw.get("state_dir", "~/.local/state/paper-ink")),
        )
        if not (cfg.vault / "knowledge").is_dir():
            sys.exit(f"vault = {cfg.vault} has no knowledge/ folder — point it at second-brain/notes")
        unknown = set(cfg.sources) - {"library", "inbox", "zotero"}
        if unknown:
            sys.exit(f"Unknown sources in config: {sorted(unknown)}")
        if cfg.backend not in ("api", "claude-cli"):
            sys.exit(f'backend must be "api" or "claude-cli", not {cfg.backend!r}')
        return cfg


# ── Small helpers ─────────────────────────────────────────────────────────────

ARXIV_RE = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?![\d])")
CAMERA_NAME_RE = re.compile(r"^(IMG|DSC|PXL|Photo|Scan|Screenshot|Image|Untitled)[\s_-]?[\d\s_-]*", re.I)
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
PAGE_HEIGHT_PX = 2200


def today() -> str:
    return dt.date.today().isoformat()


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sha(*parts: object) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode())
    return h.hexdigest()[:16]


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def slugify(s: str, n: int = 60) -> str:
    s = re.sub(r"[^\w\s.-]", "", s).strip()
    s = re.sub(r"\s+", "-", s)
    return s[:n].strip("-.") or "paper"


def safe_filename(title: str) -> str:
    s = re.sub(r'[\\/:*?"<>|#^\[\]]', "", title).strip()
    return re.sub(r"\s+", " ", s)[:100] or "Untitled paper"


def clean_text(s: str) -> str:
    s = re.sub(r"(\w)-\n(\w)", r"\1\2", s)  # rejoin hyphenated line breaks
    return re.sub(r"\s+", " ", s).strip()


def atomic_write(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)
    os.replace(tmp, path)


def arxiv_title(arxiv_id: str) -> str | None:
    """Title from the arXiv API (only the id is sent)."""
    url = f"https://export.arxiv.org/api/query?id_list={arxiv_id}"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            root = ET.fromstring(r.read())
    except Exception:
        return None
    ns = {"a": "http://www.w3.org/2005/Atom"}
    t = root.find("a:entry/a:title", ns)
    title = clean_text(t.text or "") if t is not None else ""
    return title if title and title.lower() != "error" else None


def first_page_title(doc: "pymupdf.Document") -> str | None:
    """Largest-font text in the top half of page 1 — a decent guess for most papers."""
    if doc.page_count == 0:
        return None
    page = doc[0]
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for sp in line["spans"]:
                if sp["text"].strip() and sp["bbox"][1] < page.rect.height / 2:
                    spans.append((round(sp["size"], 1), sp["text"].strip()))
    if not spans:
        return None
    biggest = max(s for s, _ in spans)
    title = clean_text(" ".join(t for s, t in spans if s == biggest))
    return title[:200] if len(title) > 3 else None


# ── What a source yields ──────────────────────────────────────────────────────

@dataclasses.dataclass
class Highlight:
    page: int
    y: float
    text: str        # highlighted passage ("" for a plain comment)
    comment: str     # your comment on it ("" if none)


@dataclasses.dataclass
class InkPage:
    """One page with handwriting, ready to render + transcribe."""
    src: str                      # "library" | "zotero" | "inbox:<filename>"
    page: int                     # 1-based
    ink_hash: str                 # changes when the ink changes → page is redone
    printed_text: str             # the paper's own text on that page ("" for photos)
    render: Callable[[], tuple[bytes, bytes, list[float]]]  # → (page_jpg, ink_jpg, ink_bbox 0..1)
    image_stem: str               # e.g. "p003" → p003-ink.jpg / p003-page.jpg


@dataclasses.dataclass
class Paper:
    key: str                      # "arxiv:2106.09685" | "file:<stem>" | "zotero:<KEY>" | "inbox:<title>"
    title: str | None
    arxiv_id: str | None
    url: str | None
    source_file: Path
    zotero_key: str | None = None
    highlights: list[Highlight] | None = None   # None = this source has no say over highlights
    pages: list[InkPage] = dataclasses.field(default_factory=list)
    title_from_claude: bool = False             # inbox photo with a camera name: Claude reads the title
    kind: str = "paper"                          # "paper" | "note" (inbox only, decided by Claude)
    on_done: Callable[[], None] | None = None    # e.g. move inbox file to processed/

    @property
    def slug(self) -> str:
        return self.arxiv_id or slugify(self.title or self.source_file.stem)


# ── Source: Papers/ PDFs ──────────────────────────────────────────────────────

TEXT_MARKUP = {pymupdf.PDF_ANNOT_HIGHLIGHT, pymupdf.PDF_ANNOT_UNDERLINE,
               pymupdf.PDF_ANNOT_SQUIGGLY, pymupdf.PDF_ANNOT_STRIKE_OUT}
COMMENTS = {pymupdf.PDF_ANNOT_TEXT, pymupdf.PDF_ANNOT_FREE_TEXT}


def _markup_text(page: "pymupdf.Page", annot: "pymupdf.Annot") -> str:
    v = annot.vertices or []
    quads = [pymupdf.Quad(v[i:i + 4]) for i in range(0, len(v) - 3, 4)]
    if not quads:
        return clean_text(page.get_textbox(annot.rect))
    return clean_text(" ".join(page.get_textbox(q.rect) for q in quads))


def _render_pdf_page(path: Path, pno: int, ink_rects: list, extra_ink=None):
    """Render a page with its annotations, plus a crop around the ink."""
    def render() -> tuple[bytes, bytes, list[float]]:
        with pymupdf.open(path) as doc:
            page = doc[pno]
            if extra_ink:  # zotero: ink lives in Zotero's DB, draw it on a throwaway copy
                extra_ink(page)
            r = page.rect
            zoom = PAGE_HEIGHT_PX / r.height
            full = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), annots=True)
            box = pymupdf.Rect(ink_rects[0]) if ink_rects else pymupdf.Rect(r)
            for x in ink_rects[1:]:
                box |= x
            box = (box + (-24, -24, 24, 24)) & r
            if box.is_empty:
                box = pymupdf.Rect(r)
            crop_zoom = max(zoom, min(4.0, 1600 / max(box.width, box.height)))
            crop = page.get_pixmap(matrix=pymupdf.Matrix(crop_zoom, crop_zoom), clip=box, annots=True)
            bbox = [round(box.x0 / r.width, 4), round(box.y0 / r.height, 4),
                    round(box.x1 / r.width, 4), round(box.y1 / r.height, 4)]
            return full.tobytes("jpg", jpg_quality=82), crop.tobytes("jpg", jpg_quality=85), bbox
    return render


def scan_library(cfg: Config, state: "State", reprocess: bool, report: "Report") -> list[Paper]:
    papers: list[Paper] = []
    if not cfg.library.is_dir():
        report.warn(f"library folder not found: {cfg.library}")
        return papers
    for f in sorted(cfg.library.rglob("*")):
        if f.name.endswith(".pdf.icloud") or (f.name.startswith(".") and f.name.endswith(".icloud")):
            report.not_downloaded.append(f)
            continue
        if f.suffix.lower() != ".pdf" or f.name.startswith("."):
            continue
        st = f.stat()
        fsig = sha(st.st_size, st.st_mtime_ns)
        if not reprocess and state.files.get(str(f)) == fsig:
            continue
        try:
            paper = read_library_pdf(f, state)
        except Exception as e:  # a corrupt / half-synced PDF must not stop the run
            report.warn(f"could not read {f.name}: {e}")
            continue
        paper.on_done = (lambda f=f, fsig=fsig: state.files.__setitem__(str(f), fsig))
        papers.append(paper)
    return papers


def read_library_pdf(f: Path, state: "State") -> Paper:
    m = ARXIV_RE.search(f.stem)
    arxiv_id = m.group(1) if m else None
    key = f"arxiv:{arxiv_id}" if arxiv_id else f"file:{f.stem}"
    highlights: list[Highlight] = []
    pages: list[InkPage] = []
    with pymupdf.open(f) as doc:
        for pno, page in enumerate(doc):
            ink_rects, ink_sig = [], []
            for a in page.annots() or []:
                t = a.type[0]
                comment = clean_text(a.info.get("content", "") or "")
                if t in TEXT_MARKUP:
                    text = _markup_text(page, a)
                    if text or comment:
                        highlights.append(Highlight(pno + 1, a.rect.y0, text, comment))
                elif t in COMMENTS and comment:
                    highlights.append(Highlight(pno + 1, a.rect.y0, "", comment))
                elif t == pymupdf.PDF_ANNOT_INK:
                    ink_rects.append(pymupdf.Rect(a.rect))
                    ink_sig.append((a.vertices, a.border.get("width")))
                    if comment:
                        highlights.append(Highlight(pno + 1, a.rect.y0, "", comment))
            if ink_rects:
                pages.append(InkPage(
                    src="library", page=pno + 1, ink_hash=sha(ink_sig),
                    printed_text=page.get_text()[:6000],
                    render=_render_pdf_page(f, pno, ink_rects), image_stem=f"p{pno + 1:03d}"))
        title = state.papers.get(key, {}).get("title")
        if not title and (highlights or pages):  # only look a title up for papers you've marked
            title = (arxiv_title(arxiv_id) if arxiv_id else None) or first_page_title(doc) or f.stem
    url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None
    return Paper(key=key, title=title, arxiv_id=arxiv_id, url=url, source_file=f,
                 highlights=highlights, pages=pages)


# ── Source: Paper Notes Inbox ─────────────────────────────────────────────────

def _image_page(path: Path, tmp: Path) -> Callable[[], tuple[bytes, bytes, list[float]]]:
    def render() -> tuple[bytes, bytes, list[float]]:
        src = path
        if path.suffix.lower() in (".heic", ".heif"):  # PyMuPDF can't read HEIC; macOS sips can
            src = tmp / (path.stem + ".jpg")
            subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", str(src)],
                           check=True, capture_output=True)
        with pymupdf.open(src) as img:
            page = img[0]
            long_edge = max(page.rect.width, page.rect.height)
            zoom = min(1.0, 2400 / long_edge) if long_edge else 1.0
            jpg = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpg", jpg_quality=85)
        return jpg, jpg, [0.0, 0.0, 1.0, 1.0]
    return render


def _pdf_export_page(path: Path, pno: int) -> Callable[[], tuple[bytes, bytes, list[float]]]:
    def render() -> tuple[bytes, bytes, list[float]]:
        with pymupdf.open(path) as doc:
            page = doc[pno]
            zoom = PAGE_HEIGHT_PX / page.rect.height
            jpg = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), annots=True).tobytes("jpg", jpg_quality=85)
        return jpg, jpg, [0.0, 0.0, 1.0, 1.0]
    return render


def scan_inbox(cfg: Config, report: "Report", tmp: Path) -> list[Paper]:
    papers: list[Paper] = []
    if not cfg.inbox.is_dir():
        report.warn(f"inbox folder not found: {cfg.inbox}")
        return papers
    processed = cfg.inbox / "processed"
    for f in sorted(cfg.inbox.iterdir()):
        if f.name.endswith(".icloud"):
            report.not_downloaded.append(f)
            continue
        ext = f.suffix.lower()
        if not f.is_file() or f.name.startswith(".") or (ext not in IMAGE_EXT and ext != ".pdf"):
            continue
        camera = bool(CAMERA_NAME_RE.match(f.stem))
        title = None if camera else f.stem.replace("_", " ").strip()
        m = ARXIV_RE.search(f.stem)
        arxiv_id = m.group(1) if m else None
        src = f"inbox:{f.name}"
        if ext == ".pdf":
            try:
                with pymupdf.open(f) as doc:
                    n = doc.page_count
            except Exception as e:
                report.warn(f"could not read {f.name}: {e}")
                continue
            pages = [InkPage(src=src, page=i + 1, ink_hash=sha(f.name, i), printed_text="",
                             render=_pdf_export_page(f, i), image_stem=f"{slugify(f.stem, 40)}-p{i + 1:02d}")
                     for i in range(n)]
        else:
            pages = [InkPage(src=src, page=1, ink_hash=sha(f.name), printed_text="",
                             render=_image_page(f, tmp), image_stem=f"{slugify(f.stem, 40)}-p01")]

        def move(f=f) -> None:
            processed.mkdir(exist_ok=True)
            dest = processed / f.name
            i = 1
            while dest.exists():
                dest = processed / f"{f.stem}-{i}{f.suffix}"
                i += 1
            shutil.move(str(f), dest)

        key = f"arxiv:{arxiv_id}" if arxiv_id else f"inbox:{norm_title(title or f.stem)}"
        papers.append(Paper(key=key, title=title, arxiv_id=arxiv_id,
                            url=f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None,
                            source_file=f, pages=pages, title_from_claude=camera, on_done=move))
    return papers


# ── Source: Zotero (optional) ─────────────────────────────────────────────────

ZOTERO_INK, ZOTERO_HIGHLIGHT, ZOTERO_UNDERLINE, ZOTERO_NOTE, ZOTERO_TEXT = 4, 1, 5, 2, 6


def scan_zotero(cfg: Config, state: "State", reprocess: bool, report: "Report", tmp: Path) -> list[Paper]:
    db = cfg.zotero_dir / "zotero.sqlite"
    if not db.exists():
        report.warn(f"Zotero database not found: {db}")
        return []
    copy = tmp / "zotero.sqlite"  # Zotero holds a lock while running; read a snapshot
    shutil.copy2(db, copy)
    con = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute("""
        SELECT ann.type, ann.position, ann.text, ann.comment, ann.sortIndex,
               att.key AS att_key, ia.path AS att_path, parent.key AS paper_key, parent.itemID AS paper_id
        FROM itemAnnotations ann
        JOIN itemAttachments ia ON ia.itemID = ann.parentItemID
        JOIN items att ON att.itemID = ann.parentItemID
        JOIN items parent ON parent.itemID = ia.parentItemID
        WHERE ia.contentType = 'application/pdf'""").fetchall()

    def field(item_id: int, name: str) -> str | None:
        r = con.execute("""SELECT v.value FROM itemData d JOIN fieldsCombined f ON f.fieldID = d.fieldID
                           JOIN itemDataValues v ON v.valueID = d.valueID
                           WHERE d.itemID = ? AND f.fieldName = ?""", (item_id, name)).fetchone()
        return r[0] if r else None

    by_paper: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_paper.setdefault(r["paper_key"], []).append(r)
    papers = []
    for zkey, anns in by_paper.items():
        first = anns[0]
        path = first["att_path"] or ""
        if not path.startswith("storage:"):
            continue  # linked files outside Zotero storage: skip
        pdf = cfg.zotero_dir / "storage" / first["att_key"] / path.removeprefix("storage:")
        if not pdf.exists():
            continue
        sig = sha(sorted((a["type"], a["position"], a["text"], a["comment"]) for a in anns))
        if not reprocess and state.files.get(f"zotero:{zkey}") == sig:
            continue
        pid = first["paper_id"]
        blob = " ".join(filter(None, [field(pid, "url"), field(pid, "extra"), field(pid, "DOI")]))
        m = ARXIV_RE.search(blob)
        arxiv_id = m.group(1) if m else None
        highlights, ink_by_page = [], {}
        for a in anns:
            pos = json.loads(a["position"] or "{}")
            pno = int(pos.get("pageIndex", 0))
            if a["type"] in (ZOTERO_HIGHLIGHT, ZOTERO_UNDERLINE, ZOTERO_NOTE, ZOTERO_TEXT):
                if a["text"] or a["comment"]:
                    highlights.append(Highlight(pno + 1, -float((pos.get("rects") or [[0, 0]])[0][1]),
                                                clean_text(a["text"] or ""), clean_text(a["comment"] or "")))
            elif a["type"] == ZOTERO_INK:
                ink_by_page.setdefault(pno, []).append(pos)
        pages = []
        for pno, inks in sorted(ink_by_page.items()):
            pages.append(_zotero_ink_page(pdf, pno, inks))
        papers.append(Paper(
            key=f"arxiv:{arxiv_id}" if arxiv_id else f"zotero:{zkey}", title=field(pid, "title"),
            arxiv_id=arxiv_id, url=f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else field(pid, "url"),
            source_file=pdf, zotero_key=zkey, highlights=highlights, pages=pages,
            on_done=(lambda zkey=zkey, sig=sig: state.files.__setitem__(f"zotero:{zkey}", sig))))
    con.close()
    return papers


def _zotero_ink_page(pdf: Path, pno: int, inks: list[dict]) -> InkPage:
    with pymupdf.open(pdf) as doc:
        page = doc[pno]
        mat = page.transformation_matrix  # PDF user space (origin bottom-left) → MuPDF space
        strokes = [[[pymupdf.Point(p[i], p[i + 1]) * mat for i in range(0, len(p) - 1, 2)]
                    for p in ink.get("paths", [])] for ink in inks]
        rects = []
        for s in strokes:
            pts = [pt for path in s for pt in path]
            if pts:
                rects.append(pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts),
                                          max(p.x for p in pts), max(p.y for p in pts)))
        printed = page.get_text()[:6000]

    def draw(page: "pymupdf.Page") -> None:
        for s, ink in zip(strokes, inks):
            a = page.add_ink_annot([[(p.x, p.y) for p in path] for path in s])
            a.set_border(width=float(ink.get("width", 2)))
            a.update()

    return InkPage(src="zotero", page=pno + 1, ink_hash=sha(inks), printed_text=printed,
                   render=_render_pdf_page(pdf, pno, rects, extra_ink=draw), image_stem=f"zotero-p{pno + 1:03d}")


# ── Claude transcription ──────────────────────────────────────────────────────

SYSTEM_PROMPT = """You transcribe a reader's handwritten notes into Markdown for their Obsidian notes vault.
Rules:
- Transcribe only what was written by hand (pen strokes). Do not transcribe the printed paper text; it is given only as context to help you read the handwriting and its notation.
- Write math in LaTeX: $...$ inline, $$...$$ for displayed equations.
- Keep the writer's structure: lists stay lists, arrows become →, boxed/circled emphasis becomes **bold**. Rough diagrams: describe them in one short italic line, e.g. _(diagram: encoder → bottleneck → decoder)_.
- Mark a word you cannot read as [?]. Do not guess or add content that is not written.
- If the page only has marks (ticks, circles, underlines) and no words, return exactly: _(marks only, no handwritten text)_
- No preamble, no headings for the page, no commentary — just the transcription."""

PAPER_SCHEMA = {
    "type": "object",
    "properties": {"markdown": {"type": "string", "description": "The transcription"}},
    "required": ["markdown"], "additionalProperties": False,
}
INBOX_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["paper", "note"],
                 "description": "paper = notes about a specific paper; note = a standalone idea note"},
        "title": {"type": "string", "description": "The paper's title (or a short title for a standalone note)"},
        "arxiv_id": {"type": "string", "description": "arXiv id like 2106.09685 if written on the page, else empty"},
        "markdown": {"type": "string", "description": "The transcription"},
    },
    "required": ["kind", "title", "arxiv_id", "markdown"], "additionalProperties": False,
}


class TranscribeError(RuntimeError):
    pass


class Transcriber(Protocol):
    def transcribe(self, page_jpg: bytes, ink_jpg: bytes, context: str, schema: dict) -> dict: ...


def build_prompt(paper: Paper, page: InkPage, highlights: list[Highlight], inbox: bool) -> str:
    parts = []
    if inbox:
        parts.append("This is a photo or export of handwritten notes, usually about a research paper.")
        if paper.title:
            parts.append(f"The file is named after the paper: {paper.title}")
        else:
            parts.append("Read the paper's title from the page if it is written there. "
                         "If the notes are not about a specific paper, set kind to \"note\" and give a short title.")
    else:
        parts.append(f"Paper: {paper.title or paper.source_file.stem} — page {page.page}.")
        parts.append("The first image is a close crop of the handwriting; the second is the whole page for context.")
        hl = [h for h in highlights if h.page == page.page]
        if hl:
            parts.append("The reader's highlights and comments on this page:\n" + "\n".join(
                f"- {h.text!r}" + (f" (comment: {h.comment})" if h.comment else "") for h in hl))
        if page.printed_text.strip():
            parts.append("<printed_page_text>\n" + page.printed_text.strip() + "\n</printed_page_text>")
    parts.append("Transcribe the handwriting.")
    return "\n\n".join(parts)


class ApiTranscriber:
    """Anthropic API. Credentials: `ant auth login` profile or ANTHROPIC_API_KEY (never printed)."""

    def __init__(self, model: str, effort: str, system: str = SYSTEM_PROMPT):
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model, self.effort, self.system = model, effort, system

    def transcribe(self, page_jpg: bytes, ink_jpg: bytes, context: str, schema: dict) -> dict:
        img = lambda b: {"type": "image", "source": {  # noqa: E731
            "type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(b).decode()}}
        content = [img(ink_jpg)] + ([img(page_jpg)] if page_jpg != ink_jpg else []) + [{"type": "text", "text": context}]
        resp = self.client.beta.messages.create(
            model=self.model, max_tokens=16000, system=self.system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
            raise TranscribeError(f"Claude declined this page (category: {cat})")
        if resp.stop_reason == "max_tokens":
            raise TranscribeError("transcription was cut off (max_tokens)")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        return json.loads(text)


class CliTranscriber:
    """Logged-in Claude Code via `claude -p` — counts against your plan, no API key."""

    def __init__(self, model: str, effort: str, tmp: Path, system: str = SYSTEM_PROMPT):
        self.system = system
        # cron runs with a bare PATH: also look where Claude Code usually installs itself
        self.claude = shutil.which("claude") or next(
            (str(p) for p in (Path("~/.local/bin/claude").expanduser(), Path("/opt/homebrew/bin/claude"),
                              Path("/usr/local/bin/claude")) if p.exists()), None)
        if not self.claude:
            raise SystemExit("backend = \"claude-cli\" but the `claude` command isn't on PATH")
        self.model, self.effort, self.tmp = model, effort, tmp

    def transcribe(self, page_jpg: bytes, ink_jpg: bytes, context: str, schema: dict) -> dict:
        d = Path(tempfile.mkdtemp(dir=self.tmp, prefix="page-"))
        (d / "ink.jpg").write_bytes(ink_jpg)
        files = [d / "ink.jpg"]
        if page_jpg != ink_jpg:
            (d / "page.jpg").write_bytes(page_jpg)
            files.append(d / "page.jpg")
        prompt = (f"Read these image files: {', '.join(str(f) for f in files)}\n\n{context}\n\n"
                  "Return only the JSON object.")
        cmd = [self.claude, "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(schema),
               "--model", self.model, "--effort", self.effort, "--append-system-prompt", self.system,
               "--allowedTools", "Read", "--add-dir", str(d), "--no-session-persistence"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=d)
        shutil.rmtree(d, ignore_errors=True)
        if r.returncode != 0:
            raise TranscribeError(f"claude -p failed: {(r.stderr or r.stdout).strip()[:400]}")
        out = json.loads(r.stdout)
        if out.get("is_error"):
            raise TranscribeError(f"claude -p error: {str(out.get('result'))[:400]}")
        if isinstance(out.get("structured_output"), dict):
            return out["structured_output"]
        result = out.get("result", "")
        m = re.search(r"\{.*\}", result, re.S)
        if not m:
            raise TranscribeError(f"claude -p returned no JSON: {result[:200]}")
        return json.loads(m.group(0))


# ── The vault: finding + editing paper notes ──────────────────────────────────

FM_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)
KEY_MARK_RE = re.compile(r'<!-- paper-ink:(?:highlights|ink) key="([^"]+)" -->')


def existing_region_key(text: str) -> str | None:
    """The paper-ink key a note already uses, so every source for it shares one section."""
    keys = KEY_MARK_RE.findall(text)
    return keys[0] if keys else None


def frontmatter(text: str) -> dict[str, str]:
    m = FM_RE.match(text)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            km = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
            if km:
                out[km.group(1)] = km.group(2).split(" #", 1)[0].strip().strip("\"'")
    return out


class NoteIndex:
    """Every type: paper note in knowledge/ and _inbox/, by paper-ink key, zotero key, arXiv id, title."""

    def __init__(self, vault: Path):
        self.vault = vault
        self.by_key: dict[str, Path] = {}
        self.by_zotero: dict[str, Path] = {}
        self.by_arxiv: dict[str, Path] = {}
        self.by_title: dict[str, Path] = {}
        for folder in ("knowledge", "_inbox"):
            for p in sorted((vault / folder).rglob("*.md")):
                self.add(p)

    def add(self, p: Path) -> None:
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        for k in KEY_MARK_RE.findall(text):
            self.by_key.setdefault(k, p)
        fm = frontmatter(text)
        if fm.get("type") != "paper":
            return
        if fm.get("zotero"):
            self.by_zotero.setdefault(fm["zotero"], p)
        for field_ in ("resource", "source", "url"):
            m = ARXIV_RE.search(fm.get(field_, ""))
            if m:
                self.by_arxiv.setdefault(m.group(1), p)
        for t in (fm.get("title"), p.stem):
            if t and len(norm_title(t)) > 3:
                self.by_title.setdefault(norm_title(t), p)

    def find(self, paper: Paper) -> Path | None:
        return (self.by_key.get(paper.key)
                or (paper.zotero_key and self.by_zotero.get(paper.zotero_key))
                or (paper.arxiv_id and self.by_arxiv.get(paper.arxiv_id))
                or (paper.title and self.by_title.get(norm_title(paper.title)))
                or None)

    def rel(self, p: Path) -> str:
        return p.relative_to(self.vault).as_posix()


FALLBACK_PAPER_TEMPLATE = """---
type: paper
title: "{{title}}"
resource:
tags:
  - paper
timestamp: {{date:YYYY-MM-DD}}
---

> **TL;DR** — one or two lines: the core idea and why it matters.

## Problem

## Method

## Results

## Takeaways
"""

NOTE_TEMPLATE = """---
type: note
title: "{{title}}"
resource:
tags: []
timestamp: {{date:YYYY-MM-DD}}
---
"""


def new_note_text(vault: Path, paper: Paper) -> str:
    if paper.kind == "note":
        tpl = NOTE_TEMPLATE
    else:
        p = vault / "_templates" / "paper.md"
        tpl = p.read_text(encoding="utf-8") if p.exists() else FALLBACK_PAPER_TEMPLATE
    title = (paper.title or paper.source_file.stem).replace('"', "'")
    text = (tpl.replace("{{title}}", title).replace("{{date:YYYY-MM-DD}}", today())
            .replace("{{date}}", today()))
    # Fill the URL into resource: (the vault's OKF field), replacing any placeholder comment
    if paper.url:
        if re.search(r"^resource:.*$", text, re.M):
            text = re.sub(r"^resource:.*$", f"resource: {paper.url}", text, count=1, flags=re.M)
        else:
            text = re.sub(r"^type:.*$", lambda m: f"{m.group(0)}\nresource: {paper.url}", text, count=1, flags=re.M)
    else:
        text = re.sub(r"^resource:\s*#.*$", "resource:", text, count=1, flags=re.M)
    if paper.zotero_key:
        text = re.sub(r"^type:.*$", lambda m: f"{m.group(0)}\nzotero: {paper.zotero_key}", text, count=1, flags=re.M)
    return text.rstrip("\n") + "\n"


def touch_timestamp(text: str) -> str:
    m = FM_RE.match(text)
    if not m:
        return text
    fm = m.group(1)
    if re.search(r"^timestamp:.*$", fm, re.M):
        fm2 = re.sub(r"^timestamp:.*$", f"timestamp: {today()}", fm, count=1, flags=re.M)
    else:
        fm2 = fm + f"\ntimestamp: {today()}"
    return f"---\n{fm2}\n---\n" + text[m.end():]


def _region_re(name: str, key: str) -> re.Pattern:
    return re.compile(rf'<!-- paper-ink:{name} key="{re.escape(key)}" -->\n(.*?)<!-- /paper-ink:{name} -->',
                      re.S)


def upsert_region(text: str, name: str, key: str, body: str, heading: str) -> str:
    """Replace the body between this paper's markers; create the section if it isn't there yet."""
    block = f'<!-- paper-ink:{name} key="{key}" -->\n{body.rstrip()}\n<!-- /paper-ink:{name} -->'
    rx = _region_re(name, key)
    if rx.search(text):
        return rx.sub(lambda _: block, text, count=1)
    h = re.search(rf"^## {re.escape(heading)}[ \t]*\n", text, re.M)
    if h:  # the heading exists (e.g. user made it): put the region right under it
        return text[:h.end()] + "\n" + block + "\n" + text[h.end():]
    return text.rstrip("\n") + f"\n\n## {heading}\n\n{block}\n"


PAGE_BLOCK_RE = re.compile(r'<!-- paper-ink:page src="([^"]+)" page="(\d+)" -->\n.*?<!-- /paper-ink:page -->\n?', re.S)


def merge_page_blocks(region_body: str, new_blocks: dict[tuple[str, int], str]) -> str:
    blocks = {(m.group(1), int(m.group(2))): m.group(0).rstrip("\n") for m in PAGE_BLOCK_RE.finditer(region_body)}
    blocks.update(new_blocks)
    order = sorted(blocks, key=lambda k: (k[0].startswith("inbox:"), k[1], k[0]))
    return "\n\n".join(blocks[k] for k in order)


def page_block(src: str, page: int, label: str, ink_rel: str, page_rel: str | None, md: str) -> str:
    link = f" · [[{page_rel}|full page]]" if page_rel else ""
    return (f'<!-- paper-ink:page src="{src}" page="{page}" -->\n'
            f"**{label}**{link}\n\n![[{ink_rel}]]\n\n{md.strip()}\n<!-- /paper-ink:page -->")


HL_BLOCK_RE = re.compile(r'<!-- paper-ink:hl src="([^"]+)" -->\n.*?<!-- /paper-ink:hl -->\n?', re.S)


def merge_highlight_blocks(region_body: str, src: str, hl: list[Highlight]) -> str:
    """One sub-block per source (library / zotero), so two sources never overwrite each other."""
    blocks = {m.group(1): m.group(0).rstrip("\n") for m in HL_BLOCK_RE.finditer(region_body)}
    blocks[src] = f'<!-- paper-ink:hl src="{src}" -->\n{render_highlights(hl)}\n<!-- /paper-ink:hl -->'
    return "\n\n".join(blocks[k] for k in sorted(blocks))


def render_highlights(hl: list[Highlight]) -> str:
    if not hl:
        return "_(no highlights yet)_"
    lines = []
    for h in sorted(hl, key=lambda h: (h.page, h.y)):
        if h.text:
            lines.append(f"- **p. {h.page}** — “{h.text}”")
            if h.comment:
                lines.append(f"    - {h.comment}")
        else:
            lines.append(f"- **p. {h.page}** — {h.comment}")
    return "\n".join(lines)


# ── EchoVault eligibility (mirrors echo-vault backend/app/tools/vault_scan.py) ─

EV_SKIP_TYPES = {"index", "task", "plan", "project"}
EV_MIN_WORDS = 80


def echovault_status(vault: Path, note: Path) -> str:
    """'cards' if EchoVault will card this note, else why not."""
    rel = note.relative_to(vault).as_posix()
    parts = rel.split("/")
    if parts[0] == "_inbox":
        return "waiting in _inbox/ for /librarian"
    if parts[0] != "knowledge" or rel.startswith("knowledge/career/") or any(p.startswith("_") for p in parts):
        return "outside EchoVault's scope"
    text = note.read_text(encoding="utf-8")
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            val = line.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'").lower() if ":" in line else ""
            if line.startswith("flashcards:") and val in ("false", "no", "off"):
                return "flashcards: false"
            if line.startswith("type:") and val in EV_SKIP_TYPES:
                return f"type: {val}"
    body = text[m.end():] if m else text
    if len(body.split()) < EV_MIN_WORDS:
        return f"under {EV_MIN_WORDS} words — write a bit more"
    return "cards"


# ── State + pages.jsonl ───────────────────────────────────────────────────────

class State:
    def __init__(self, path: Path):
        self.path = path
        raw = json.loads(path.read_text()) if path.exists() else {}
        self.files: dict[str, str] = raw.get("files", {})
        self.pages: dict[str, dict] = raw.get("pages", {})
        self.papers: dict[str, dict] = raw.get("papers", {})
        self.last_run: str | None = raw.get("last_run")

    def save(self) -> None:
        atomic_write(self.path, json.dumps({"files": self.files, "pages": self.pages, "papers": self.papers,
                                            "last_run": now_iso()}, indent=1, sort_keys=True))


class PagesJsonl:
    """attachments/handwritten/pages.jsonl — one retrieval document per page, upserted by id."""

    def __init__(self, path: Path):
        self.path = path
        self.rows: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.rows[r["id"]] = r

    def upsert(self, row: dict) -> None:
        self.rows[row["id"]] = row

    def save(self) -> None:
        atomic_write(self.path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in self.rows.values()))


# ── Ingest ────────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class Report:
    warnings: list[str] = dataclasses.field(default_factory=list)
    not_downloaded: list[Path] = dataclasses.field(default_factory=list)
    touched: set[Path] = dataclasses.field(default_factory=set)
    created: set[Path] = dataclasses.field(default_factory=set)
    transcribed: int = 0
    failed: int = 0

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        print(f"  ! {msg}")


def page_id(paper_key: str, src: str, page: int) -> str:
    return f"{paper_key}#{src}#p{page}"


def ingest(cfg: Config, *, dry_run: bool, reprocess: bool, only: str | None,
           transcriber: Transcriber | None = None) -> Report:
    report = Report()
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    state = State(cfg.state_dir / "state.json")
    tmp = Path(tempfile.mkdtemp(dir=cfg.state_dir, prefix="tmp-"))
    try:
        sources = [only] if only else cfg.sources
        papers: list[Paper] = []
        if "library" in sources:
            papers += scan_library(cfg, state, reprocess, report)
        if "zotero" in sources:
            papers += scan_zotero(cfg, state, reprocess, report, tmp)
        if "inbox" in sources:
            papers += scan_inbox(cfg, report, tmp)

        index = NoteIndex(cfg.vault)
        att_root = cfg.vault / "attachments" / "handwritten"
        jsonl = PagesJsonl(att_root / "pages.jsonl")
        if transcriber is None and not dry_run and any(p.pages for p in papers):
            transcriber = (ApiTranscriber(cfg.model, cfg.effort) if cfg.backend == "api"
                           else CliTranscriber(cfg.model, cfg.effort, tmp))

        for paper in papers:
            process_paper(cfg, paper, state, index, jsonl, att_root, report, transcriber,
                          dry_run=dry_run, reprocess=reprocess)

        if not dry_run:
            # Notes move under /librarian: keep every page record pointing at its note's current path
            for r in jsonl.rows.values():
                p = index.by_key.get(r.get("note_key") or r["paper"]["key"])
                if p:
                    r["note"] = index.rel(p)
            if jsonl.rows:
                jsonl.save()
            state.save()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return report


def process_paper(cfg: Config, paper: Paper, state: State, index: NoteIndex, jsonl: PagesJsonl,
                  att_root: Path, report: Report, transcriber: Transcriber | None, *,
                  dry_run: bool, reprocess: bool) -> None:
    inbox = paper.source_file.parent == cfg.inbox
    note = index.find(paper)
    todo = [pg for pg in paper.pages
            if reprocess or state.pages.get(page_id(paper.key, pg.src, pg.page), {}).get("ink_hash") != pg.ink_hash]
    hl_prev = state.papers.get(paper.key, {}).get(f"hl:{paper.source_file.name}")
    hl_sig = sha([dataclasses.astuple(h) for h in paper.highlights or []])
    hl_changed = paper.highlights is not None and (bool(paper.highlights) or hl_prev is not None) and (
        reprocess or hl_sig != hl_prev)
    if not todo and not hl_changed:
        if paper.on_done and not dry_run and not inbox:
            paper.on_done()
        return

    label = paper.title or paper.source_file.name
    target = index.rel(note) if note else ("NEW _inbox/ note" + (" (title read by Claude)" if paper.title_from_claude else
                                                                 f": {safe_filename(label)}.md"))
    print(f"• {label}\n    → {target}")
    for pg in todo:
        print(f"    page {pg.page}: {'transcribe' if not dry_run else 'would transcribe'} ({pg.src})")
    if hl_changed and paper.highlights:
        print(f"    {len(paper.highlights)} highlight(s)/comment(s) → ## Highlights")
    if dry_run:
        return

    # 1. Transcribe changed pages (no note is touched until every page of this paper is back)
    results: list[tuple[InkPage, str, bytes, bytes, list[float]]] = []
    for pg in todo:
        try:
            page_jpg, ink_jpg, bbox = pg.render()
            ctx = build_prompt(paper, pg, paper.highlights or [], inbox)
            out = transcriber.transcribe(page_jpg, ink_jpg, ctx, INBOX_SCHEMA if inbox else PAPER_SCHEMA)
        except Exception as e:
            report.failed += 1
            report.warn(f"{label} p.{pg.page}: {e}")
            continue
        if inbox and pg is paper.pages[0]:
            paper.kind = out.get("kind") or "paper"
            if paper.title_from_claude and out.get("title"):
                paper.title = out["title"].strip()
            if not paper.arxiv_id and ARXIV_RE.search(out.get("arxiv_id") or ""):
                paper.arxiv_id = ARXIV_RE.search(out["arxiv_id"]).group(1)
                paper.url = f"https://arxiv.org/abs/{paper.arxiv_id}"
            if paper.title_from_claude or paper.arxiv_id:
                paper.key = f"arxiv:{paper.arxiv_id}" if paper.arxiv_id else f"inbox:{norm_title(paper.title or '')}"
                note = index.find(paper)
        results.append((pg, out.get("markdown", ""), page_jpg, ink_jpg, bbox))
        report.transcribed += 1
    if todo and not results:
        return  # every page failed: retry next run, inbox file stays put
    if inbox and len(results) < len(todo):
        report.warn(f"{label}: some pages failed — the inbox file stays for the next run")

    # 2. Find or create the note
    if note is None:
        folder = cfg.vault / "_inbox"
        note = folder / f"{safe_filename(paper.title or paper.source_file.stem)}.md"
        n = 2
        while note.exists():
            note = folder / f"{safe_filename(paper.title or paper.source_file.stem)} {n}.md"
            n += 1
        atomic_write(note, new_note_text(cfg.vault, paper))
        report.created.add(note)
    text = note.read_text(encoding="utf-8")
    before = text

    # 3. Highlights
    region_key = existing_region_key(text) or paper.key
    hl_src = "zotero" if paper.zotero_key else "library"
    hl_region = _region_re("highlights", region_key).search(text)
    if hl_changed and (paper.highlights or hl_region):
        body = merge_highlight_blocks(hl_region.group(1) if hl_region else "", hl_src, paper.highlights)
        text = upsert_region(text, "highlights", region_key, body, "Highlights")

    # 4. Handwritten pages
    slug_dir = att_root / slugify(paper.slug, 80)
    new_blocks = {}
    for pg, md, page_jpg, ink_jpg, bbox in results:
        ink_path = slug_dir / f"{pg.image_stem}-ink.jpg"
        atomic_write(ink_path, ink_jpg)
        page_rel = None
        if page_jpg != ink_jpg:
            page_path = slug_dir / f"{pg.image_stem}-page.jpg"
            atomic_write(page_path, page_jpg)
            page_rel = page_path.relative_to(cfg.vault).as_posix()
        ink_rel = ink_path.relative_to(cfg.vault).as_posix()
        where = pg.src.removeprefix("inbox:") if pg.src.startswith("inbox:") else None
        lbl = f"{where} · page {pg.page}" if where else f"Page {pg.page}"
        new_blocks[(pg.src, pg.page)] = page_block(pg.src, pg.page, lbl, ink_rel, page_rel, md)
        hl = [h for h in (paper.highlights or []) if h.page == pg.page]
        jsonl.upsert({
            "id": page_id(paper.key, pg.src, pg.page),
            "paper": {"key": paper.key, "title": paper.title, "url": paper.url, "arxiv_id": paper.arxiv_id,
                      "source_file": str(paper.source_file)},
            "page": pg.page, "source": pg.src, "note": index.rel(note), "note_key": region_key,
            "images": {"ink": ink_rel, "page": page_rel or ink_rel}, "ink_bbox": bbox,
            "transcription": md,
            "highlights": [{"text": h.text, "comment": h.comment} for h in hl],
            "printed_text": pg.printed_text,
            "text": "\n\n".join(filter(None, [
                f"{paper.title or ''} — page {pg.page}", md,
                "\n".join(f"Highlight: {h.text}" + (f" — {h.comment}" if h.comment else "") for h in hl),
                pg.printed_text.strip()])),
            "updated": now_iso(),
        })
    if new_blocks:
        m = _region_re("ink", region_key).search(text)
        body = merge_page_blocks(m.group(1) if m else "", new_blocks)
        text = upsert_region(text, "ink", region_key, body, "Handwritten notes")

    if text != before or note in report.created:
        atomic_write(note, touch_timestamp(text))
        report.touched.add(note)
    index.add(note)
    index.by_key[paper.key] = index.by_key[region_key] = note

    # 5. Remember what's done
    for pg, *_ in results:
        state.pages[page_id(paper.key, pg.src, pg.page)] = {"ink_hash": pg.ink_hash, "at": now_iso()}
    meta = state.papers.setdefault(paper.key, {})
    meta.update({"title": paper.title, "source_file": str(paper.source_file), "note": index.rel(note),
                 "note_key": region_key})
    if paper.highlights is not None:
        meta[f"hl:{paper.source_file.name}"] = hl_sig
    if paper.on_done and len(results) == len(todo):
        paper.on_done()


# ── EchoVault hand-off ────────────────────────────────────────────────────────

def echovault_generate(cfg: Config, rels: list[str]) -> int:
    repo = cfg.echovault_repo
    if not repo or not (repo / "backend" / "cli.py").exists():
        print("  ! --generate: set echovault_repo in the config to your echo-vault checkout")
        return 1
    py = repo / ".venv" / "bin" / "python"
    cmd = [str(py) if py.exists() else "python3", "-m", "backend.cli", "generate", *rels]
    print(f"\nAsking EchoVault to card {len(rels)} note(s) now…")
    return subprocess.run(cmd, cwd=repo).returncode


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_init(_args) -> int:
    if CONFIG_PATH.exists():
        print(f"Config already exists: {CONFIG_PATH} (not overwritten)")
        return 0
    here = Path(__file__).resolve().parent
    guess = os.environ.get("SECOND_BRAIN_VAULT") or (str(here.parent / "notes") if (here.parent / "notes").is_dir()
                                                      else "~/second-brain/notes")
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(DEFAULT_CONFIG.replace("{vault}", guess))
    print(f"Wrote {CONFIG_PATH} — check vault/library/inbox, then run: python paper_ink.py ingest --dry-run")
    return 0


@contextlib.contextmanager
def run_lock(cfg: Config):
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.state_dir / "lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another paper_ink run is in progress — skipping.")
            yield False
            return
        yield True


def cmd_ingest(args) -> int:
    cfg = Config.load()
    with run_lock(cfg) as ok:
        if not ok:
            return 0
        report = ingest(cfg, dry_run=args.dry_run, reprocess=args.reprocess, only=args.only)
    if report.not_downloaded:
        print(f"\n{len(report.not_downloaded)} file(s) not downloaded from iCloud yet "
              f"(Finder > Keep Downloaded): " + ", ".join(p.name for p in report.not_downloaded[:5]))
    if args.dry_run:
        print("\n(dry run — nothing written)")
        return 0
    print(f"\nTranscribed {report.transcribed} page(s); updated {len(report.touched)} note(s)"
          + (f"; {report.failed} page(s) failed" if report.failed else "") + ".")
    ready = []
    for note in sorted(report.touched):
        status = echovault_status(cfg.vault, note)
        rel = note.relative_to(cfg.vault).as_posix()
        print(f"  {'✓ EchoVault will card' if status == 'cards' else '· ' + status}: {rel}")
        if status == "cards":
            ready.append(rel)
    if args.generate and ready:
        return echovault_generate(cfg, ready) or (1 if report.failed else 0)
    return 1 if report.failed else 0


def cmd_status(_args) -> int:
    cfg = Config.load()
    state = State(cfg.state_dir / "state.json")
    index = NoteIndex(cfg.vault)
    print(f"Last run: {state.last_run or 'never'}\n")
    pages_by_paper: dict[str, int] = {}
    for pid in state.pages:
        pages_by_paper[pid.split("#", 1)[0]] = pages_by_paper.get(pid.split("#", 1)[0], 0) + 1
    for key, meta in sorted(state.papers.items(), key=lambda kv: (kv[1].get("title") or "").lower()):
        note = index.by_key.get(meta.get("note_key") or key)
        where = index.rel(note) if note else "note not found (deleted?)"
        ev = echovault_status(cfg.vault, note) if note else "-"
        print(f"• {meta.get('title') or key}\n    {where} · {pages_by_paper.get(key, 0)} handwritten page(s) · "
              f"{'EchoVault: cards' if ev == 'cards' else ev}")
    if cfg.inbox.is_dir():
        waiting = [f for f in cfg.inbox.iterdir() if f.is_file() and not f.name.startswith(".")]
        print(f"\nPaper Notes Inbox: {len(waiting)} file(s) waiting")
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="paper_ink.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="write a starter config")
    ing = sub.add_parser("ingest", help="read new ink/highlights and write them into notes")
    ing.add_argument("--dry-run", action="store_true", help="list pages and target notes; write nothing")
    ing.add_argument("--generate", action="store_true", help="then ask EchoVault to card updated knowledge/ notes")
    ing.add_argument("--reprocess", action="store_true", help="redo pages even if unchanged")
    ing.add_argument("--only", choices=["library", "inbox", "zotero"], help="read one source")
    sub.add_parser("status", help="papers tracked, where their notes are, EchoVault readiness")
    args = ap.parse_args(list(argv) if argv is not None else None)
    return {"init": cmd_init, "ingest": cmd_ingest, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
