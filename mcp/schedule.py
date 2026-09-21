"""Time Blocks plugin bridge — read/write .obsidian/plugins/time-blocks/data.json.

Schema (from the plugin's AGENTS.md):
  data.json = {version, settings, blocks:[ScheduledBlock], eventMappings:[]}
  ScheduledBlock = {id, taskId?, gcalEventId?, title, weekStart, dayIndex,
                    startHour, startMinute, duration, color, source}
  taskId = "<relative/path.md>:<1-based line>"; source in {task, gcal, manual}

Mechanical only: builds/reads blocks. Deciding WHICH slot a task goes in is the
plan-day skill's job — this just writes where told. gcal blocks (source='gcal')
are calendar busy-times, so read_time_blocks doubles as "show me busy slots".
"""
import datetime
import json
import time
from pathlib import Path

import config
from tasks import get_task


def _load() -> dict:
    if not config.TIMEBLOCKS_JSON.exists():
        return {"version": 1, "settings": {}, "blocks": [], "eventMappings": []}
    return json.loads(config.TIMEBLOCKS_JSON.read_text(encoding="utf-8"))


def _atomic_write(data: dict) -> None:
    p = config.TIMEBLOCKS_JSON
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _week_start(d: datetime.date) -> str:
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def read_time_blocks(week_start: str | None = None, date: str | None = None) -> list[dict]:
    """All scheduled blocks (task + gcal + manual). Filter by weekStart or a
    specific date. gcal blocks are your calendar busy-times."""
    blocks = _load().get("blocks", [])
    if date:
        d = datetime.date.fromisoformat(date)
        ws, di = _week_start(d), d.weekday()
        blocks = [b for b in blocks if b.get("weekStart") == ws and b.get("dayIndex") == di]
    elif week_start:
        blocks = [b for b in blocks if b.get("weekStart") == week_start]
    return blocks


def schedule_task(task_id: str, date: str, start_hour: int, start_minute: int,
                  duration_minutes: int | None = None, replace: bool = False) -> dict:
    """Write a ScheduledBlock for a task into data.json. The plan-day skill
    decides date/time; this validates + persists. Duration defaults from the
    task's size. Returns the created block.

    `replace=True` moves an already-scheduled task: if a conflicting block for
    this task exists that week (same day, for a habit), it's removed before the
    new slot is written -- so rescheduling within a week is one call instead of
    hitting the one-block-per-task guard.

    NOTE: after writing, the user runs the `time-blocks:refresh` command in
    Obsidian to re-render (the plugin can't be triggered from outside)."""
    task = get_task(task_id)
    if not task:
        raise ValueError(f"no task with id {task_id}")

    if start_minute not in (0, 15, 30, 45):
        raise ValueError("startMinute must be 0/15/30/45 (15-min snap grid)")
    duration = duration_minutes or config.SIZE_MINUTES.get(task.get("size", "M"), 60)
    if duration < 15:
        raise ValueError("duration must be >= 15 minutes")

    d = datetime.date.fromisoformat(date)
    day_index = d.weekday()  # 0=Mon..6=Sun, matches the plugin
    block = {
        "id": f"block-{day_index}-{int(time.time() * 1000)}",
        "taskId": f"{task['path']}:{task['line']}",
        "title": task.get("title", ""),
        "weekStart": _week_start(d),
        "dayIndex": day_index,
        "startHour": start_hour,
        "startMinute": start_minute,
        "duration": duration,
        "color": config.TASK_BLOCK_COLOR,
        "source": "task",
    }
    data = _load()
    existing = data.setdefault("blocks", [])
    # Habits recur -- a 3x/week or daily habit needs multiple blocks for the
    # SAME step in one week, so a habit only conflicts on the same DAY; a
    # regular (non-habit) step is one-off and conflicts anywhere that week.
    if task.get("kind") == "habit":
        conflicts = [b for b in existing
                     if b.get("taskId") == block["taskId"]
                     and b.get("dayIndex") == day_index
                     and b.get("weekStart") == block["weekStart"]]
        dup_msg = "that habit is already scheduled that day"
    else:
        conflicts = [b for b in existing
                     if b.get("taskId") == block["taskId"]
                     and b.get("weekStart") == block["weekStart"]]
        dup_msg = "that task is already scheduled this week"
    if conflicts and not replace:
        raise ValueError(dup_msg + " -- pass replace=True to move it")
    if conflicts:                            # replace: drop old block(s), write the new slot
        ids = {b["id"] for b in conflicts}
        existing[:] = [b for b in existing if b.get("id") not in ids]
    existing.append(block)
    _atomic_write(data)                     # never touches settings / eventMappings
    return block


def _block_matches(b: dict, block_id: str | None = None,
                   task_id: str | None = None, date: str | None = None) -> bool:
    if block_id is not None and b.get("id") != block_id:
        return False
    if task_id is not None and b.get("taskId") != task_id:
        return False
    if date is not None:
        d = datetime.date.fromisoformat(date)
        if b.get("weekStart") != _week_start(d) or b.get("dayIndex") != d.weekday():
            return False
    return True


def move_time_block(block_id: str, date: str | None = None,
                    start_hour: int | None = None, start_minute: int | None = None,
                    duration_minutes: int | None = None) -> dict:
    """Move/resize an existing block **in place, keeping its id**. Only the
    fields you pass change (`date`, `start_hour`, `start_minute`,
    `duration_minutes`); the rest stay. Use this to reschedule a task within the
    week without tripping schedule_task's one-block-per-task-per-week guard.
    Never moves a `source='gcal'` busy-time. Run `time-blocks:refresh` after."""
    if start_minute is not None and start_minute not in (0, 15, 30, 45):
        raise ValueError("startMinute must be 0/15/30/45 (15-min snap grid)")
    if duration_minutes is not None and duration_minutes < 15:
        raise ValueError("duration must be >= 15 minutes")
    data = _load()
    b = next((x for x in data.get("blocks", []) if x.get("id") == block_id), None)
    if not b:
        raise ValueError(f"no block with id {block_id}")
    if b.get("source") == "gcal":
        raise ValueError("can't move a gcal busy-time block")
    if date is not None:
        d = datetime.date.fromisoformat(date)
        b["weekStart"], b["dayIndex"] = _week_start(d), d.weekday()
    if start_hour is not None:
        b["startHour"] = start_hour
    if start_minute is not None:
        b["startMinute"] = start_minute
    if duration_minutes is not None:
        b["duration"] = duration_minutes
    _atomic_write(data)
    return b


def delete_time_block(block_id: str | None = None, task_id: str | None = None,
                      date: str | None = None) -> dict:
    """Delete scheduled task block(s) from data.json. Identify by exact
    `block_id`, or by `task_id` (optionally narrowed to a `date`, 'YYYY-MM-DD').
    Deletes every match -- so `task_id` alone removes all of that step's blocks
    that week (e.g. every occurrence of a habit). Never deletes a `source='gcal'`
    busy-time. Returns the deleted blocks. Run `time-blocks:refresh` after."""
    if not block_id and not task_id:
        raise ValueError("pass block_id, or task_id (optionally with date)")
    data = _load()
    matches = [b for b in data.get("blocks", [])
               if b.get("source") != "gcal"
               and _block_matches(b, block_id=block_id, task_id=task_id, date=date)]
    if not matches:
        raise ValueError("no matching task block found")
    ids = {b["id"] for b in matches}
    data["blocks"] = [b for b in data.get("blocks", []) if b.get("id") not in ids]
    _atomic_write(data)
    return {"deleted": matches, "count": len(matches)}
