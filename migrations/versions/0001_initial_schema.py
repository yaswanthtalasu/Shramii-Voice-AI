"""Initial PostgreSQL schema for Shramii Voice AI Appointment Management System.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("phone_number", sa.String(length=20), nullable=False),
        sa.Column("preferred_language", sa.String(length=10), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("do_not_call", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "preferred_language IN ('en', 'hi')",
            name="ck_customers_preferred_language",
        ),
        sa.PrimaryKeyConstraint("customer_id"),
        sa.UniqueConstraint("phone_number"),
    )
    op.create_index("ix_customers_do_not_call", "customers", ["do_not_call"])
    op.create_index("ix_customers_phone_number", "customers", ["phone_number"], unique=True)

    op.create_table(
        "technicians",
        sa.Column("technician_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("specialization", postgresql.ARRAY(sa.String(length=60)), nullable=False),
        sa.Column("availability_status", sa.String(length=30), nullable=False),
        sa.CheckConstraint(
            "availability_status IN ('available', 'busy', 'on_leave')",
            name="ck_technicians_availability_status",
        ),
        sa.PrimaryKeyConstraint("technician_id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "visits",
        sa.Column("visit_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("appliance_type", sa.String(length=60), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("original_time_slot", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending_confirmation', 'confirmed', 'cancelled', "
            "'reschedule_requested', 'no_answer', 'clarification_required', "
            "'human_handoff', 'completed')",
            name="ck_visits_status",
        ),
        sa.CheckConstraint(
            "original_time_slot IN ('09:00-11:00', '11:00-13:00', '14:00-16:00', '16:00-18:00')",
            name="ck_visits_original_time_slot",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.customer_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("visit_id"),
    )
    op.create_index("ix_visits_customer_id", "visits", ["customer_id"])
    op.create_index("ix_visits_scheduled_date", "visits", ["scheduled_date"])
    op.create_index("ix_visits_scheduled_date_status", "visits", ["scheduled_date", "status"])

    op.create_table(
        "waiting_list",
        sa.Column("waiting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("appliance_type", sa.String(length=60), nullable=False),
        sa.Column("preferred_date", sa.Date(), nullable=False),
        sa.Column("preferred_time_slot", sa.String(length=20), nullable=False),
        sa.Column("priority", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "preferred_time_slot IN ('09:00-11:00', '11:00-13:00', '14:00-16:00', '16:00-18:00')",
            name="ck_waiting_list_preferred_time_slot",
        ),
        sa.CheckConstraint("priority IN ('high', 'medium', 'low')", name="ck_waiting_list_priority"),
        sa.CheckConstraint(
            "status IN ('waiting', 'allocated', 'cancelled', 'expired')",
            name="ck_waiting_list_status",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.customer_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("waiting_id"),
    )
    op.create_index("ix_waiting_list_customer_id", "waiting_list", ["customer_id"])
    op.create_index(
        "ix_waiting_list_date_slot_status",
        "waiting_list",
        ["preferred_date", "preferred_time_slot", "status"],
    )

    op.create_table(
        "call_responses",
        sa.Column("response_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("visit_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("response", sa.Text(), nullable=False),
        sa.Column("response_status", sa.String(length=40), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempt_number >= 1", name="ck_call_responses_attempt_min"),
        sa.CheckConstraint(
            "response_status IN ('confirmed', 'cancelled', 'reschedule_requested', "
            "'no_answer', 'clarification_required', 'opt_out', 'human_handoff')",
            name="ck_call_responses_status",
        ),
        sa.ForeignKeyConstraint(["visit_id"], ["visits.visit_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("response_id"),
        sa.UniqueConstraint("visit_id", "attempt_number", name="uq_call_responses_visit_attempt"),
    )
    op.create_index("ix_call_responses_visit_id", "call_responses", ["visit_id"])

    op.create_table(
        "final_schedule",
        sa.Column("schedule_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("visit_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("technician_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("time_slot", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "time_slot IN ('09:00-11:00', '11:00-13:00', '14:00-16:00', '16:00-18:00')",
            name="ck_final_schedule_time_slot",
        ),
        sa.ForeignKeyConstraint(["technician_id"], ["technicians.technician_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["visit_id"], ["visits.visit_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("schedule_id"),
        sa.UniqueConstraint(
            "technician_id",
            "scheduled_date",
            "time_slot",
            name="uq_final_schedule_tech_date_slot",
        ),
        sa.UniqueConstraint(
            "visit_id",
            name="uq_final_schedule_visit_id",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_final_schedule_date_slot", "final_schedule", ["scheduled_date", "time_slot"])
    op.create_index("ix_final_schedule_scheduled_date", "final_schedule", ["scheduled_date"])
    op.create_index("ix_final_schedule_technician_id", "final_schedule", ["technician_id"])


def downgrade() -> None:
    op.drop_index("ix_final_schedule_technician_id", table_name="final_schedule")
    op.drop_index("ix_final_schedule_scheduled_date", table_name="final_schedule")
    op.drop_index("ix_final_schedule_date_slot", table_name="final_schedule")
    op.drop_table("final_schedule")

    op.drop_index("ix_call_responses_visit_id", table_name="call_responses")
    op.drop_table("call_responses")

    op.drop_index("ix_waiting_list_date_slot_status", table_name="waiting_list")
    op.drop_index("ix_waiting_list_customer_id", table_name="waiting_list")
    op.drop_table("waiting_list")

    op.drop_index("ix_visits_scheduled_date_status", table_name="visits")
    op.drop_index("ix_visits_scheduled_date", table_name="visits")
    op.drop_index("ix_visits_customer_id", table_name="visits")
    op.drop_table("visits")

    op.drop_table("technicians")

    op.drop_index("ix_customers_phone_number", table_name="customers")
    op.drop_index("ix_customers_do_not_call", table_name="customers")
    op.drop_table("customers")
