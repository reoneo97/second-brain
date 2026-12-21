"""Tests for paper_ink — synthetic PDFs with real annotations, a fake transcriber, no network/LLM."""
import json
import shutil

import pymupdf
import pytest

import paper_ink as pi

PAPER_TEMPLATE = """---
type: paper
title: "{{title}}"
resource:         # arXiv / DOI / URL of the paper
tags:
  - paper
timestamp: {{date:YYYY-MM-DD}}
---

> **TL;DR** — one or two lines.

## Problem

## Takeaways
"""


class FakeTranscriber:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or {}

    def transcribe(self, page_jpg, ink_jpg, context, schema):
        self.calls.append(context)
        assert page_jpg[:2] == b"\xff\xd8" and ink_jpg[:2] == b"\xff\xd8"  # real JPEGs
        out = {"markdown": f"note #{len(self.calls)}: $W = W_0 + BA$"}
        if "kind" in schema["properties"]:
            out.update({"kind": "paper", "title": "", "arxiv_id": ""}, **self.reply)
        return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault = tmp_path / "notes"
    (vault / "knowledge" / "ml").mkdir(parents=True)
    (vault / "_inbox").mkdir()
    (vault / "_templates").mkdir()
    (vault / "_templates" / "paper.md").write_text(PAPER_TEMPLATE)
    lib, inbox = tmp_path / "Papers", tmp_path / "Inbox"
    lib.mkdir(), inbox.mkdir()
    monkeypatch.setattr(pi, "arxiv_title", lambda _id: "LoRA: Low-Rank Adaptation of Large Language Models")
    cfg = pi.Config(vault=vault, library=lib, inbox=inbox, sources=["library", "inbox"],
                    state_dir=tmp_path / "state")
    return cfg


def make_pdf(path, pages=2, ink_on=(1,), highlight=True, extra_stroke=False):
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page()
        p.insert_text((72, 100), f"Low-rank adaptation freezes the pretrained weights. Page {i + 1}.", fontsize=11)
        if highlight and i == 0:
            q = p.search_for("freezes the pretrained weights")[0]
            a = p.add_highlight_annot(q)
            a.set_info(content="key trick")
            a.update()
        if i + 1 in ink_on:
            strokes = [[(100, 300), (200, 320), (300, 310)]]
            if extra_stroke:
                strokes.append([(100, 400), (250, 420)])
            p.add_ink_annot(strokes).update()
    doc.save(path)


def run(cfg, t, **kw):
    kw.setdefault("dry_run", False)
    kw.setdefault("reprocess", False)
    kw.setdefault("only", None)
    return pi.ingest(cfg, transcriber=t, **kw)


