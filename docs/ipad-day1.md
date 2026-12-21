# Day 1: iPad + home Mac setup

_A start-to-finish checklist for setting up the iPad research setup and running the
first paper through it. About 3 hours. Full design: the "iPad research and
remote work setup" Claude Doc (claude.ai/artifact/7kokxjm2j3t7gwmfZ4xDXm).
Script reference: [ingest/README.md](../ingest/README.md)._

## How it fits together

```
 iPad (capture + review)                     home Mac (does the work)               homelab
 ───────────────────────                     ────────────────────────               ───────
 Safari ─ Save arXiv paper ─► iCloud Drive/Papers/*.pdf ─┐
 PDF reader: highlight, Pencil ──────────────┘           │
 Camera / GoodNotes export ─► iCloud Drive/Paper Notes Inbox ─┐
                                                         ▼    ▼
                                              paper_ink.py ingest ──► notes/_inbox/<paper>.md
                                                                          │  you write Key ideas,
                                                                          │  /librarian files it
                                                                          ▼
 Obsidian (LiveSync) ◄──── CouchDB ◄──── Obsidian on Mac   notes/knowledge/<topic>/<paper>.md
                                                                          │ Syncthing
 EchoVault web app ◄──────────────────────────────────────────────── EchoVault (cards every 3 days)
 Claude app ── Remote Control over Tailscale ──► claude remote-control (tmux)
```

Each kind of data has one home:
- **PDFs** (with your ink inside) live in iCloud `Papers/`.
- **Notes** live in the vault (`notes/`).
- **Cards** live in EchoVault.

The iPad never runs the pipeline. It reads, writes and reviews, and the Mac does the rest.

## The key apps, and why each one is there

### On the iPad

| App | Why you need it | Cost |
|---|---|---|
| **PDF reader: Files (Markup), PDF Expert or Highlights** | Your Pencil strokes, highlights and comments must be saved **inside the PDF** as standard annotations. That is the only thing `paper_ink.py` can read. GoodNotes and Notability keep ink in their own format, so don't read papers in them. | Free / paid |
| **Shortcuts** | A one-tap "Save arXiv paper" in the share sheet. It names the file by arXiv id, which lets the script fetch the real title and match the right note. | Free |
| **Obsidian + Self-hosted LiveSync** | Your second-brain vault on the iPad, so you can read the generated paper note and write "Key ideas" right after reading. LiveSync goes through your CouchDB, so there is one sync system and no conflicts. | Free |
| **Tailscale** | A private network to the home Mac from anywhere, with no open router ports. Remote Control, SSH and VS Code all ride on it. | Free |
| **Claude app** | Drives Claude Code running *on the Mac* (Remote Control). That's how you run `paper_ink.py` or `/librarian` from the couch. | Your plan |
| **EchoVault web app** (echovault.reoneo.dev, added to the Home Screen) | Where you triage and review the cards made from your notes. It works offline mid-session. | Your server |
| **Termius or Blink Shell** | SSH fallback for when Remote Control is down: `ssh home-mac`, `tmux attach`. | Free tier |
| Kindle | Books (highlights export is a later ingestion route). | Free |
| GoodNotes / Notability *(optional)* | Notebook-style handwriting that isn't on a paper. Export pages as PDF into the Paper Notes Inbox. | Paid |
| Juno / a-Shell *(optional)* | Offline Python scratchpad. | Free / paid |

### On the Mac

| App / tool | Why you need it |
|---|---|
| **Tailscale** (renamed `home-mac`, MagicDNS on) | The iPad reaches the Mac by name from anywhere. |
| **Obsidian, open at login** | LiveSync only writes iPad edits to the Mac's disk while Obsidian is open there, and the Mac's disk is what Syncthing sends to EchoVault. Obsidian closed means no new cards. |
| **Syncthing** (already a brew service) | Sends `knowledge/` and `attachments/` to the EchoVault server. |
| **Claude Code** (logged in with `/login`) | Remote Control server for the iPad. It also does the handwriting transcription by default (`backend = "claude-cli"`), so you need no API key. |
| **tmux** | Keeps the Remote Control server alive after you close the SSH or terminal session. |
| **Python 3.12 + `ingest/.venv`** | Runs `paper_ink.py` (PyMuPDF reads the PDF annotations). |
| **VS Code tunnel** *(optional)* | Full VS Code from Safari at vscode.dev. |
| Zotero *(optional)* | Only if you want citation management; the script can read its ink too. |

## Part A: the iPad (≈ 1 h)

1. **Used iPad checks at collection:**
   - A white page at full brightness shows no dead pixels.
   - The battery cycle count matches the listing.
   - The previous owner is signed out and Find My is off.
   - Charging, Pencil pairing and the cameras all work.
