# Decision log (ADR)

Lightweight architecture decision records for the second-brain system — the
*why/history* behind the current design. `system-design.md` records the *what*;
this records why we chose it and what we rejected. Newest at the bottom. Format:
context → decision → why → rejected.

---

## ADR-001 — Two source-of-truth stores: Obsidian (knowledge) + Notion (tasks)
- **Context:** want one system for knowledge + task/project planning.
- **Decision:** knowledge lives in an Obsidian Markdown vault; task state in Notion.
- **Why:** one source of truth per concern; each store fits its data (files for
  durable knowledge, Notion UI for churny task state). Claude is the bridge.
- **Rejected:** tracking task status inside the vault; a single tool for both.

## ADR-002 — No spaced-repetition scheduling in the planner
- **Decision:** dropped SM-2/Anki-style scheduling from the core system.
- **Why:** Reo didn't want the bookkeeping. Retention lives in **EchoVault** (a
  separate service) via note-diff flashcards; `grill-me` is on-demand reasoning,
  not retention.

## ADR-003 — Reuse the existing `data-science-notes` vault as the knowledge store
- **Context:** a fresh vault was built first, then reconsidered.
- **Decision:** fold knowledge into Reo's existing established vault rather than a
  new one; the 12 distilled notes were migrated in.
- **Why:** build on the established, git-versioned, daily-driver vault instead of
  fragmenting knowledge across two places.

## ADR-004 — OKF frontmatter + Markdown relative links
- **Decision:** all notes follow Open Knowledge Format (`type` required, +
  `resource`/`timestamp`/`tags`); links are Markdown relative links, not
  `[[wikilinks]]` (placeholders to non-existent notes stay as wikilinks).
- **Why:** OKF is a vendor-neutral, human- + agent-readable standard (Google's
  "LLM-wiki pattern"). Markdown links are portable and can reach **across repos**
  (a stated goal); wikilinks can't leave the vault.
- **Rejected:** keeping wikilinks (not portable); a bespoke frontmatter schema.

## ADR-005 — Umbrella-rooted layout; two agents by launch location; two git repos
- **Decision:** `second-brain/` is the umbrella (planner + orchestration); the
  vault is nested at `notes/`. Launch Claude at the umbrella for the planner
  agent, at `notes/` for the knowledge agent. Umbrella and `notes/` are
  **separate git repos** (umbrella gitignores `notes/` + private `import/`).
- **Why:** physical realization of the two-agent split; keeps the shareable
  agentic framework separate from private knowledge content.
- **Rejected:** two fully-separate sibling repos (more churn); a git submodule
  (overkill, pins private notes).

## ADR-006 — Vault-canonical, Notion as supplementary mirror
- **Decision:** the vault is the canonical source of truth. Notion mirrors only
  the plan/task slice (`type: task`/`plan` files) — the **whole file**
  (frontmatter→properties, body→page content). Reconciliation is
  **last-writer-wins by timestamp** (OKF `timestamp` vs Notion `last_edited_time`);
  a user edit in Notion flows back to the vault.
- **Why:** vault is the better medium for agents (Markdown + git); Notion is the
  better medium for human actions (checkboxes, mobile). Explicit reconciliation
  avoids the two-editable-copies drift problem.
- **Rejected:** Notion as source of truth; periodic one-way exports as the primary.

## ADR-007 — Intelligence = custom MCP server + text skills; model-agnostic
- **Decision:** a custom MCP server exposes the vault + scheduling as mechanical
  tools; skills are editable text workflows with heuristics; the conversational
  layer is not built (Claude/local model). First deliverable = the time-blocking
  planner (`plan-day` + MCP tools).
- **Why:** MCP is model- and harness-agnostic (Claude today, Ollama later);
  keeping intelligence in tools + text keeps the model swappable.
- **Rejected:** hardcoding workflow logic into tools; a bespoke conversational UI.

## ADR-008 — Indexing: automatic `_index.md` + curated MOCs
- **Decision:** per-folder `_index.md` is auto-generated (exhaustive, script-run);
  curated Maps of Content (MOCs / Permanent Notes) are a separate, manual layer.