def test_creates_inbox_note_from_template(env):
    make_pdf(env.library / "2106.09685.pdf")
    t = FakeTranscriber()
    rep = run(env, t)
    assert len(t.calls) == 1  # only page 1 has ink
    note = next((env.vault / "_inbox").glob("*.md"))
    text = note.read_text()
    assert note.name == "LoRA Low-Rank Adaptation of Large Language Models.md"
    assert "resource: https://arxiv.org/abs/2106.09685" in text
    assert "## Highlights" in text and "“freezes the pretrained weights”" in text and "key trick" in text
    assert "## Handwritten notes" in text and "$W = W_0 + BA$" in text
    assert "![[attachments/handwritten/2106.09685/p001-ink.jpg]]" in text
    assert "[[attachments/handwritten/2106.09685/p001-page.jpg|full page]]" in text
    assert (env.vault / "attachments/handwritten/2106.09685/p001-ink.jpg").exists()
    assert "## Problem" in text  # template sections kept
    assert rep.touched == {note}
    # page context sent to Claude includes that page's highlight and printed text
    assert "freezes the pretrained weights" in t.calls[0] and "<printed_page_text>" in t.calls[0]
    rows = [json.loads(line) for line in (env.vault / "attachments/handwritten/pages.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["page"] == 1 and rows[0]["paper"]["arxiv_id"] == "2106.09685"
    assert "$W = W_0 + BA$" in rows[0]["text"] and rows[0]["note"].startswith("_inbox/")


def test_rerun_is_noop_and_new_ink_redoes_only_that_page(env):
    pdf = env.library / "2106.09685.pdf"
    make_pdf(pdf)
    run(env, FakeTranscriber())
    t2 = FakeTranscriber()
    run(env, t2)
    assert t2.calls == []
    make_pdf(pdf, ink_on=(1, 2))  # ink added on page 2; page 1 unchanged
    t3 = FakeTranscriber()
    run(env, t3)
    assert len(t3.calls) == 1 and "page 2" in t3.calls[0]
    text = next((env.vault / "_inbox").glob("*.md")).read_text()
    assert text.count("## Handwritten notes") == 1
    assert text.index('page="1"') < text.index('page="2"')
    make_pdf(pdf, ink_on=(1, 2), extra_stroke=True)  # more ink on both pages
    t4 = FakeTranscriber()
    run(env, t4)
    assert len(t4.calls) == 2


def test_finds_note_after_librarian_move_and_keeps_user_edits(env):
    pdf = env.library / "2106.09685.pdf"
    make_pdf(pdf)
    run(env, FakeTranscriber())
    src = next((env.vault / "_inbox").glob("*.md"))
    filed = env.vault / "knowledge" / "ml" / "LoRA.md"
    text = src.read_text().replace("## Problem\n", "## Problem\n\nMy own words about the problem.\n")
    text = text.replace('title: "LoRA: Low-Rank Adaptation of Large Language Models"', 'title: "LoRA (my title)"')
    filed.write_text(text)
    src.unlink()
    make_pdf(pdf, ink_on=(1, 2))
    rep = run(env, FakeTranscriber())
    assert rep.touched == {filed} and not list((env.vault / "_inbox").glob("*.md"))
    out = filed.read_text()
    assert "My own words about the problem." in out and 'title: "LoRA (my title)"' in out
    assert out.count('<!-- paper-ink:page src="library"') == 2
    assert f"timestamp: {pi.today()}" in out
    row = json.loads((env.vault / "attachments/handwritten/pages.jsonl").read_text().splitlines()[0])
    assert row["note"] == "knowledge/ml/LoRA.md"  # page-1 record refreshed to the new path


def test_matches_existing_note_by_resource_arxiv_id(env):
    existing = env.vault / "knowledge" / "ml" / "LoRA.md"
    existing.write_text("---\ntype: paper\ntitle: LoRA\nresource: https://arxiv.org/pdf/2106.09685\n---\n\nBody.\n")
    make_pdf(env.library / "2106.09685v2.pdf")
    rep = run(env, FakeTranscriber())
    assert rep.touched == {existing} and not rep.created


def test_unannotated_pdf_is_silent_and_dry_run_writes_nothing(env, capsys):
    make_pdf(env.library / "clean.pdf", ink_on=(), highlight=False)
    make_pdf(env.library / "2106.09685.pdf")
    rep = run(env, FakeTranscriber(), dry_run=True)
    out = capsys.readouterr().out
    assert "clean.pdf" not in out and "would transcribe" in out
    assert not rep.touched and not list((env.vault / "_inbox").glob("*.md"))
    assert not (env.state_dir / "state.json").exists()


def test_inbox_photo_camera_name_title_from_claude_then_processed(env):
    shutil.copy(_jpeg(env.inbox.parent), env.inbox / "IMG_1234.jpg")
    t = FakeTranscriber(reply={"title": "Attention Is All You Need", "arxiv_id": "1706.03762"})
    rep = run(env, t, only="inbox")
    assert len(t.calls) == 1 and "Read the paper's title" in t.calls[0]
    note = next((env.vault / "_inbox").glob("*.md"))
    assert note.name == "Attention Is All You Need.md"
    assert "resource: https://arxiv.org/abs/1706.03762" in note.read_text()
    assert "IMG_1234.jpg · page 1" in note.read_text()
    assert not (env.inbox / "IMG_1234.jpg").exists() and (env.inbox / "processed" / "IMG_1234.jpg").exists()
    assert rep.created == {note}


def test_inbox_photo_joins_existing_paper_note_single_section(env):
    make_pdf(env.library / "2106.09685.pdf")
    run(env, FakeTranscriber())
    note = next((env.vault / "_inbox").glob("*.md"))
    shutil.copy(_jpeg(env.inbox.parent), env.inbox / "LoRA Low-Rank Adaptation of Large Language Models.jpg")
    run(env, FakeTranscriber(), only="inbox")
    text = note.read_text()
    assert text.count("## Handwritten notes") == 1 and 'src="inbox:' in text
    assert len(list((env.vault / "_inbox").glob("*.md"))) == 1


def test_inbox_standalone_note_becomes_type_note(env):
    shutil.copy(_jpeg(env.inbox.parent), env.inbox / "IMG_0001.jpg")
    run(env, FakeTranscriber(reply={"kind": "note", "title": "Ideas on reward shaping"}), only="inbox")
    text = (env.vault / "_inbox" / "Ideas on reward shaping.md").read_text()
    assert text.startswith("---\ntype: note\n")


def test_failed_page_is_retried_next_run(env):
    make_pdf(env.library / "2106.09685.pdf")

    class Boom(FakeTranscriber):
        def transcribe(self, *a):
            raise pi.TranscribeError("network down")

    rep = run(env, Boom())
    assert rep.failed == 1 and not rep.touched
    t = FakeTranscriber()
    run(env, t)
    assert len(t.calls) == 1


def test_echovault_status(env):
    n = env.vault / "knowledge" / "ml" / "x.md"
    n.write_text("---\ntype: paper\n---\n" + "word " * 79)
    assert "under 80" in pi.echovault_status(env.vault, n)
    n.write_text("---\ntype: paper\n---\n" + "word " * 80)
    assert pi.echovault_status(env.vault, n) == "cards"
    n.write_text("---\ntype: paper\nflashcards: false\n---\n" + "word " * 80)
    assert pi.echovault_status(env.vault, n) == "flashcards: false"
    c = env.vault / "knowledge" / "career" / "y.md"
    c.parent.mkdir()
    c.write_text("word " * 100)
    assert pi.echovault_status(env.vault, c) == "outside EchoVault's scope"
    i = env.vault / "_inbox" / "z.md"
    i.write_text("word " * 100)
    assert "librarian" in pi.echovault_status(env.vault, i)


def test_upsert_region_only_touches_markers():
    text = "---\ntype: paper\n---\n\nmine\n\n## Highlights\n\nmy own line\n"
    out = pi.upsert_region(text, "highlights", "k", "A", "Highlights")
    assert out.count("## Highlights") == 1 and "my own line" in out
    out2 = pi.upsert_region(out, "highlights", "k", "B", "Highlights")
    assert "A\n" not in out2 and "B" in out2 and "my own line" in out2 and out2.startswith(text.split("## H")[0])


def _jpeg(d):
    p = d / "photo.jpg"
    if not p.exists():
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 300), 0)
        pix.clear_with(200)
        pix.save(p)
    return p


def test_api_transcriber_request_and_refusal(monkeypatch):
    import types
    import anthropic

    sent = {}

    class FakeMessages:
        def __init__(self, stop="end_turn"):
            self.stop = stop

        def create(self, **kw):
            sent.update(kw)
            return types.SimpleNamespace(
                stop_reason=self.stop, stop_details=types.SimpleNamespace(category="bio"),
                content=[types.SimpleNamespace(type="text", text='{"markdown": "$x$"}')])

    client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=FakeMessages()))
    monkeypatch.setattr(anthropic, "Anthropic", lambda: client)
    t = pi.ApiTranscriber("claude-opus-5-5", "medium")
    assert t.transcribe(b"page", b"ink", "ctx", pi.PAPER_SCHEMA) == {"markdown": "$x$"}
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default"
    assert sent["output_config"]["format"]["schema"] == pi.PAPER_SCHEMA
    assert [b["type"] for b in sent["messages"][0]["content"]] == ["image", "image", "text"]
    client.beta.messages = FakeMessages("refusal")
    with pytest.raises(pi.TranscribeError, match="declined"):
        t.transcribe(b"page", b"ink", "ctx", pi.PAPER_SCHEMA)
