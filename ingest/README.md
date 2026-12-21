# ingest/ — getting knowledge into the vault

Two scripts:
- `paper_ink.py` turns what you write on papers into vault notes.
- `image_index.py` makes every image in the vault searchable: note screenshots and annotated paper pages. New here? Read [docs/ipad-day1.md](../docs/ipad-day1.md) first.
It is the full setup, with every app and why you need it.

Spec: the "iPad research and remote work setup" Claude Doc (Handwritten notes
pipeline). Other sources (blogs, books, lectures, voice) are scoped in
`docs/ingestion-sources.md`.

## What it does

| Source | You do (iPad) | It writes (vault) |
|---|---|---|
| `iCloud Drive/Papers/**.pdf` | Highlight, comment, write with the Pencil in Files Markup / PDF Expert / Highlights | Highlights + comments → `## Highlights`; inked pages transcribed → `## Handwritten notes` |
| `iCloud Drive/Paper Notes Inbox` | Drop photos, or GoodNotes / Notability PDF exports | Transcribed once into the paper's note, then the file moves to `processed/` |
| Zotero (optional, `"zotero"` in `sources`) | Ink / highlight in Zotero's reader | Same as Papers/ |

- **One note per paper.** It looks for the note in this order: an earlier paper-ink block for the same paper, then `zotero:`, then the arXiv id in `resource:` (or `source:`), then the title. The note is searched in `knowledge/` and `_inbox/`, so it is still found after `/librarian` moves it. If nothing matches, it makes a new `type: paper` note in `_inbox/` from `notes/_templates/paper.md`.
- **Edits in place.** Only text between `<!-- paper-ink:… -->` markers is rewritten, and `timestamp:` is bumped. Your own sections, title edits and frontmatter are left alone.
- **Incremental.** Unchanged PDFs are skipped by size and mtime. Inside a PDF, only pages whose ink changed are re-transcribed. Highlight-only changes never call Claude.
- **Images** go to `notes/attachments/handwritten/<paper>/`:
  - `pNNN-ink.jpg` is a tight crop. It is embedded, so EchoVault's generator sees it (it reads the first 5 images in a note).
  - `pNNN-page.jpg` is the full page, about 2200 px tall. It is linked but not embedded, so it doesn't use up that budget.
- **`pages.jsonl`** (in the same folder) holds one retrieval document per page: paper, page, note path, images, ink bbox, transcription, highlights, printed text, and a joined `text` field. It is upserted by page id, and note paths are refreshed every run.
- **No flashcards.** EchoVault cards the note once it is in `knowledge/` and over 80 words. At the end of each run the script lists which notes EchoVault will card and which are waiting for `/librarian`. Its eligibility rules mirror `echo-vault/backend/app/tools/vault_scan.py`.
- **Standalone handwritten notes** dropped in the inbox, if Claude judges they aren't about a paper, become a plain `type: note` in `_inbox/` instead.

## Commands

```bash
make ink-setup                          # venv + deps + ~/.config/paper-ink/config.toml
make ink-test                           # unit tests (no network, no Claude)

ingest/.venv/bin/python ingest/paper_ink.py ingest --dry-run   # = make ink-dry
ingest/.venv/bin/python ingest/paper_ink.py ingest             # = make ink
ingest/.venv/bin/python ingest/paper_ink.py ingest --generate  # then ask EchoVault to card now
ingest/.venv/bin/python ingest/paper_ink.py ingest --reprocess --only library
ingest/.venv/bin/python ingest/paper_ink.py status
```

## Config (`~/.config/paper-ink/config.toml`)

| Key | Default | Notes |
|---|---|---|
| `vault` | `<repo>/notes` | must contain `knowledge/` |
| `library` | `~/Library/Mobile Documents/com~apple~CloudDocs/Papers` | set Keep Downloaded in Finder |
| `inbox` | `…/CloudDocs/Paper Notes Inbox` | |
| `sources` | `["library", "inbox"]` | add `"zotero"` to read Zotero |
| `backend` | `"claude-cli"` | `claude -p`, counts against your plan. `"api"` = Anthropic API, billed per page |
| `model` / `effort` | `claude-opus-5-5` / `medium` | `effort = "low"` is cheaper and fine for neat handwriting |
| `echovault_repo` | empty | set to your echo-vault checkout for `--generate` |
| `state_dir` | `~/.local/state/paper-ink` | run state + lock (cron-safe) |

API credentials (only for `backend = "api"`): run `ant auth login`, or set
`ANTHROPIC_API_KEY` in `~/.zshrc`. The script never prints them.

## Image search (`image_index.py`)

Most of the vault's images are screenshots pasted into notes: lecture frames,
slides, diagrams, handwritten math. There are about 640 of them, in 177 notes.
Annotated PDF pages from `paper_ink` add more over time. `image_index.py` makes
both searchable.

- **Note images.** It finds every image embedded in a `knowledge/` or `_inbox/` note (both `![](…)` and `![[…]]` styles). Claude reads each image **once**, together with the note's title, nearest heading and surrounding text. It returns:
  - `kind` (slide, lecture-frame, diagram, handwritten, chart, code, …)
  - `caption`
  - `description`
  - `text`: a verbatim transcription of the image's text, code and math, in LaTeX
  - `keywords`
- **Where descriptions are stored.** They live in the vault at `attachments/index/images.jsonl`, keyed by content hash. An image is never re-read unless its bytes change, and a moved or renamed image reuses its description without a Claude call.
- **Paper pages** come straight from `attachments/handwritten/pages.jsonl` (transcription, highlights, printed text). They need no Claude call.
- **Search is local and hybrid.** fastembed with `BAAI/bge-small-en-v1.5` (ONNX, nothing leaves the Mac) is fused with BM25 keyword scores. Searching by meaning ("how efficient is the 1D block layout") and by exact tokens ("parfor", "SUMMA") both work. Embeddings and the model cache live in `~/.local/state/paper-ink/index/` and are rebuilt incrementally.
- **Search from Claude.** The second-brain MCP exposes `search_images(query, k?, kind?, source?)`. Results carry the image's absolute `path`, so Claude can open the hit, plus the `notes` that embed it.

```bash
make index-dry                                    # how many images still need describing
ingest/.venv/bin/python ingest/image_index.py update --limit 20   # try 20 first, check captions
make index                                        # describe the rest (+ rebuild the index)
ingest/.venv/bin/python ingest/image_index.py search "SUMMA broadcast" -k 5
ingest/.venv/bin/python ingest/image_index.py search "attention" --kind diagram
ingest/.venv/bin/python ingest/image_index.py status
```

**Cost and time.** Indexing uses the same `backend` as `paper_ink`. With `claude-cli` it runs against your plan; with `api` it is billed per image. Config keys `index_model` / `index_effort` default to your `model` and `"low"`. With 4 workers it describes about 10 images a minute, so the first backfill of about 640 images takes roughly an hour. After that, only new screenshots are read. An interrupted run keeps its progress (it checkpoints every 10 images).

## Differences from the Claude Doc

- **Lives in this repo** (`ingest/`), not `~/tools/paper-ink`, so it's versioned with the planner. The cron line changes to match (see the Day 1 guide).
- **Writes `resource:`, not `source:`.** That is the vault's OKF field, used by `notes/_templates/paper.md` and existing paper notes. Both are read when matching.
- **Uses the vault's paper template** (`notes/_templates/paper.md`: TL;DR / Problem / Method / Results / Takeaways), not the umbrella `templates/paper.md`.
