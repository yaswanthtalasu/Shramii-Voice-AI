"""Domain constants, enums, and business-rule definitions for Shramii Voice AI."""

from enum import StrEnum
from zoneinfo import ZoneInfo

APP_TIMEZONE_NAME = "Asia/Kolkata"
APP_TIMEZONE = ZoneInfo(APP_TIMEZONE_NAME)


class TimeSlot(StrEnum):
    """Fixed, non-overlapping daily service time slots."""

    SLOT_09_11 = "09:00-11:00"
    SLOT_11_13 = "11:00-13:00"
    SLOT_14_16 = "14:00-16:00"
    SLOT_16_18 = "16:00-18:00"


VALID_TIME_SLOTS: tuple[str, ...] = tuple(slot.value for slot in TimeSlot)


class VisitStatus(StrEnum):
    """Lifecycle states for customer visits and conversations."""

    PENDING_CONFIRMATION = "pending_confirmation"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    RESCHEDULE_REQUESTED = "reschedule_requested"
    NO_ANSWER = "no_answer"
    CLARIFICATION_REQUIRED = "clarification_required"
    HUMAN_HANDOFF = "human_handoff"
    COMPLETED = "completed"


class Language(StrEnum):
    """Supported customer communication languages."""

    ENGLISH = "en"
    HINDI = "hi"


class TechnicianAvailability(StrEnum):
    """Technician operational availability statuses."""

    AVAILABLE = "available"
    BUSY = "busy"
    ON_LEAVE = "on_leave"


class WaitingListStatus(StrEnum):
    """Statuses for waiting-list entries."""

    WAITING = "waiting"
    ALLOCATED = "allocated"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class WaitingListPriority(StrEnum):
    """Priority tiers for waiting-list customers."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class CallResponseStatus(StrEnum):
    """Outcome classification for a calling attempt."""

    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    RESCHEDULE_REQUESTED = "reschedule_requested"
    NO_ANSWER = "no_answer"
    CLARIFICATION_REQUIRED = "clarification_required"
    OPT_OUT = "opt_out"
    HUMAN_HANDOFF = "human_handoff"


class UrgencyLevel(StrEnum):
    """Extracted urgency level for a repair issue."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    EMERGENCY = "emergency"


class ConversationStatus(StrEnum):
    """Status of a simulated text conversation in MongoDB."""

    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    NO_ANSWER = "no_answer"
    CLARIFICATION_REQUIRED = "clarification_required"
    HUMAN_HANDOFF = "human_handoff"


class ApplianceType(StrEnum):
    """Supported home appliance categories."""

    AC = "AC"
    REFRIGERATOR = "Refrigerator"
    WASHING_MACHINE = "Washing Machine"
    MICROWAVE = "Microwave"
    DISHWASHER = "Dishwasher"
    WATER_PURIFIER = "Water Purifier"


BUSINESS_RULES: tuple[str, ...] = (
    "No answer must not automatically cancel an appointment.",
    "An unclear or contradictory response must require clarification.",
    "A cancelled appointment releases its allocated slot.",
    "Rescheduling must reserve a new valid slot before releasing the old one, within a transaction.",
    "An opt-out request must prevent future calls without automatically cancelling the appointment.",
    "Waiting-list customers must be eligible for the available time slot and technician specialization.",
    "Urgent or unclear cases must be flagged for human intervention.",
    "Preserve decision reasons and audit history.",
    "Database updates must be safe against duplicate requests and concurrent bookings.",
)
