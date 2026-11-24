"""Canvas calendar events in the Manabi calendar, and sign-up reminders

canvas_calendar_events: read-only cache of the student's Canvas calendar events
(linked courses, their own calendar, their groups'), rewritten on every sync —
the Research Seminar slot Group Set 3 booked through the Canvas Scheduler (Nov
2026) never reached Manabi. study_tasks.canvas_appointment_group_id keys the
"sign up for a slot" task for a Scheduler sheet still waiting for a booking.

Revision ID: 0051
Revises: 0050
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "canvas_calendar_events",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("canvas_event_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column(
            "course_id",
            sa.BigInteger(),
            sa.ForeignKey("courses.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("context_code", sa.String(64), nullable=False),
        sa.Column("appointment_group_id", sa.BigInteger(), nullable=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("start_minute", sa.Integer(), nullable=True),
        sa.Column("end_minute", sa.Integer(), nullable=True),
        sa.Column("location", sa.String(255), nullable=True),
        sa.Column("html_url", sa.Text(), nullable=True),
    )
    # the calendar reads by date range; the FK is indexed for course deletes
    op.create_index("ix_canvas_calendar_events_date", "canvas_calendar_events", ["date"])
    op.create_index(
        "ix_canvas_calendar_events_course", "canvas_calendar_events", ["course_id"]
    )
    op.add_column(
        "study_tasks",
        sa.Column("canvas_appointment_group_id", sa.BigInteger(), nullable=True, unique=True),
    )


def downgrade() -> None:
    op.drop_column("study_tasks", "canvas_appointment_group_id")
    op.drop_index("ix_canvas_calendar_events_course", table_name="canvas_calendar_events")
    op.drop_index("ix_canvas_calendar_events_date", table_name="canvas_calendar_events")
    op.drop_table("canvas_calendar_events")