2. Sign in with your Apple ID, update iPadOS, turn on Find My. Fit the matte screen protector.
3. **Settings > Apple Pencil:** Scribble on, double-tap = eraser.
4. **Settings > General > Keyboard > Hardware Keyboard > Modifier Keys:** Caps Lock → Escape (for Terminal/VS Code).
5. **Files app:** create `iCloud Drive/Papers` and `iCloud Drive/Paper Notes Inbox`.
6. **Install the apps** in the table above: PDF reader, Obsidian, Tailscale, Claude, Termius/Blink, and the EchoVault web app (Safari → echovault.reoneo.dev → Share → Add to Home Screen).
7. **Focus:** create a "Reading" Focus that allows only the PDF reader, Obsidian, Kindle and Claude.
8. **Shortcuts → new shortcut "Save arXiv paper"**, shown in the share sheet for URLs:
   1. Match Text `\d{4}\.\d{4,5}` in Shortcut Input
   2. Text: `https://arxiv.org/pdf/` + Matched Text
   3. Get Contents of URL
   4. Set Name: Matched Text + `.pdf`
   5. Save File → `Papers/` with "Ask Where to Save" off

✅ **Check:** open any arXiv abstract page in Safari → Share → Save arXiv paper → the file `NNNN.NNNNN.pdf` appears in Files › Papers.

## Part B: the Mac as an always-on server (≈ 45 min)

1. Keep it awake on the charger:
   ```bash
   sudo pmset -c sleep 0 disksleep 0 displaysleep 10
   sudo pmset -a disablesleep 1      # also awake with the lid closed (undo: 0)
   pmset -g                          # check: sleep 0
   ```
2. **Battery:** keep Optimized Battery Charging on, or cap charging at 80% (AlDente).
3. **System Settings > General > Software Update > Automatic Updates:** turn off installing macOS updates and keep security responses on. With FileVault, an unplanned reboot locks you out until you're home. For planned restarts use `sudo fdesetup authrestart`.
4. **Tailscale** on the Mac and the iPad, same account, MagicDNS on, rename the Mac `home-mac`.
5. **SSH:** System Settings > General > Sharing > Remote Login on. In Termius/Blink, generate a key and add its public half to `~/.ssh/authorized_keys`.
6. **Login Items:** add Tailscale and **Obsidian**.
7. **Obsidian LiveSync on the Mac:** enter the CouchDB settings (couchdb.reoneo.dev). This is still listed as an open step in EchoVault's status file, so do it now. Then do the same in Obsidian on the iPad, opening an empty vault and letting LiveSync fill it. Don't add Obsidian Sync or iCloud on top.
8. **Remote Control in tmux:**
   ```bash
   brew install tmux python@3.12
   tmux new -As claude
   cd ~/Documents/Reo/data-science          # the folder that holds your repos
   while true; do claude remote-control --name "home-mac"; sleep 30; done
   ```
   Answer `y` to enable Remote Control and trust the folder, then detach with `Ctrl-b d`.
9. **Finder:** right-click `iCloud Drive/Papers` and `Paper Notes Inbox` → **Keep Downloaded**. Otherwise the Mac only has placeholders and the script can't see your ink.

✅ **Check (on mobile data, not home Wi-Fi):**
- `ssh home-mac` works from Termius.
- The Claude app shows **home-mac** under Remote Control.
- An edit to a note on the iPad shows up on the Mac.

## Part C: install `paper_ink.py` (≈ 20 min)

On the Mac, from the second-brain repo:

```bash
make ink-setup        # ingest/.venv + PyMuPDF + writes ~/.config/paper-ink/config.toml
make ink-test         # 12 tests, no network, no Claude calls
```

Open `~/.config/paper-ink/config.toml` and check:
- `vault` points at `second-brain/notes`.
- `library` / `inbox` point at the iCloud folders (the defaults are the standard iCloud Drive paths).
- `backend = "claude-cli"` (uses your Claude Code login, against your plan), **or** `"api"`. For `"api"`, run `ant auth login` or put `ANTHROPIC_API_KEY` in `~/.zshrc`; it is billed per page.
- `echovault_repo = "~/Documents/Reo/data-science/projects/echo-vault"`, if you want `--generate`.

✅ **Check that your reader saves ink the right way.** This is the most important test of the day:
1. On the iPad, open any paper in `Papers/`, scribble a word on page 1 and highlight one sentence.
2. On the Mac: `make ink-dry`.
3. You should see `page 1: would transcribe (library)` and `1 highlight(s)`.

If the page isn't listed, either the reader keeps ink in its own format (switch reader) or iCloud hasn't delivered the file yet (Keep Downloaded, wait a minute).

