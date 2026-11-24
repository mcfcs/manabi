"""Canvas calendar events and Scheduler sign-ups in Manabi (read-only).

The task sync reads assignments only, so nothing on Canvas's calendar reached
Manabi — not even the Research Seminar slot Group Set 3 booked through the
Canvas Scheduler (CSCI 161.03, Nov 2026). A group booking is an event on the
GROUP's calendar, so the sync reads the linked courses', the student's own and
their groups' calendars. The events are cached in canvas_calendar_events and
served beside the Google events (calendar "Canvas"), so every calendar view,
the Today panel and Steven's letter show them.

A Scheduler sheet still waiting for this student's (or group's) booking gets a
"Sign up for a slot" task, closed once a slot is booked. Canvas keeps flagging
a second sheet with the same title after the group booked on the first, so a
booking under one title satisfies all its sheets.

Pure helpers + one async entry point (sync_canvas_calendar)."""

import logging
from datetime import UTC, date, datetime, timedelta

from manabi_server.timeutil import MANILA, minute_of

log = logging.getLogger("manabi.canvas_calendar")

PAST_DAYS = 14  # recent events stay visible in the calendar
AHEAD_DAYS = 120  # the rest of the semester
_CONTEXTS_PER_REQUEST = 10  # Canvas caps context_codes[] per calendar_events call


def _ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def event_rows(events: list, course_by_ctx: dict[str, int]) -> list[dict]:
    """Canvas calendar events → canvas_calendar_events rows (Manila dates and
    minutes; an all-day event keeps its own date; deleted ones are skipped)."""
    rows: list[dict] = []
    seen: set[int] = set()
    for e in events:
        if not isinstance(e, dict) or not e.get("id") or e.get("workflow_state") == "deleted":
            continue
        if e["id"] in seen:
            continue
        if e.get("all_day") and e.get("all_day_date"):
            try:
                day = date.fromisoformat(e["all_day_date"])
            except ValueError:
                continue
            start_minute = end_minute = None
        else:
            start = _ts(e.get("start_at"))
            if start is None:
                continue
            start = start.astimezone(MANILA)
            end = (_ts(e.get("end_at")) or start).astimezone(MANILA)
            day = start.date()
            start_minute = minute_of(start)
            end_minute = minute_of(end) if end.date() == day else 24 * 60 - 1
        ctx = e.get("context_code") or ""
        seen.add(e["id"])
        rows.append(
            {
                "canvas_event_id": int(e["id"]),
                "title": (e.get("title") or "Canvas event").strip()[:512],
                "course_id": course_by_ctx.get(ctx),
                "context_code": ctx[:64],
                "appointment_group_id": e.get("appointment_group_id"),
                "date": day,
                "start_minute": start_minute,
                "end_minute": end_minute,
                "location": (e.get("location_name") or None) and e["location_name"][:255],
                "html_url": e.get("html_url"),
            }
        )
    return rows


def signups_needed(sheets: list, booked: set[int], now: datetime) -> list[dict]:
    """Scheduler sheets still waiting for a booking, one per title (the lowest
    sheet id stands for the title), due on the first slot still ahead. A sheet
    whose slots are all past is no longer a task."""
    sheets = [s for s in sheets if isinstance(s, dict)]
    booked_titles = {s.get("title") for s in sheets if s.get("id") in booked}
    out: list[dict] = []
    seen: set[str] = set()
    for s in sorted(sheets, key=lambda s: s.get("id") or 0):
        title = s.get("title") or "Canvas sign-up"
        if not s.get("requiring_action") or title in booked_titles or title in seen:
            continue
        ahead = sorted(
            t
            for a in s.get("appointments") or []
            if (t := _ts(a.get("start_at"))) is not None and t >= now
        )
        if not ahead:
            continue
        seen.add(title)
        course = next(
            (c for c in s.get("context_codes") or [] if str(c).startswith("course_")), None
        )
        out.append(
            {
                "appointment_group_id": int(s["id"]),
                "title": f"Sign up for a slot: {title}"[:512],
                "due_date": ahead[0].astimezone(MANILA).date(),
                "course_canvas_id": int(course.split("_", 1)[1]) if course else None,
            }
        )
    return out


