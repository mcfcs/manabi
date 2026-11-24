"""Canvas calendar events and Scheduler sign-ups in Manabi. Built from the real
CSCI 161.03 case (Nov 2026): Group Set 3's Research Seminar slot was booked
through the Canvas Scheduler as a GROUP reservation — an event on the group's
calendar — and never reached the Manabi calendar. Two sign-up sheets with the
same title; after the group booked Wed 16:40 on one, Canvas still flagged the
other as needing action."""

from datetime import UTC, date, datetime
from types import SimpleNamespace as NS

from manabi_server.services import canvas_calendar as cc

NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # Tue Nov 24, 18:00 Manila
COURSE_BY_CTX = {"course_67306": 7, "group_214644": 7}


def _sheet(ag_id, requiring, slots, title="[CSCI 161.03] Research Seminar Presentation"):
    return {
        "id": ag_id,
        "title": title,
        "context_codes": ["course_67306"],
        "requiring_action": requiring,
        "end_at": slots[-1][1],
        "appointments": [
            {"start_at": s, "end_at": e, "available_slots": left} for s, e, left in slots
        ],
    }


MON = [("2026-11-23T06:00:00Z", "2026-11-23T06:20:00Z", 0),
       ("2026-11-26T07:00:00Z", "2026-11-26T07:20:00Z", 0)]
WED = [("2026-11-25T07:00:00Z", "2026-11-25T07:20:00Z", 0),
       ("2026-11-25T07:20:00Z", "2026-11-25T07:40:00Z", 1),
       ("2026-11-25T08:40:00Z", "2026-11-25T09:00:00Z", 0)]

BOOKED = {
    "id": 555001,
    "title": "[CSCI 161.03] Research Seminar Presentation",
    "context_code": "group_214644",
    "appointment_group_id": 1610,
    "start_at": "2026-11-25T08:40:00Z",
    "end_at": "2026-11-25T09:00:00Z",
    "location_name": "F 204",
    "html_url": "https://canvas.example/calendar?event_id=555001",
    "workflow_state": "active",
}


# ── events → calendar rows ────────────────────────────────────────────────


def test_a_group_booking_becomes_a_manila_calendar_row_of_its_course():
    (row,) = cc.event_rows([BOOKED], COURSE_BY_CTX)
    assert row == {
        "canvas_event_id": 555001,
        "title": "[CSCI 161.03] Research Seminar Presentation",
        "course_id": 7,
        "context_code": "group_214644",
        "appointment_group_id": 1610,
        "date": date(2026, 11, 25),
        "start_minute": 16 * 60 + 40,
        "end_minute": 17 * 60,
        "location": "F 204",
        "html_url": "https://canvas.example/calendar?event_id=555001",
    }


def test_all_day_and_deleted_events():
    all_day = {**BOOKED, "id": 2, "all_day": True, "all_day_date": "2026-11-30",
               "start_at": "2026-11-29T16:00:00Z", "end_at": "2026-11-29T16:00:00Z"}
    gone = {**BOOKED, "id": 3, "workflow_state": "deleted"}
    rows = cc.event_rows([all_day, gone], COURSE_BY_CTX)
    assert [(r["canvas_event_id"], r["date"], r["start_minute"]) for r in rows] == [
        (2, date(2026, 11, 30), None)
    ]


def test_an_event_crossing_midnight_ends_on_its_own_day():
    late = {**BOOKED, "id": 4, "start_at": "2026-11-25T14:00:00Z",  # 22:00 Manila
            "end_at": "2026-11-25T17:00:00Z"}  # 01:00 next day
    (row,) = cc.event_rows([late], COURSE_BY_CTX)
    assert (row["start_minute"], row["end_minute"]) == (22 * 60, 24 * 60 - 1)


# ── sign-up sheets → "Sign up for a slot" ─────────────────────────────────


def test_an_unbooked_sheet_asks_for_one_sign_up_per_title():
    # Nov 22: both sheets open, nothing booked → one task, not two
    sheets = [_sheet(1609, True, MON), _sheet(1610, True, WED)]
    (need,) = cc.signups_needed(sheets, booked=set(), now=datetime(2026, 11, 22, 10, tzinfo=UTC))
    assert need["appointment_group_id"] == 1609
    assert need["title"] == "Sign up for a slot: [CSCI 161.03] Research Seminar Presentation"
    assert need["due_date"] == date(2026, 11, 23)  # the first slot still ahead


def test_a_booking_on_a_sibling_sheet_with_the_same_title_counts():
    # Nov 24: booked Wed 16:40 on 1610; Canvas still flags 1609 as needing action
    sheets = [_sheet(1609, True, MON), _sheet(1610, False, WED)]
    assert cc.signups_needed(sheets, booked={1610}, now=NOW) == []


def test_a_sheet_whose_slots_are_all_past_is_not_a_task():
    sheets = [_sheet(1609, True, MON[:1])]  # Mon Nov 23 only
    assert cc.signups_needed(sheets, booked=set(), now=NOW) == []


def test_sign_up_tasks_open_close_and_reopen():
    need = {"appointment_group_id": 1609, "title": "Sign up for a slot: X",
            "due_date": date(2026, 11, 26), "course_canvas_id": 67306}
    created = cc.plan_signup_tasks({}, [need], NOW)["create"]
    assert [c["canvas_appointment_group_id"] for c in created] == [1609]

    task = NS(canvas_appointment_group_id=1609, done_at=None, done_source=None,
              title="Sign up for a slot: X", due_date=date(2026, 11, 26))
    plan = cc.plan_signup_tasks({1609: task}, [], NOW)  # booked → closed by Canvas
    assert plan["create"] == [] and task.done_at == NOW and task.done_source == "canvas"

    cc.plan_signup_tasks({1609: task}, [need], NOW)  # booking cancelled → open again
    assert task.done_at is None and task.done_source is None

    task.done_at, task.done_source = NOW, "manual"  # ticked off by hand: stays done
    cc.plan_signup_tasks({1609: task}, [need], NOW)
    assert task.done_at == NOW


def test_canvas_events_are_served_with_the_google_ones_as_calendar_canvas():
    from manabi_server.api.calendar import canvas_as_gcal

    row = NS(**cc.event_rows([BOOKED], COURSE_BY_CTX)[0])
    (out,) = canvas_as_gcal([row])
    assert out.calendar == "Canvas" and out.location == "F 204"
    assert (out.date, out.start_minute, out.end_minute) == (date(2026, 11, 25), 1000, 1020)
    assert out.title == "[CSCI 161.03] Research Seminar Presentation"
