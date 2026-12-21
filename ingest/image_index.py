#!/usr/bin/env python3
"""image_index — make the vault's images searchable: note screenshots + annotated paper pages.

Two kinds of document go into one local index:

  note images   every image embedded in a knowledge/ or _inbox/ note (mostly screenshots:
                lecture frames, slides, diagrams, handwritten math). Claude reads each image
                ONCE and writes a kind, caption, description and a verbatim transcription
                of its text/math (LaTeX). These are kept in the vault, keyed by content hash,
                in attachments/index/images.jsonl — so an image is never re-read unless it
                changes, and moved/renamed images reuse their description.
  paper pages   annotated PDF pages from paper_ink (attachments/handwritten/pages.jsonl):
                transcription + highlights + printed text, already text — no Claude call.

Search is hybrid: local embeddings (fastembed, BAAI/bge-small-en-v1.5 — nothing leaves the
Mac) fused with BM25 keyword scores, so both "blocked matrix multiply work-span" and exact
tokens like "parfor" or "Jaccard" find the right image.

    python image_index.py update --dry-run          # what would be described
    python image_index.py update --limit 20         # describe up to 20 new images, rebuild
    python image_index.py update                    # describe everything new, rebuild
    python image_index.py search "parallel matrix multiply loop" -k 5
    python image_index.py status

Uses the paper_ink config (~/.config/paper-ink/config.toml): vault, backend, model, plus
optional index_model / index_effort (default: model, "low").
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import dataclasses
import hashlib
import json
import math
import re
import sys
import threading
import tomllib
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Protocol

import paper_ink as pi

pymupdf = pi.pymupdf

IMG_EXT = "png|jpe?g|gif|webp"
MD_IMG = re.compile(rf'!\[[^\]]*\]\(\s*<?([^)>]+?\.(?:{IMG_EXT}))>?(?:\s+"[^"]*")?\s*\)', re.I)
WIKI_IMG = re.compile(rf"!\[\[([^\]|#]+\.(?:{IMG_EXT}))(?:\|[^\]]*)?\]\]", re.I)
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)
EXCLUDE_PREFIXES = ("attachments/handwritten/",)  # paper_ink pages come in via pages.jsonl instead
EMBED_MODEL = "BAAI/bge-small-en-v1.5"

DESCRIBE_SYSTEM = """You index images from a person's study notes (ML, CS, math) so they can find them later by searching.
Most images are screenshots: lecture video frames, slides, paper figures, diagrams, code, handwritten math.
Return JSON only. Fields:
- kind: the best single type.
- caption: one line naming what the image shows (like a figure caption), specific, max ~15 words.
- description: 2-4 sentences on what it shows and the idea it illustrates — name the concepts, algorithms, axes, components. Use the note context to name things precisely, but describe only what is in the image.
- text: verbatim transcription of all text, code and math visible in the image, top to bottom. Math in LaTeX ($...$). Empty string if there is none.
- keywords: 3-10 search terms someone would use to look for this image (concepts, names, acronyms)."""

DESCRIBE_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["slide", "lecture-frame", "handwritten", "diagram", "chart",
                                              "paper-figure", "table", "code", "equation", "ui-screenshot",
                                              "photo", "other"]},
        "caption": {"type": "string"},
        "description": {"type": "string"},
        "text": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["kind", "caption", "description", "text", "keywords"],
    "additionalProperties": False,
}


# ── Settings ──────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class Settings:
    vault: Path
    state: Path                 # derived data: embeddings, sha cache, model cache
    backend: str
    model: str
    effort: str

    @classmethod
    def load(cls) -> "Settings":
        cfg = pi.Config.load()
        raw = tomllib.loads(pi.CONFIG_PATH.read_text())
        return cls(vault=cfg.vault, state=cfg.state_dir / "index", backend=cfg.backend,
                   model=raw.get("index_model", cfg.model), effort=raw.get("index_effort", "low"))

    @property
    def records_path(self) -> Path:
        return self.vault / "attachments" / "index" / "images.jsonl"

    @property
    def pages_path(self) -> Path:
        return self.vault / "attachments" / "handwritten" / "pages.jsonl"


# ── Finding images in notes ───────────────────────────────────────────────────

@dataclasses.dataclass
class Ref:
    note: str          # vault-relative note path
    note_title: str
    heading: str
    context: str       # text around the image in the note


def _clean(s: str) -> str:
    s = MD_IMG.sub(" ", s)
    s = WIKI_IMG.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def scan_note_images(vault: Path) -> dict[str, list[Ref]]:
    """image (vault-relative) → where it's embedded. Handles ![](rel%20path) and ![[name]]."""
    by_name: dict[str, Path] | None = None
    root = vault.resolve()
    found: dict[str, list[Ref]] = {}
    for folder in ("knowledge", "_inbox"):
        for note in sorted((vault / folder).rglob("*.md")):
            try:
                text = note.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            fm = pi.frontmatter(text)
            body_start = (pi.FM_RE.match(text).end() if pi.FM_RE.match(text) else 0)
            title = fm.get("title") or note.stem
            hits = [(m, False) for m in MD_IMG.finditer(text)] + [(m, True) for m in WIKI_IMG.finditer(text)]
            for m, wiki in hits:
                target = m.group(1).strip()
                if re.match(r"^[a-z]+://", target, re.I):
                    continue
                if wiki:
                    path = vault / target
                    if not path.is_file():
                        if by_name is None:
                            by_name = {}
                            for p in sorted(vault.rglob("*")):
                                if re.fullmatch(rf".*\.(?:{IMG_EXT})", p.name, re.I) and ".obsidian" not in p.parts:
                                    by_name.setdefault(p.name, p)
                        path = by_name.get(Path(target).name)
                else:
                    t = urllib.parse.unquote(target)
                    path = next((c for c in (note.parent / t, vault / t) if c.is_file()), None)
                if not path:
                    continue
                path = path.resolve()
                if root not in path.parents:
                    continue
                rel = path.relative_to(root).as_posix()
                if rel.startswith(EXCLUDE_PREFIXES):
                    continue
                heads = [h.group(1) for h in HEADING.finditer(text, body_start, m.start())]
                before = _clean(text[max(body_start, m.start() - 600):m.start()])[-400:]
                after = _clean(text[m.end():m.end() + 300])[:200]
                ctx = (before + " [image] " + after).strip()
                refs = found.setdefault(rel, [])
                nrel = note.relative_to(vault).as_posix()
                if not any(r.note == nrel and r.context == ctx for r in refs):
                    refs.append(Ref(nrel, title, heads[-1] if heads else "", ctx))
    return found


