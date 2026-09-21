"""Self-contained regression test for time-block move/delete/replace.

Run: `./.venv/bin/python test_schedule_ops.py` (needs SECOND_BRAIN_VAULT set so
config imports; writes only to a temp data.json, never the real vault)."""
import json
import pathlib
import tempfile

import config
import schedule


def main() -> None:
    tf = pathlib.Path(tempfile.mkdtemp()) / "data.json"
    config.TIMEBLOCKS_JSON = tf  # redirect all writes to a temp file

    seed = {"version": 1, "settings": {}, "blocks": [
        {"id": "block-2-111", "taskId": "planning/tasks/x.md:51", "title": "Hermes",
         "weekStart": "2026-09-14", "dayIndex": 2, "startHour": 20, "startMinute": 30,
         "duration": 60, "color": "#7B61FF", "source": "task"},
        {"id": "gcal-1", "taskId": None, "title": "busy", "weekStart": "2026-09-14",
         "dayIndex": 2, "startHour": 9, "startMinute": 0, "duration": 60,
         "color": "#000", "source": "gcal"},
    ], "eventMappings": []}
    tf.write_text(json.dumps(seed))

    # move in place, id preserved
    moved = schedule.move_time_block("block-2-111", date="2026-09-19", start_hour=16, start_minute=15)
    assert moved["dayIndex"] == 5 and moved["startHour"] == 16 and moved["startMinute"] == 15
    assert moved["id"] == "block-2-111"

    # gcal busy-times are protected
    try:
        schedule.move_time_block("gcal-1", start_hour=10)
        raise AssertionError("gcal move should have been blocked")
    except ValueError:
        pass

    # schedule_task(replace=True) moves an existing block (stub get_task)
    schedule.get_task = lambda tid: {"path": "planning/tasks/x.md", "line": 51,
                                     "title": "Hermes", "size": "M", "kind": None}
    schedule.schedule_task("planning/tasks/x.md:51", "2026-09-20", 19, 0, replace=True)
    herm = [b for b in json.loads(tf.read_text())["blocks"] if b["taskId"] == "planning/tasks/x.md:51"]
    assert len(herm) == 1 and herm[0]["dayIndex"] == 6 and herm[0]["startHour"] == 19

    # without replace, the dedup guard still holds
    try:
        schedule.schedule_task("planning/tasks/x.md:51", "2026-09-18", 19, 30)
        raise AssertionError("dedup guard should have rejected")
    except ValueError:
        pass

    # delete by task_id; gcal survives
    res = schedule.delete_time_block(task_id="planning/tasks/x.md:51")
    data = json.loads(tf.read_text())
    assert res["count"] == 1
    assert not any(b["taskId"] == "planning/tasks/x.md:51" for b in data["blocks"])
    assert any(b["source"] == "gcal" for b in data["blocks"])

    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