- **Why:** the two answer different questions ("what's here?" vs "what matters?").
  Keep curation human, assembly automatable (e.g. a `moc:`/`starred` frontmatter
  marker the agent assembles from).

## ADR-009 — `docs/` folder + this decision log
- **Decision:** `second-brain/docs/` holds all system documentation
  (`system-design.md`, this ADR log, future roadmap).
- **Why:** design rationale lived only in chat; `system-design.md` captured the
  "what" but not the "why". This log makes the reasoning durable so
  stateless-by-design sessions can re-read it.

## ADR-010 — Task model = containers (files) + steps (checkboxes)
- **Decision:** a `type: task` file is a **container** (phase/project) holding
  shared classification + a `status` rollup; the **step** — a `- [ ]` checkbox in
  its body — is the atomic schedulable/completable unit, addressed by
  `"<path>:<line>"`. Per-step metadata is inline (`[size:: S|M|L]`, `📅`, `[↗]`);
  steps inherit the container's classification. The MCP flips accordingly
  (`list_tasks` returns steps; `list_projects` returns containers) and **edits
  only in place** — no write reflows a file.
- **Why:** (1) the step id matches the Time Blocks plugin's own `path:line`
  scanner format, so scheduled steps get native completion + click-to-source
  (the earlier line-2 anchor was a dead link); (2) a time block is step-sized
  (30–120 min), not whole-task-sized; (3) shared frontmatter lives once, not
  copied across dozens of files; (4) the agent reads one coherent file per phase
  instead of many atomized ones. In-place-only writes are forced by line
  addressing — a reflow would orphan every step id and existing block.
- **Cost accepted:** steps can't hold YAML, so `size` (and any per-step field)
  goes inline as a Dataview field; the MCP gained a checklist parser.
- **Rejected:** one-file-per-task (frontmatter repetition, mis-sized blocks,
  dead Time Blocks link); a Notion row per step (steps stay page-body checkboxes,
  so Notion sync granularity is unchanged).
- **Migration:** the 41 atomized task files compacted to 10 containers
  (4 embedding phases, 4 learning tracks, CS336, planner-agent). Safe to drop the
  old per-task uuids — nothing had synced to Notion yet (`notion_id` all empty).

## ADR-011 — repo → vault sync via the project's Claude memory (one-directional)
- **Decision:** a local project repo is the **source of truth for its own
  execution**; the vault container mirrors it. Sync is **one-directional
  (repo → vault)** — the repo owns step `done`-state, new deliverables, and phase
  `status`; the vault owns order, priority, and all scheduling. The feed is the
  project's **Claude memory** (`~/.claude/projects/<slug>/memory/`, esp.
  `type: project` files); a container declares its upstream with `repo:` +
  `memory:` frontmatter. `/sync-project` reads → interprets → proposes → applies.
- **Why:** (1) one-directional avoids the two-writers-clobber problem (unlike
  Notion, which is bidirectional for the *human-editing* slice); (2) the memory is
  already a curated, *typed* summary — a far lower-noise interface than git diffs;
  (3) the mangled memory-dir slug isn't reliably reversible from the repo path
  (hyphens vs slashes are ambiguous), so the container stores `memory:` explicitly.
- **Fault tolerance:** Claude Code's memory schema drifts as the harness evolves,
  so the MCP tool (`read_project_status`) is a **dumb pipe** — it returns loose
  `{description, type, modified, body}` blobs keyed off stable anchors (frontmatter
  delimiters + prose), and the **skill's LLM does the interpretation**. Because the
  consumer is a language model, unknown fields degrade to "read the prose" instead
  of breaking a parser. Tolerance lives in the skill, not the pipe — the same
  mechanical-MCP / reasoning-skill split as everything else.
- **Deferred:** promoting reusable *learnings* (gotchas, design lessons) from
  memory into knowledge notes — interesting, `/librarian`-flavoured, opt-in later.
  A repo-committed `.second-brain/status.md` contract (portable, git-tracked) is
  the graduation target from reading `~/.claude` memory directly.