# ── Records (descriptions) + sha cache ────────────────────────────────────────

def file_sha(path: Path, cache: dict, rel: str) -> str:
    st = path.stat()
    hit = cache.get(rel)
    if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
        return hit[2]
    h = hashlib.sha256(path.read_bytes()).hexdigest()[:20]
    cache[rel] = [st.st_size, st.st_mtime_ns, h]
    return h


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def save_records(path: Path, records: dict[str, dict]) -> None:
    rows = [records[k] for k in sorted(records)]
    pi.atomic_write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def image_jpeg(path: Path, long_edge: int = 1800) -> bytes:
    with pymupdf.open(path) as img:
        page = img[0]
        le = max(page.rect.width, page.rect.height) or 1
        zoom = min(1.0, long_edge / le)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("jpg", jpg_quality=85)


def describe_context(refs: list[Ref]) -> str:
    r = refs[0]
    parts = [f"Note: {r.note_title}"]
    if r.heading:
        parts.append(f"Section: {r.heading}")
    if r.context.strip(" [image]"):
        parts.append(f"Text around the image in the note:\n{r.context}")
    if len(refs) > 1:
        parts.append("Also embedded in: " + ", ".join(sorted({x.note_title for x in refs[1:]}))[:300])
    parts.append("Index this image.")
    return "\n\n".join(parts)