def plan_signup_tasks(tasks_by_ag: dict, needed: list[dict], now: datetime) -> dict:
    """Bring the sign-up tasks in line with what Canvas wants: open a task per
    new need, close one Canvas no longer asks for, reopen one Canvas closed if
    the booking was cancelled. A task the student ticked off stays done."""
    needed_by_ag = {n["appointment_group_id"]: n for n in needed}
    for ag, task in tasks_by_ag.items():
        need = needed_by_ag.get(ag)
        if need is None:
            if task.done_at is None:
                task.done_at = now
                task.done_source = "canvas"
            continue
        if task.done_at is not None and task.done_source == "canvas":
            task.done_at = None
            task.done_source = None
        if task.done_at is None:
            task.title = need["title"]
            task.due_date = need["due_date"]
    create = [
        {
            "canvas_appointment_group_id": ag,
            "title": n["title"],
            "due_date": n["due_date"],
            "course_canvas_id": n["course_canvas_id"],
        }
        for ag, n in needed_by_ag.items()
        if ag not in tasks_by_ag
    ]
    return {"create": create}


async def sync_canvas_calendar(db, user) -> dict:
    """Read the student's Canvas calendar and Scheduler sheets; rewrite the
    event cache and the sign-up tasks. Raises on a Canvas error (the caller
    logs it); nothing is written to Canvas."""
    from manabi_core.models import CanvasCalendarEvent, Course, StudyTask
    from sqlalchemy import delete, select

    from manabi_server.api.canvas import _canvas_get, _canvas_get_all

    courses = (
        await db.execute(
            select(Course).where(
                Course.user_id == user.id,
                Course.archived_at.is_(None),
                Course.canvas_course_id.is_not(None),
            )
        )
    ).scalars().all()
    by_canvas = {c.canvas_course_id: c.id for c in courses}
    if not by_canvas:
        return {"events": 0, "signups": 0}

    me = await _canvas_get("/users/self")
    course_by_ctx = {f"course_{cid}": mid for cid, mid in by_canvas.items()}
    contexts = list(course_by_ctx) + [f"user_{me['id']}"]
    for g in await _canvas_get_all("/users/self/groups"):
        if isinstance(g, dict) and g.get("course_id") in by_canvas:
            ctx = f"group_{g['id']}"
            contexts.append(ctx)
            course_by_ctx[ctx] = by_canvas[g["course_id"]]

    today = datetime.now(MANILA).date()
    events: list = []
    for i in range(0, len(contexts), _CONTEXTS_PER_REQUEST):
        events += await _canvas_get_all(
            "/calendar_events",
            {
                "type": "event",
                "context_codes[]": contexts[i : i + _CONTEXTS_PER_REQUEST],
                "start_date": (today - timedelta(days=PAST_DAYS)).isoformat(),
                "end_date": (today + timedelta(days=AHEAD_DAYS)).isoformat(),
            },
        )
    rows = event_rows(events, course_by_ctx)

    sheets = [
        s
        for s in await _canvas_get_all(
            "/appointment_groups", {"scope": "reservable", "include[]": "appointments"}
        )
        if isinstance(s, dict)
        and any(c in course_by_ctx for c in s.get("context_codes") or [])
    ]
    booked = {r["appointment_group_id"] for r in rows if r["appointment_group_id"]}
    needed = signups_needed(sheets, booked, datetime.now(UTC))

    await db.execute(delete(CanvasCalendarEvent))
    for r in rows:
        db.add(CanvasCalendarEvent(**r))

    tasks = (
        await db.execute(
            select(StudyTask).where(
                StudyTask.user_id == user.id,
                StudyTask.canvas_appointment_group_id.is_not(None),
            )
        )
    ).scalars().all()
    plan = plan_signup_tasks(
        {t.canvas_appointment_group_id: t for t in tasks}, needed, datetime.now(UTC)
    )
    for c in plan["create"]:
        db.add(
            StudyTask(
                user_id=user.id,
                title=c["title"],
                course_id=by_canvas.get(c["course_canvas_id"]),
                due_date=c["due_date"],
                source="canvas",
                canvas_appointment_group_id=c["canvas_appointment_group_id"],
                canvas_done_seen=False,
            )
        )
    await db.commit()
    return {"events": len(rows), "signups": len(needed)}