## ADR-012 — Habits are a distinct kind, not project steps (to build)
- **Decision:** model **habits** (fitness, reading, …) separately from project
  **steps**. A project step *burns down* (finite, completable; progress = done/
  total); a habit *recurs* (never "done"; progress = adherence/streak). Mark habit
  containers `kind: habit`; a habit line carries a **cadence** inline,
  `- [ ] Strength session [freq:: 3x/week] [size:: M]`. The planner **reserves
  habit slots first, off the top of weekly capacity** (protected — scheduled
  regardless of project progress), so the *remaining* capacity is what project
  steps compete for. Habits are tracked by **adherence** (2/3 this week), not
  done/total, and `/plan-week` regenerates their blocks each week from the cadence
  — nothing gets permanently ticked.
- **Why:** forcing habits into the burn-down step model is wrong — ticking
  "strength session" advances no project and recurs next week, and a habit
  container's done/total is meaningless. Habits sit **between the routine layer
  (working-hours window) and the task layer**: a *floor you protect*, not a queue
  you drain. Scheduling them first is exactly the "always make time even with no
  progress" property.
- **Touches (small):** MCP — recognise `kind: habit`, parse `[freq:: ]`, skip
  burn-down progress for them. `/plan-week` — reserve habit slots first; report
  adherence. Reviews — an adherence/streak metric alongside the execution score.
  Note habits **reduce** the project budget (3× 1h strength ≈ 3h of ~9h/week).
- **Two flavors:** *fixed-cadence* habits (`[freq:: 3x/week]`, constant load) vs
  *dynamic-load* habits whose size is set by **data each day**. EchoVault
  spaced-repetition review is the dynamic case: its block size = today's
  `reviews_due` count → minutes, not a fixed cadence. The retention pillar
  (EchoVault → `knowledge/`) lands as a dynamic-load habit + `/review` skill —
  the bridge between the knowledge pillar (content) and the planner (scheduling);
  adherence = the streak / queue-cleared.
- **Status:** design only — build after the first `/plan-cycle` run (which is
  currently editing the fitness/personal containers). Fitness + reading/lifestyle
  are the first `kind: habit` containers; EchoVault review is the first
  dynamic-load one.
- **Rejected:** Obsidian-Tasks `🔁` recurrence as the mechanism (MCP doesn't parse
  it, and it still models a burn-down tick); a fully separate habit-tracker outside
  the vault (loses the shared MCP + Time Blocks scheduling path).

## ADR-014 — EchoVault: manifest over git-diff; agent-first over extraction
- **Decision:** two changes to EchoVault's design, full rationale + architecture
  in [`docs/echo-vault-redesign.md`](echo-vault-redesign.md):
  1. **Change detection** moves from `git add -A && git commit` checkpoints to a
     content manifest (`notes/EchoVault/manifest.json`, gitignored) — plugin-side
     only, no backend contract change.
  2. **Card generation** moves from single-shot LLM extraction to a multi-step
     reasoning pipeline (survey → contextualize vs. existing cards/related notes
     → decide → draft → self-critique → return) — implemented **inside** the
     existing `/generate-flashcards-batch` handler, same request/response shape.
- **Why:** (1) `git add -A` as a checkpoint collides with the vault's other
  independent committers (planner, `/distill`, `/librarian`, Obsidian) — a real
  conflict found while integrating, not hypothetical (see the redesign doc §3).
  (2) Extraction alone has no memory of its own output: EchoVault's own logs show
  near-duplicate "What is FastAPI?" cards across five notes and a generated card
  with `correct_answer: null` — concrete evidence a stateless single-shot call
  caps out on quality, depth calibration, and cross-note connection.
- **Constraint (non-negotiable):** the **Obsidian plugin's existing API contract
  is preserved** — `/generate-flashcards-batch`, `/feedback`, `/health`,
  `/config` keep their shapes. The plugin is the existing UI and is not being
  replaced; only the backend's internal implementation of that contract gets
  smarter. The second-brain integration (`generate_cards`, `reviews_due`,
  `grade_review`) is a **thin client of the same contract + shared card store**,
  not a rival pipeline — grading in Obsidian and grading via a second-brain
  review update the same state.
