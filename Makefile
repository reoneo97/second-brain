# second-brain — umbrella bootstrap
# `make setup` gets a freshly-cloned repo runnable: MCP venv + deps + registration.
# All paths derive from the clone location ($(ROOT)), so it works on any machine.
# Manual, per-machine steps that git can't carry (Obsidian, memory) live in
# docs/SETUP.md — `make setup` prints the reminder at the end.

ROOT  := $(CURDIR)
VAULT := $(ROOT)/notes
VENV  := $(ROOT)/mcp/.venv
PY    := $(VENV)/bin/python
PIP   := $(VENV)/bin/pip
SERVER:= $(ROOT)/mcp/server.py

.PHONY: setup venv register check audit clean help ink-setup ink-test ink-dry ink index index-dry

help:
	@echo "make setup     — venv + deps + register the MCP (run once per machine)"
	@echo "make venv      — (re)create mcp/.venv and install requirements"
	@echo "make register  — (re)register the second-brain MCP with Claude Code"
	@echo "make check     — smoke test: tools register + tasks parse"
	@echo "make audit     — summarize mcp/logs/tool_calls.jsonl (calls, errors, sessions)"
	@echo "make clean     — remove the venv"
	@echo "make ink-setup — paper_ink venv + deps + starter config (ingest/, see docs/ipad-day1.md)"
	@echo "make ink-dry   — paper_ink ingest --dry-run (what would be transcribed, where)"
	@echo "make ink       — paper_ink ingest (transcribe + write notes)"
	@echo "make ink-test  — paper_ink + image_index tests (no network, no Claude calls)"
	@echo "make index-dry — image_index: how many note images still need describing"
	@echo "make index     — image_index: describe new images with Claude + rebuild the local search index"

setup: venv register
	@echo ""
	@echo "✅ MCP venv + registration done."
	@echo "⚠️  Per-machine steps git can't carry — see docs/SETUP.md:"
	@echo "    • Obsidian: install/enable the Time Blocks plugin, open the vault"
	@echo "    • Claude memory (~/.claude) is machine-local — accept fresh, or copy"
	@echo "    • Restart Claude Code so the MCP tools load"

# --- MCP venv + deps ---------------------------------------------------------
venv:
	@test -d "$(VAULT)" || { echo "✗ $(VAULT) missing — clone the notes repo into ./notes first"; exit 1; }
	python3 -m venv "$(VENV)"
	"$(PIP)" install -q --upgrade pip
	"$(PIP)" install -q -r "$(ROOT)/mcp/requirements.txt"
	@echo "✓ venv ready: $(PY)"

# --- register with Claude Code (idempotent: remove then add) -----------------
register:
	@command -v claude >/dev/null || { echo "✗ 'claude' CLI not found on PATH"; exit 1; }
	-claude mcp remove second-brain 2>/dev/null
	claude mcp add second-brain \
		--env SECOND_BRAIN_VAULT="$(VAULT)" \
		-- "$(PY)" "$(SERVER)"
	@echo "✓ registered — verify with: claude mcp list"

# --- smoke test --------------------------------------------------------------
check:
	@SECOND_BRAIN_VAULT="$(VAULT)" "$(PY)" -c "import asyncio, sys; sys.path.insert(0, '$(ROOT)/mcp'); import server; \
tools=asyncio.run(server.mcp.list_tools()); import tasks; \
print('tools:', len(tools)); print('open steps:', len(tasks.list_tasks(done=False))); \
print('containers:', len(tasks.list_projects()))"

audit:
	@"$(PY)" "$(ROOT)/mcp/scripts/audit_log.py"

clean:
	rm -rf "$(VENV)"

# --- paper_ink: iPad handwriting + highlights → vault (ingest/) ---------------
INK_VENV := $(ROOT)/ingest/.venv
INK_PY   := $(INK_VENV)/bin/python

ink-setup:
	python3 -m venv "$(INK_VENV)"
	"$(INK_VENV)/bin/pip" install -q --upgrade pip
	"$(INK_VENV)/bin/pip" install -q -r "$(ROOT)/ingest/requirements.txt"
	SECOND_BRAIN_VAULT="$(VAULT)" "$(INK_PY)" "$(ROOT)/ingest/paper_ink.py" init

ink-test:
	cd "$(ROOT)/ingest" && "$(INK_PY)" -m pytest -q -p no:warnings test_paper_ink.py test_image_index.py

ink-dry:
	"$(INK_PY)" "$(ROOT)/ingest/paper_ink.py" ingest --dry-run

ink:
	"$(INK_PY)" "$(ROOT)/ingest/paper_ink.py" ingest

index-dry:
	cd "$(ROOT)/ingest" && "$(INK_PY)" image_index.py update --dry-run

index:
	cd "$(ROOT)/ingest" && "$(INK_PY)" image_index.py update
