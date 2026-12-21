"""Tests for image_index — fake describer + fake embedder: no network, no Claude, no model download."""
import json
import re
import zlib

import pymupdf
import pytest

import image_index as ii

DESCRIPTIONS = {
    "Note: Parallel-Matmul": {"kind": "lecture-frame", "caption": "Parallel blocked matrix multiply with parfor",
                              "description": "Shows C = C + AB with parfor loops over i and j.",
                              "text": "parfor i <- 1 to m do  T(m,n,k) = O(mnk)", "keywords": ["matmul", "parfor"]},
    "Note: Attention": {"kind": "diagram", "caption": "Multi-head attention block diagram",
                        "description": "Queries, keys and values projected per head, then concatenated.",
                        "text": "softmax(QK^T / sqrt(d_k)) V", "keywords": ["attention", "transformer"]},
}


class FakeDescriber:
    def __init__(self):
        self.calls = []

    def transcribe(self, page_jpg, ink_jpg, context, schema):
        assert page_jpg[:2] == b"\xff\xd8" and schema is ii.DESCRIBE_SCHEMA
        self.calls.append(context)
        return next(v for k, v in DESCRIPTIONS.items() if context.startswith(k))


class BowEmbedder:
    """Deterministic bag-of-words hashing embedder."""
    def _v(self, t):
        v = [0.0] * 64
        for w in re.findall(r"[a-z]+", t.lower()):
            v[zlib.crc32(w.encode()) % 64] += 1
        return v

    def embed(self, texts):
        return [self._v(t) for t in texts]

    def query(self, text):
        return self._v(text)


def png(path, shade):
    path.parent.mkdir(parents=True, exist_ok=True)
    alpha = 1 if path.suffix == ".png" else 0  # PNG screenshots carry alpha; JPEGs can't
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60 + shade, 40), alpha)
    pix.clear_with(shade)
    pix.save(path)


@pytest.fixture
def s(tmp_path):
    vault = tmp_path / "notes"
    att = vault / "knowledge" / "attachments"
    png(att / "Pasted image 1.png", 10)
    png(att / "Pasted image 2.png", 20)
    png(vault / "attachments" / "handwritten" / "2106.09685" / "p001-ink.jpg", 30)
    ml = vault / "knowledge" / "cs"
    ml.mkdir(parents=True)
    (ml / "Parallel-Matmul.md").write_text(
        "---\ntype: note\n---\n# Matmul\n\n## Work and span\n\nThe parallel loop version:\n\n"
        "![](../attachments/Pasted%20image%201.png)\n\nIt has O(n^3) work.\n")
    (vault / "knowledge" / "Attention.md").write_text(
        "# Attention\n\n![[Pasted image 2.png]]\n\n![[attachments/handwritten/2106.09685/p001-ink.jpg]]\n"
        "![remote](https://example.com/x.png)\n")
    (vault / "_inbox").mkdir()
    pages = vault / "attachments" / "handwritten" / "pages.jsonl"
    pages.write_text(json.dumps({
        "id": "arxiv:2106.09685#library#p1", "page": 1, "note": "knowledge/ml/LoRA.md",
        "paper": {"title": "LoRA", "url": "https://arxiv.org/abs/2106.09685", "key": "arxiv:2106.09685"},
        "images": {"ink": "attachments/handwritten/2106.09685/p001-ink.jpg",
                   "page": "attachments/handwritten/2106.09685/p001-page.jpg"},
        "transcription": "rank r << d, low-rank update BA", "text": "LoRA page 1 low-rank update BA rank r"}) + "\n")
    return ii.Settings(vault=vault, state=tmp_path / "state", backend="claude-cli", model="m", effort="low")


def update(s, d, **kw):
    return ii.update_descriptions(s, limit=kw.get("limit"), workers=2, dry_run=kw.get("dry_run", False),
                                  describer=d, log=lambda *_: None)


def test_scan_resolves_both_embed_styles_and_skips_handwritten(s):
    refs = ii.scan_note_images(s.vault)
    assert set(refs) == {"knowledge/attachments/Pasted image 1.png", "knowledge/attachments/Pasted image 2.png"}
    r = refs["knowledge/attachments/Pasted image 1.png"][0]
    assert r.note == "knowledge/cs/Parallel-Matmul.md" and r.heading == "Work and span"
    assert "parallel loop version" in r.context and "O(n^3) work" in r.context


def test_describes_once_then_never_again(s):
    d = FakeDescriber()
    rep = update(s, d)
    assert rep.described == 2 and len(d.calls) == 2
    assert "Section: Work and span" in next(c for c in d.calls if "Matmul" in c)
    recs = {r["image"]: r for r in ii.load_jsonl(s.records_path)}
    assert recs["knowledge/attachments/Pasted image 1.png"]["kind"] == "lecture-frame"
    d2 = FakeDescriber()
    assert update(s, d2).described == 0 and d2.calls == []


def test_moved_image_reuses_description_without_claude(s):
    update(s, FakeDescriber())
    att = s.vault / "knowledge" / "attachments"
    (att / "Pasted image 1.png").rename(att / "matmul.png")
    note = s.vault / "knowledge" / "cs" / "Parallel-Matmul.md"
    note.write_text(note.read_text().replace("Pasted%20image%201.png", "matmul.png"))
    d = FakeDescriber()
    rep = update(s, d)
    assert d.calls == [] and rep.reused == 1
    recs = {r["image"]: r for r in ii.load_jsonl(s.records_path)}
    assert "knowledge/attachments/matmul.png" in recs and "knowledge/attachments/Pasted image 1.png" not in recs


def test_limit_and_dry_run(s):
    d = FakeDescriber()
    assert update(s, d, dry_run=True).pending == 2 and d.calls == [] and not s.records_path.exists()
    rep = update(s, d, limit=1)
    assert rep.described == 1 and rep.pending == 1
    assert update(s, d).described == 1  # resumes with the rest


def test_search_finds_screenshot_and_paper_page(s):
    update(s, FakeDescriber())
    emb = BowEmbedder()
    assert ii.build_index(s, embedder=emb, log=lambda *_: None) == 3
    top = ii.search(s, "parfor matrix multiply", k=3, embedder=emb)[0]
    assert top["image"] == "knowledge/attachments/Pasted image 1.png"
    assert top["notes"] == ["knowledge/cs/Parallel-Matmul.md"] and top["path"].endswith("Pasted image 1.png")
    top = ii.search(s, "low-rank update", k=1, embedder=emb)[0]
    assert top["type"] == "paper-page" and top["page"] == 1 and top["notes"] == ["knowledge/ml/LoRA.md"]
    only = ii.search(s, "attention", kind="diagram", embedder=emb)
    assert [r["caption"] for r in only] == ["Multi-head attention block diagram"]
    assert all(r["type"] == "note-image" for r in ii.search(s, "rank", type_="note-image", embedder=emb))


def test_rebuild_only_embeds_changed_docs(s):
    update(s, FakeDescriber())
    emb = BowEmbedder()
    ii.build_index(s, embedder=emb, log=lambda *_: None)

    class Counting(BowEmbedder):
        n = 0

        def embed(self, texts):
            Counting.n += len(texts)
            return super().embed(texts)

    ii.build_index(s, embedder=Counting(), log=lambda *_: None)
    assert Counting.n == 0