- **Rejected:** scoping `knowledge/` into its own nested git repo to solve the
  commit-ownership conflict (fragments history — my `/distill`/`/librarian`
  commits would go through a different repo than EchoVault diffs, breaking its
  own mechanism for anything I write); moving generation entirely into a
  second-brain skill bypassing the backend (would orphan the Obsidian plugin's
  existing "generate" command).
- **Status:** design only. See the redesign doc for the full build sequence.

## ADR-013 — Cycle goals: the rung between VISION aims and containers (to build)
- **Decision:** each 12-week cycle has **1–3 explicit goals** — concrete,
  measurable outcomes for the cycle — stored as a first-class `## Goals` section
  in `cycles/<cycle>.md`. Each goal names: a one-line **measurable outcome** (its
  definition of done), the **VISION 1-year aim** it serves, and the **containers**
  that realize it. The cycle file is the **goal authority** — the goal→containers
  mapping lives there; no per-container `goal:` field needed.
- **Why:** today a cycle is just a bag of containers sharing a `cycle:` id — the
  question "what are we actually trying to *achieve* these 12 weeks?" is implicit.
  12 Week Year centres on 1–3 twelve-week goals with weekly tactics; without them
  there's nothing to measure the cycle against, and weekly/daily work can't check
  that it ladders up. This is the intermediate rung:
  **VISION 1-year aim → cycle goal (12-wk, measurable) → containers → steps.**
- **Model:** goals live in the cycle file; `/plan-cycle` Phase 1 **scores each
  goal's progress** (from its containers' done-state + habit adherence) and rolls
  goals up to VISION aims across cycles (the per-aim ledger, ADR-010/plan-cycle);
  `/plan-week` keeps the week's picks laddering to a goal.
- **Touches:** `/plan-cycle` Phase 2 — formalise a `## Goals` structure written to
  the cycle file (outcome · DoD · VISION aim · containers). `/plan-week` + reviews —
  report progress **per cycle goal**, not only per container.
- **Status:** design; formalise in `/plan-cycle` after the current run. The running
  `2026-Q4-self-build` cycle can be retrofitted with a Goals section.
- **Rejected:** a per-container `goal:` field (extra bookkeeping — the cycle-file
  mapping suffices); goals as freeform prose only (unmeasurable, unreferenceable).

## ADR-015 — repo → vault sync via a committed status-file contract, opt-in tracking (supersedes ADR-011)
- **Decision:** `/sync-project` reads a small **git-tracked file inside the
  project repo**, `.second-brain/status.md` (frontmatter `type: progress`,
  `repo`, `updated`; body = `## Completed` / `## In progress` / `## Blocked`),
  instead of Claude Code's own `~/.claude/projects/<slug>/memory/` dir. A
  container declares tracking via `repo:` (+ optional `status_file:` override)
  — `memory:` is retired. `read_project_status` reads only this file; still a
  dumb pipe, no interpretation. `/track-project` (new skill) is the one-time
  setup that scaffolds the status file in the target repo, links the container,
  and registers the project in `planning-config.md`'s **Tracked projects**
  list — `/sync-project` never scans untracked repos.
- **Why:**
  1. **Portability across machine and harness.** `~/.claude/projects/...` is
     local to whichever machine ran the coding session and internal to Claude
     Code's own memory format. A file committed in the project's own repo
     travels via that repo's git remote — `/sync-project` sees current status
     regardless of which machine did the work, and regardless of which agent
     harness wrote it (Claude Code today; a prospective **Hermes-harness /
     OpenRouter setup running on a home server**, per the decentralized-
     deployment sketch, tomorrow — see `docs/decentralized-deployment.md`
     §3.3). This was flagged as the "graduation target" in ADR-011 itself.
  2. **Explicit opt-in at scale.** As the number of side projects grows, an
     always-on progress-feed reader across every repo isn't wanted — only a
     couple of projects should ever be "live" for sync at a time. The
     mechanism was already structurally opt-in (a container only has a link if
     you add one), but there was no visible index of what's tracked; the
     `planning-config.md` list makes that legible, and `/track-project` makes
     opting a project in a deliberate, repeatable action instead of a manual
     frontmatter edit.
  3. **A fixed-shape feed is cheaper to diff.** The old design read an entire
     memory directory (an index + N loose blobs) and re-derived state from
     prose every run. One small file, overwritten (not appended) each session,
     with three named sections, is a strictly smaller and more stable target —
     still schema-tolerant (the skill still just reads prose), but with far
     less to sift through.