@dataclasses.dataclass
class UpdateReport:
    images: int = 0
    described: int = 0
    reused: int = 0
    pending: int = 0
    failed: int = 0


def update_descriptions(s: Settings, *, limit: int | None, workers: int, dry_run: bool,
                        describer: pi.Transcriber | None = None, log=print) -> UpdateReport:
    s.state.mkdir(parents=True, exist_ok=True)
    cache_path = s.state / "sha_cache.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    refs = scan_note_images(s.vault)
    records = {r["image"]: r for r in load_jsonl(s.records_path)}
    by_sha = {r["sha"]: r for r in records.values() if r.get("description") is not None}
    rep = UpdateReport(images=len(refs))

    todo: list[tuple[str, str]] = []
    for rel in sorted(refs):
        sha_ = file_sha(s.vault / rel, cache, rel)
        rec = records.get(rel)
        if rec and rec.get("sha") == sha_:
            rec["notes"] = [dataclasses.asdict(r) for r in refs[rel]]
            continue
        if sha_ in by_sha:  # same bytes already described (moved / duplicated image)
            src = by_sha[sha_]
            records[rel] = {**src, "image": rel, "notes": [dataclasses.asdict(r) for r in refs[rel]]}
            rep.reused += 1
            continue
        todo.append((rel, sha_))
    # Drop records for images no longer embedded anywhere (their description lives on via by_sha only this run)
    for gone in set(records) - set(refs):
        del records[gone]

    rep.pending = len(todo)
    batch = todo[:limit] if limit else todo
    log(f"{len(refs)} images in notes · {len(refs) - len(todo)} already indexed"
        f"{f' ({rep.reused} reused by content)' if rep.reused else ''} · {len(todo)} new/changed")
    if dry_run:
        for rel, _ in batch[:20]:
            log(f"  would describe {rel}  ← {refs[rel][0].note}")
        if len(batch) > 20:
            log(f"  … and {len(batch) - 20} more")
        return rep

    if batch:
        if describer is None:
            tmp = s.state / "tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            describer = (pi.ApiTranscriber(s.model, s.effort, system=DESCRIBE_SYSTEM) if s.backend == "api"
                         else pi.CliTranscriber(s.model, s.effort, tmp, system=DESCRIBE_SYSTEM))
        lock = threading.Lock()
        done = 0

        def one(item):
            rel, sha_ = item
            jpg = image_jpeg(s.vault / rel)
            return rel, sha_, describer.transcribe(jpg, jpg, describe_context(refs[rel]), DESCRIBE_SCHEMA)

        with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = [ex.submit(one, it) for it in batch]
            for fut in cf.as_completed(futs):
                try:
                    rel, sha_, out = fut.result()
                except Exception as e:
                    rep.failed += 1
                    log(f"  ! {e}")
                    continue
                with lock:
                    records[rel] = {"image": rel, "sha": sha_, "kind": out.get("kind", "other"),
                                    "caption": out.get("caption", ""), "description": out.get("description", ""),
                                    "text": out.get("text", ""), "keywords": out.get("keywords", []),
                                    "model": s.model, "described_at": pi.now_iso(),
                                    "notes": [dataclasses.asdict(r) for r in refs[rel]]}
                    rep.described += 1
                    done += 1
                    log(f"  [{done}/{len(batch)}] {rel}: {records[rel]['caption']}")
                    if done % 10 == 0:  # checkpoint: an interrupted backfill keeps its progress
                        save_records(s.records_path, records)
                        pi.atomic_write(cache_path, json.dumps(cache))
    rep.pending = len(todo) - rep.described
    save_records(s.records_path, records)
    pi.atomic_write(cache_path, json.dumps(cache))
    return rep


# ── Documents + embeddings ────────────────────────────────────────────────────

