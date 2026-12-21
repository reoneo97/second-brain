# ingest/ — getting knowledge into the vault

`paper_ink.py` is the first ingestion route: it turns what you write on papers
into vault notes. New here? Read [docs/ipad-day1.md](../docs/ipad-day1.md) first.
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

## Differences from the Claude Doc

- **Lives in this repo** (`ingest/`), not `~/tools/paper-ink`, so it's versioned with the planner. The cron line changes to match (see the Day 1 guide).
- **Writes `resource:`, not `source:`.** That is the vault's OKF field, used by `notes/_templates/paper.md` and existing paper notes. Both are read when matching.
- **Uses the vault's paper template** (`notes/_templates/paper.md`: TL;DR / Problem / Method / Results / Takeaways), not the umbrella `templates/paper.md`.