- **Migration:** `cs336.md` moved from `memory:` to `repo:`-only (default
  status-file path); its repo got a seeded `.second-brain/status.md`. No other
  container used `memory:` yet, so this is a clean cutover, not a dual-path
  compatibility shim.
- **Deferred:** an automated nudge (session-end hook, or an instruction baked
  into a tracked repo's own `CLAUDE.md`/`AGENTS.md` — `/track-project` offers
  to add one) to actually keep `updated:`/the three sections current; without
  it the contract can go stale like any hand-maintained file. `/track-project`
  deliberately skips this step when a repo's agent-instructions file reads as
  third-party content (e.g. shared course guidelines) rather than the user's
  own — those need the user's manual say-so.

## ADR-016 — Notion `sync_plans` fixed for the data-source API split; habit occurrences get their own synthetic rows
- **Decision (bugfix):** Notion's 2025-09-03 API version moved a database's
  schema/rows behind a separate **data source** object — `databases.retrieve`
  no longer returns `properties`, and `pages.create` needs a `data_source_id`
  parent, not a bare `database_id`. `_preflight` and page-creation in
  `notion.py` now target `config.NOTION_DATA_SOURCE_ID`. Discovered because
  every live `sync_plans(dry_run=false)` call was erroring (`KeyError:
  'properties'`) the first time it was actually exercised end-to-end.
- **Decision (feature):** `sync_plans`'s container-level Date property now
  falls back to the **latest `due:` among a container's steps** when no
  explicit `date:` frontmatter is set (containers never set one in practice).
  Separately, a new `sync_habit_occurrences(week_start)` pushes **one
  standalone Notion row per `kind: habit` step scheduled that week** (read
  from Time Blocks) — because a habit container recurs and never has a real
  due date, its container-level row was invisible on Notion's calendar view
  even after the Date-fallback fix. Each occurrence row is synthetic (title =
  `"<step title> — <weekday date>"`, its own real `Date`) and, unlike
  `sync_plans`, writes nothing back to the vault — there's no 1:1 vault file
  per occurrence to hold a `notion_id`. Dedup is by exact (Title, Date) lookup
  in Notion itself (`_find_existing`), so re-running for the same week is safe.
  `/plan-week` calls it as its final step (13), after the guideline schedule
  is written; `sync_plans` for containers stays a separate, on-demand call.
- **Why:** the only way to represent "this habit happens Wed and Sat this
  week" on a date-driven calendar view is per-occurrence rows with real dates —
  a single container row can carry at most one date, which doesn't fit a
  recurring thing scheduled on several different days.
- **Also:** secrets moved to `mcp/.env` (gitignored, loaded via
  `python-dotenv`) instead of requiring them in the MCP server's registered
  env block in `~/.claude.json` — easier to set up and rotate.
- **Superseded by ADR-017 within the same day:** the create-only limitation
  noted here, and `sync_plans` itself, were both replaced — see below.

## ADR-017 — Retire container-level Notion pages entirely; Notion is a pure tactical dashboard
- **Decision:** `sync_plans` (one Notion page per `type: task` container, full
  checklist in the body) is **removed**. `sync_habit_occurrences` is
  generalized into a single `sync_occurrences(week_start)` that covers *every*
  schedulable item — both `kind: habit` occurrences and any regular step whose
  `due:` falls that week — as standalone rows. Notion no longer holds a
  full mirror of any container; it holds only `Title` (`"<step> — <date>"`),
  `Date`, `Priority`, `Category`, `Status` per item. The 5 already-created
  container pages were archived (Notion trash, 30-day recovery) and their
  containers' `notion_id`/`last_synced` cleared back to null.