class Embedder(Protocol):
    def embed(self, texts: list[str]) -> "list[list[float]]": ...
    def query(self, text: str) -> "list[float]": ...


class FastEmbedder:
    """Local ONNX embeddings — no API, nothing leaves the Mac."""

    def __init__(self, cache_dir: Path):
        from fastembed import TextEmbedding
        self.m = TextEmbedding(EMBED_MODEL, cache_dir=str(cache_dir))

    def embed(self, texts):
        return [list(map(float, v)) for v in self.m.embed(texts)]

    def query(self, text):
        return list(map(float, next(iter(self.m.query_embed([text])))))


def build_docs(s: Settings) -> list[dict]:
    docs = []
    for r in load_jsonl(s.records_path):
        notes = r.get("notes", [])
        heads = {n["heading"] for n in notes if n.get("heading")}
        titles = {n["note_title"] for n in notes}
        text = "\n".join(filter(None, [
            r.get("caption"), r.get("description"), r.get("text"), ", ".join(r.get("keywords", [])),
            " · ".join(sorted(titles)), " · ".join(sorted(heads)),
            notes[0]["context"][:300] if notes else ""]))
        docs.append({"id": f"img:{r['image']}", "type": "note-image", "image": r["image"],
                     "kind": r.get("kind"), "caption": r.get("caption"), "description": r.get("description"),
                     "notes": sorted({n["note"] for n in notes}), "text": text})
    for row in load_jsonl(s.pages_path):
        p = row.get("paper", {})
        docs.append({"id": f"page:{row['id']}", "type": "paper-page", "image": row["images"]["page"],
                     "ink_image": row["images"]["ink"], "kind": "annotated-page",
                     "caption": f"{p.get('title') or 'Paper'} — page {row['page']}",
                     "description": (row.get("transcription") or "")[:300], "notes": [row.get("note")],
                     "page": row["page"], "paper": p.get("title"), "url": p.get("url"),
                     "text": (row.get("text") or "")[:6000]})
    return docs


def text_key(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()[:16]


def build_index(s: Settings, embedder: Embedder | None = None, log=print) -> int:
    docs = build_docs(s)
    s.state.mkdir(parents=True, exist_ok=True)
    vec_path = s.state / "vectors.json"
    old = json.loads(vec_path.read_text()) if vec_path.exists() else {}
    need = [d for d in docs if text_key(d["text"]) not in old]
    if need:
        embedder = embedder or FastEmbedder(s.state / "models")
        log(f"embedding {len(need)} document(s) locally…")
        for d, v in zip(need, embedder.embed([d["text"] for d in need])):
            old[text_key(d["text"])] = v
    keep = {text_key(d["text"]) for d in docs}
    vectors = {k: v for k, v in old.items() if k in keep}
    pi.atomic_write(vec_path, json.dumps(vectors))
    pi.atomic_write(s.state / "docs.json", json.dumps(docs, ensure_ascii=False))
    return len(docs)


# ── Search ────────────────────────────────────────────────────────────────────

TOKEN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")


def tokens(t: str) -> list[str]:
    return TOKEN.findall(t.lower())


def bm25_scores(docs: list[dict], q: str, k1: float = 1.4, b: float = 0.75) -> list[float]:
    toks = [tokens(d["text"]) for d in docs]
    n = len(docs)
    avg = sum(map(len, toks)) / max(n, 1)
    df = Counter(t for ts in toks for t in set(ts))
    qt = set(tokens(q))
    out = []
    for ts in toks:
        tf = Counter(ts)
        s = 0.0
        for t in qt:
            if tf[t]:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(ts) / avg))
        out.append(s)
    return out


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def search(s: Settings, query: str, k: int = 8, kind: str | None = None, type_: str | None = None,
           embedder: Embedder | None = None) -> list[dict]:
    docs_path, vec_path = s.state / "docs.json", s.state / "vectors.json"
    if not docs_path.exists():
        raise SystemExit("No index yet. Run: python image_index.py update")
    docs = json.loads(docs_path.read_text())
    vectors = json.loads(vec_path.read_text())
    keep = [i for i, d in enumerate(docs) if (not kind or d.get("kind") == kind) and (not type_ or d["type"] == type_)]
    docs = [docs[i] for i in keep]
    if not docs:
        return []
    embedder = embedder or FastEmbedder(s.state / "models")
    qv = _unit(embedder.query(query))
    dense = [sum(a * b for a, b in zip(qv, _unit(vectors.get(text_key(d["text"]), [0.0] * len(qv)))))
             for d in docs]
    sparse = bm25_scores(docs, query)
    # Reciprocal rank fusion: robust to the two scores living on different scales
    fused = [0.0] * len(docs)
    for scores in (dense, sparse):
        order = sorted(range(len(docs)), key=lambda i: -scores[i])
        for rank, i in enumerate(order):
            if scores is sparse and scores[i] <= 0:
                break
            fused[i] += 1 / (60 + rank)
    top = sorted(range(len(docs)), key=lambda i: -fused[i])[:k]
    out = []
    for i in top:
        d = {key: v for key, v in docs[i].items() if key != "text"}
        d.update(score=round(fused[i], 4), similarity=round(dense[i], 3),
                 path=str(s.vault / d["image"]))
        out.append(d)
    return out