## Part D: first paper, end to end (≈ 30 min)

1. **Save:** on an arXiv page, Share → Save arXiv paper.
2. **Read** in the Reading Focus. Highlight, comment, and work things out with the Pencil.
3. **Ingest** at the Mac, or ask a Remote Control session from the iPad:
   ```bash
   make ink          # or: ingest/.venv/bin/python ingest/paper_ink.py ingest
   ```
   You get a new note `notes/_inbox/<Paper title>.md` from your paper template, with `## Highlights` and `## Handwritten notes` filled in.
4. **Make it yours:** in Obsidian, fill the TL;DR / Problem / Method in your own words. Then run `/librarian` (launch Claude in `notes/`) to file it into `knowledge/<topic>/`.
5. **Cards:** EchoVault cards it on its next run (every 3 days, 03:00 SGT). To card it now, use either:
   - `ingest/.venv/bin/python ingest/paper_ink.py ingest --generate` (needs `echovault_repo`), or
   - the Generate page in the EchoVault web app.
6. **Triage** on the iPad: EchoVault → Triage. Accept, edit or reject each card; rejection reasons feed EchoVault's evals.

✅ **Check:** `ingest/.venv/bin/python ingest/paper_ink.py status` shows the paper, its note now under `knowledge/`, and "EchoVault: cards". A note under 80 words is listed as "write a bit more".

## Part E: make your existing images searchable (≈ 1 h, unattended)

Your vault already holds about 640 screenshots: lecture frames, slides, diagrams.
`image_index.py` has Claude read each one once (caption, description, verbatim
math and text) and builds a local search index over them and over your annotated
paper pages.

```bash
make index-dry                                                    # how many to describe
ingest/.venv/bin/python ingest/image_index.py update --limit 20   # sample: check the captions look right
make index                                                        # the rest, about an hour; safe to interrupt
```

✅ **Check:** `ingest/.venv/bin/python ingest/image_index.py search "<a slide you remember>" -k 3` finds it.
In a Claude session launched in the second-brain repo, the `search_images` tool does the same and opens the image.

## Optional: run it every hour

`crontab -e`:

```cron
0 * * * * cd ~/Documents/Reo/data-science/second-brain && ingest/.venv/bin/python ingest/paper_ink.py ingest >> ~/Library/Logs/paper-ink.log 2>&1; cd ingest && .venv/bin/python image_index.py update >> ~/Library/Logs/paper-ink.log 2>&1
```

- macOS blocks cron from iCloud Drive until you allow it: System Settings > Privacy & Security > **Full Disk Access** → add `/usr/sbin/cron`.
- Overlapping runs are safe: a second run sees the lock and skips.
- The `image_index` step costs nothing when there are no new images. It only reads new screenshots and newly annotated pages.
- If the log shows Claude auth errors under cron (`claude -p` can't reach your login from cron's environment), set `backend = "api"` for unattended runs, or just run it on demand from Remote Control.

## Daily and weekly habits

- **Daily, 10 min:** triage new cards and do due reviews in the EchoVault web app.
- **Weekly, 20 min:**
  - Skim `Papers/` for unread saves.
  - Run `/librarian` on paper notes still in `_inbox/`.
  - Run `paper_ink.py status` and skim new handwritten sections for misreadings. Fix them in the note; the fix holds until you ink that page again.
  - Check `tmux attach -t claude`, disk space, and pending macOS updates.

## Day 1 gotchas

| Symptom | Fix |
|---|---|
| `ingest --dry-run` lists nothing after you wrote on a page | The reader stores ink in its own format (use Files Markup / PDF Expert / Highlights), or the Mac has only an iCloud placeholder (Keep Downloaded). The run also lists any files not downloaded yet. |
| Handwriting went to a new `_inbox/` note instead of your existing one | The existing note has no arXiv link in `resource:` and a different title. Add the arXiv URL to `resource:`, move the block across, and delete the stray note. Future runs find it by its paper-ink markers. |
| Wrong title on a non-arXiv paper | Edit the title in the note; it's never overwritten. Don't rename the PDF after annotating it, because its filename is its id. |
| No cards after filing | The note is under 80 words, or Obsidian is closed on the Mac (so LiveSync/Syncthing never saw it). Run `make status` in echo-vault. |
| Mac not under Remote Control | `ssh home-mac`, `tmux attach -t claude` (the loop restarts it), and check `pmset -g`. |

## Not on Day 1

These are the other information sources: blogs, Kindle highlights, lecture transcripts, voice, and standalone handwritten notes beyond the inbox route. They are scoped in `docs/ingestion-sources.md`, with open questions for you. They'll reuse the same normalize → `_inbox/` → `/librarian` → EchoVault shape.