- **Upsert, not create-once:** rows are keyed by exact **(Title, Date)** — a
  step has no stable Notion-side id (`path:line` isn't a property), so an
  existing match gets `pages.update` (Status/Priority/Category refreshed) and
  a new one gets `pages.create`. This also fixes ADR-016's noted gap: ticking
  a step done and re-syncing now actually flips its Notion row to Done,
  instead of the row being stuck at whatever it was on first creation.
- **Why:** "purely tactical, what to do on which day" was the explicit design
  goal — a single container page mixing a full backlog (steps with no date)
  with dated deliverables never served that; you had to open the page and read
  the whole checklist to find what mattered *today*. Per-occurrence rows are
  the entire content of what a calendar-driven glance needs, and nothing more.
- **Rejected:** keeping both the container page and per-step rows side by
  side (the one considered right before this ADR). It would have solved
  visibility but doubled every step's representation in Notion — two places
  that can drift on done-state, for no real benefit once it was clear the
  checklist page itself wasn't being used for anything.
- **Consequence:** steps with no `due:` (most of the backlog — e.g. all A2
  work) never appear in Notion at all now. That's intentional — they don't
  have a real day yet, so a dated dashboard has nothing honest to show for
  them. The vault (`list_tasks`) remains the place to see the full backlog.
- **Trigger:** `/plan-week` step 13 calls `sync_occurrences` once, right after
  writing the week's guideline schedule; no other skill calls it.

## ADR-018 — MCP tool-call playback log (JSONL, no dashboard)
- **Decision:** every `@mcp.tool()` function is wrapped with `@logged`
  (`mcp/logging_utils.py`), appending one JSON line per call to
  `mcp/logs/tool_calls.jsonl` (gitignored): timestamp, tool name, bound args
  (positional and keyword both captured via `inspect.signature(...).bind_partial`),
  ok/error, duration. `mcp/scripts/audit_log.py` (`make audit`) reads it back
  on demand — per-tool call/error counts, repeated-identical-failures (the
  signature of a real bug, not a fluke), slowest calls, and inferred sessions
  (grouped by time-gap, since MCP carries no skill/session id).
- **Why this shape, not Prometheus/Grafana:** that stack was cut from
  EchoVault this same session for being too heavy for a personal-scale
  project (`docker-compose.yml`, ADR/commit history there). This mirrors what
  already exists for EchoVault instead — `backend/logs/requests.jsonl` +
  `evals/build_historical_fixtures.py` — log cheaply, analyze after the fact,
  no running service.
- **Known gap, accepted for now:** no skill/session attribution — the server
  only sees tool calls, not "this call is part of a `/plan-week` run."
  `audit_log.py` infers sessions from time gaps instead, and a `/plan-week`
  run has a distinctive call shape (`list_projects -> read_time_blocks ->
  schedule_task×N -> sync_occurrences`) that's usually recognizable by eye
  even ungrouped. If that proves insufficient, the fallback is skills passing
  an explicit session tag as a parameter — deferred since it touches every
  tool signature.
- **Verified:** `functools.wraps` + `inspect.signature`'s `__wrapped__`
  follow-through means `@logged` under `@mcp.tool()` doesn't break the MCP
  SDK's schema introspection — checked directly (`inspect.signature` on a
  wrapped tool still reports the real typed parameters, not `*args, **kwargs`).