# ── CLI ───────────────────────────────────────────────────────────────────────

def cmd_update(a) -> int:
    s = Settings.load()
    with pi.run_lock(pi.Config.load()) as ok:
        if not ok:
            return 0
        rep = update_descriptions(s, limit=a.limit, workers=a.workers, dry_run=a.dry_run)
        if a.dry_run:
            print("(dry run — nothing written)")
            return 0
        n = build_index(s)
    print(f"Described {rep.described} image(s)" + (f", reused {rep.reused}" if rep.reused else "")
          + (f", {rep.failed} failed" if rep.failed else "")
          + (f"; {rep.pending} still to describe (run again)" if rep.pending else "")
          + f". Index: {n} document(s).")
    return 1 if rep.failed else 0


def cmd_search(a) -> int:
    s = Settings.load()
    res = search(s, a.query, k=a.k, kind=a.kind, type_=a.type)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    for r in res:
        print(f"{r['score']:.4f}  [{r['kind']}] {r['caption']}\n        {r['image']}\n"
              f"        in: {', '.join(n for n in r['notes'] if n)}")
    return 0


def cmd_status(_a) -> int:
    s = Settings.load()
    refs = scan_note_images(s.vault)
    recs = {r["image"] for r in load_jsonl(s.records_path)}
    pages = load_jsonl(s.pages_path)
    docs = json.loads((s.state / "docs.json").read_text()) if (s.state / "docs.json").exists() else []
    print(f"Note images: {len(refs)} embedded · {len(recs & set(refs))} described · "
          f"{len(set(refs) - recs)} to describe")
    print(f"Paper pages (paper_ink): {len(pages)}")
    print(f"Search index: {len(docs)} document(s) — {s.state}")
    kinds = Counter(r.get("kind") for r in load_jsonl(s.records_path))
    if kinds:
        print("Kinds: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common()))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="image_index.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update", help="describe new images with Claude, then rebuild the local index")
    up.add_argument("--limit", type=int, help="describe at most N images this run")
    up.add_argument("--workers", type=int, default=4, help="parallel Claude calls (default 4)")
    up.add_argument("--dry-run", action="store_true")
    se = sub.add_parser("search", help="search images by meaning + keywords")
    se.add_argument("query")
    se.add_argument("-k", type=int, default=8)
    se.add_argument("--kind", help="e.g. slide, diagram, handwritten, annotated-page")
    se.add_argument("--type", choices=["note-image", "paper-page"])
    se.add_argument("--json", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    return {"update": cmd_update, "search": cmd_search, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
