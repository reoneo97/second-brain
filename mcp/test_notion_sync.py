"""Self-contained regression test for the Notion push/pull (ADR-020).

Run: `./.venv/bin/python test_notion_sync.py`. Uses a temp vault and an
in-memory Notion, never the real ones."""
import json
import pathlib
import tempfile

import config
import notion

WEEK = "2026-12-21"
A5, RUN = "planning/tasks/a5.md", "planning/tasks/fit.md"


class FakeNotion:
    """The few client calls notion.py makes, over a list of rows."""
    def __init__(self, rows=()):
        self.rows, self.fail_query, self.before_update = [], False, None
        self.data_sources = self.pages = self
        for title, date, status in rows:
            self.create(None, notion._occurrence_properties({}, title, date, status))

    def retrieve(self, _id):
        opts = lambda names: {"options": [{"name": n} for n in names]}
        return {"properties": {
            "Priority": {"select": opts(config.NOTION_PRIORITY_MAP.values())},
            "Category": {"multi_select": opts(config.NOTION_CATEGORY_MAP.values())},
            "Status": {"status": opts(config.NOTION_STATUS_SET)}}}

    def query(self, data_source_id, filter, start_cursor=None):
        if self.fail_query:
            raise ConnectionError("Notion is down")
        def ok(row):
            title, date, _ = self.view(row)
            for f in filter["and"]:
                (op, want), = (f.get("title") or f["date"]).items()
                have = title if "title" in f else date
                if not {"equals": have == want, "on_or_after": have >= want,
                        "on_or_before": have <= want}[op]:
                    return False
            return True
        hits = [json.loads(json.dumps(r)) for r in self.rows if ok(r)]
        at = int(start_cursor or 0)   # two per page, to exercise pagination
        return {"results": hits[at:at + 2], "has_more": at + 2 < len(hits),
                "next_cursor": str(at + 2)}

    def create(self, parent, properties):
        for t in properties["Title"]["title"]:
            t["plain_text"] = t["text"]["content"]
        self.rows.append({"id": str(len(self.rows)), "properties": properties})
        return self.rows[-1]

    def update(self, page_id, properties):
        for t in properties.get("Title", {}).get("title", []):
            t["plain_text"] = t["text"]["content"]
        self.rows[int(page_id)]["properties"].update(properties)

    def view(self, row):
        return notion._row_title(row), row["properties"]["Date"]["date"]["start"], notion._status(row)

    def status(self, title):
        return [self.view(r)[2] for r in self.rows if self.view(r)[0] == title]


def setup(rows=(), a5="- [ ] Write loop [size:: L] 📅 2026-12-24"):
    vault = pathlib.Path(tempfile.mkdtemp())
    config.VAULT, config.TASKS_DIR = vault, vault / "planning" / "tasks"
    config.TIMEBLOCKS_JSON = vault / "data.json"
    config.TASKS_DIR.mkdir(parents=True)
    fm = "---\ntype: task\nid: {0}\ntitle: {0}\nkind: {1}\ntimestamp: 2026-12-01\n---\n\n## Steps\n"
    (vault / A5).write_text(fm.format("a5", "") + a5 + "\n")
    (vault / RUN).write_text(fm.format("fit", "habit") + "- [ ] Run [freq:: weekly]\n")
    (config.TASKS_DIR / "inbox.md").write_text(fm.format("inbox", "inbox"))
    config.TIMEBLOCKS_JSON.write_text(json.dumps({"blocks": [
        {"id": "b", "taskId": f"{RUN}:9", "title": "Run", "weekStart": WEEK, "dayIndex": 6,
         "startHour": 15, "startMinute": 0, "duration": 45, "source": "task"}]}))
    fake = FakeNotion(rows)
    notion._client = lambda: fake
    return vault, fake


def main() -> None:
    config.NOTION_DATA_SOURCE_ID = "test"
    row = "Write loop — Thu 12/24"
    read = lambda v, p: (v / p).read_text()
    inbox = "planning/tasks/inbox.md"

    # the original bug: tick in Notion, then push
    v, n = setup([(row, "2026-12-24", "Done")])
    out = notion.sync_occurrences(WEEK, dry_run=False)
    assert n.status(row) == ["Done"] and "- [x] Write loop" in read(v, A5)
    assert out["pulled"]["count"] == 1

    # a failing pull blocks the push
    v, n = setup()
    n.fail_query = True
    try:
        notion.sync_occurrences(WEEK, dry_run=False)
        raise AssertionError("push should not survive a failed pull")
    except ConnectionError:
        assert n.rows == []

    # a tick landing after the pull still survives the push
    v, n = setup([(row, "2026-12-24", "Not started")])
    real_pull = notion.pull_from_notion
    def pull_then_tick(*a, **k):
        r = real_pull(*a, **k)
        n.update("0", {"Status": {"status": {"name": "Done"}}})
        return r
    notion.pull_from_notion = pull_then_tick
    notion.sync_occurrences(WEEK, dry_run=False)
    notion.pull_from_notion = real_pull
    assert n.status(row) == ["Done"]

    # In progress is kept; a vault tick reaches Notion; a re-planned Removed row reopens
    for before, box, after in [("In progress", " ", "In progress"), ("Not started", "x", "Done"),
                               ("Removed", " ", "Not started")]:
        v, n = setup([(row, "2026-12-24", before)], f"- [{box}] Write loop 📅 2026-12-24")
        notion.sync_occurrences(WEEK, dry_run=False)
        assert n.status(row) == [after], (before, n.status(row))

    # Removed and leftover planner rows are not imported; leftovers are reported
    v, n = setup([("Old — Mon 12/21", "2026-12-21", "Removed"),
                  ("Typed then dropped", "2026-12-21", "Removed"),
                  ("Gone — Tue 12/22", "2026-12-22", "Done"),
                  ("Write loop — Tue 12/22", "2026-12-22", "Not started")])
    out = notion.pull_from_notion(WEEK, dry_run=False)
    assert out["count"] == 0 and "- [" not in read(v, inbox)
    assert [u["title"] for u in out["unmatched"]] == ["Gone — Tue 12/22", "Write loop — Tue 12/22"]

    # ticking the old row of a step that moved to another day still completes it
    v, n = setup([("Write loop — Tue 12/22", "2026-12-22", "Done")])
    notion.pull_from_notion(WEEK, dry_run=False)
    assert "- [x] Write loop" in read(v, A5)

    # a row typed into Notion is imported once, and pushing doesn't duplicate it
    v, n = setup([("Buy adapter", "2026-12-23", "Not started")])
    notion.sync_occurrences(WEEK, dry_run=False)
    notion.sync_occurrences(WEEK, dry_run=False)
    assert read(v, inbox).count("Buy adapter") == 1
    assert n.status("Buy adapter — Wed 12/23") == ["Not started"] and n.status("Buy adapter") == []

    # a habit tick is logged once and kept
    v, n = setup([("Run — Sun 12/27", "2026-12-27", "Done")])
    notion.sync_occurrences(WEEK, dry_run=False)
    notion.sync_occurrences(WEEK, dry_run=False)
    assert read(v, RUN).count("- 2026-12-27 — Run") == 1 and n.status("Run — Sun 12/27") == ["Done"]

    # dry runs write nothing
    v, n = setup([(row, "2026-12-24", "Done")])
    notion.pull_from_notion(WEEK); notion.sync_occurrences(WEEK)
    assert "- [ ] Write loop" in read(v, A5) and len(n.rows) == 1

    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