## ADR-019 — Habit completion flows Notion → vault (narrow, per-field exception)
- **Decision:** habits are marked done **in Notion**, not the vault or
  Obsidian — a `kind: habit` step's own checkbox is shared across every
  occurrence scheduled that week (ticking it can't represent "did it Wed but
  not Mon"), so a genuine per-day completion signal has to come from
  somewhere else. Two new pieces:
  - `tasks.log_habit(step_id, date)` appends one dated line to a habit
    container's `## Log` (plain bullets — the step-scanner reads the *whole*
    file for `- [ ]`/`- [x]`, not just under `## Steps`, so a checkbox here
    would get parsed as a real step). Idempotent by exact (date, title) line
    match; `is_habit_logged` is the read-only counterpart so detection logic
    doesn't need to rely on the write being a no-op.
  - `notion.pull_from_notion(week_start)` reads back this week's Notion rows
    and reconciles three cases: a habit row marked Done → `log_habit`; a
    *step* row marked Done and not yet done in the vault → `update_task(...,
    {done: true})` (vault stays authoritative for steps — Notion is the
    exception only for habits); a row matching neither a pushed habit nor
    step occurrence → a genuinely new item typed directly into Notion,
    imported as a step into a new **Inbox** container (`kind: inbox`,
    `notes/planning/tasks/inbox-quick-tasks.md`), with its Notion Title
    renamed to the `"<title> — <weekday date>"` convention so the next
    `sync_occurrences` upserts it instead of duplicating it.
  - `sync_occurrences`'s update path no longer touches a habit row's Status —
    only sets it on create. Before this fix it would have silently reset any
    manual "Done" tick back to "Not started" on the next push, which would
    have made Notion-as-primary-habit-tracking unusable. Found and fixed
    before it shipped, not after.
- **Why this doesn't contradict ADR-017's "one-directional (vault → Notion)"
  framing, despite being a literal write-back:** ADR-011's original argument
  for one-directional sync was avoiding the *two-writers-clobber* problem.
  That risk doesn't apply here because this is a **split-writer model per
  field**, not symmetric bidirectional sync — Notion becomes the sole writer
  for habit Status (the vault push stops touching it), the vault stays sole
  writer for everything else. No field ever has two writers at once. This is
  also not a new idea fighting the architecture: `CLAUDE.md`'s original
  ADR-006 sync model already said "a user edit in Notion flows back into the
  vault" — that bidirectionality was simply never implemented before the
  whole container-page approach got retired; this is a narrower version of
  it (one field, not a whole-file last-writer-wins reconciliation).
- **Only propagates Done, never a reversion** — if a step's Notion row goes
  from Done back to Not started, that's not pulled back into the vault.
  Avoids a stray Notion edit silently erasing real vault-side progress.
- **Trigger:** `/today` calls it for the *current* week (catches fresh
  ticks/new errands as they happen, on whatever cadence you actually open
  `/today`); `/plan-week` calls it for *last* week, before Phase 1 scoring, so
  habit adherence and execution score are computed from final state — and
  adds a step discussing whether to promote each Inbox item into a proper
  container.
- **Known limitation:** a brand-new Notion row with no Date at all is invisible
  to the date-filtered query this reads — same shape as ADR-017's own
  "no due date, no dashboard visibility" limitation, not new here.

## ADR-020 — A Notion push can't lose a Notion tick (enforced in code)

- **Problem:** Notion is where tasks get ticked on the phone, but a push wrote
  every step's Status from the vault. Pushing before pulling reset a fresh tick
  to "Not started". "Always pull first" was only a convention, and the pull
  wasn't safe to run often: it imported Removed and rescheduled rows into the
  Inbox as new items.
- **Decision:** enforce it inside `notion.sync_occurrences`, the one function the
  stdio server, HTTP server and CLI all push through:
  1. A live push runs `pull_from_notion` for the same week first. If that raises,
     nothing is pushed.
  2. A push never replaces Done / In progress with "Not started". This holds even
     if a tick lands between the pull and the push.
- **Pull fixes that make this safe:** Removed rows are ignored; rows carrying the
  planner's date suffix are never imported as new; a tick on a row whose step has
  moved to another day still completes that step; anything unmatched is reported.
- **Consequence:** to un-complete a step, untick it in **both** Notion and the
  vault. Unticking only the vault is undone by the next pull.
- **Not covered:** edits made straight through the Notion connector bypass this
  module, so they are still governed by the skills' instructions.
- **Considered and deferred:** a server over the vault as the single read/write
  point. There are too few writers today to justify it.
