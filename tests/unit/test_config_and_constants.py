"""Unit tests for configuration, domain constants, schemas, and mock data specs."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from app.config import ConfigurationError, load_settings
from app.constants import (
    APP_TIMEZONE,
    BUSINESS_RULES,
    Language,
    TimeSlot,
    VALID_TIME_SLOTS,
    VisitStatus,
)
from app.services.mock_data import (
    BOOKED_VISITS_SPEC,
    TECHNICIANS_SPEC,
    WAITING_LIST_SPEC,
    get_tomorrow_ist,
)

pytestmark = pytest.mark.unit


def test_missing_env_raises_configuration_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("DATABASE_URL", "MONGODB_URI", "MONGODB_DATABASE"):
        monkeypatch.delenv(var, raising=False)

    empty_env = tmp_path / ".env"
    empty_env.write_text("", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="Missing required environment variable"):
        load_settings(env_file=empty_env)


def test_invalid_database_url_raises_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite:///local.db")
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    monkeypatch.setenv("MONGODB_DATABASE", "shramii_test")

    with pytest.raises(ConfigurationError, match="PostgreSQL connection string"):
        load_settings(env_file=tmp_path / ".env")


def test_valid_settings_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://postgres:pass@localhost:5432/shramii_voice_ai"
    )
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017")
    monkeypatch.setenv("MONGODB_DATABASE", "shramii_voice_ai")

    settings = load_settings(env_file=tmp_path / ".env")
    assert settings.mongodb_database == "shramii_voice_ai"


def test_time_slots_and_visit_states() -> None:
    assert VALID_TIME_SLOTS == (
        "09:00-11:00",
        "11:00-13:00",
        "14:00-16:00",
        "16:00-18:00",
    )
    expected_states = {
        "pending_confirmation",
        "confirmed",
        "cancelled",
        "reschedule_requested",
        "no_answer",
        "clarification_required",
        "human_handoff",
        "completed",
    }
    assert {s.value for s in VisitStatus} == expected_states
    assert len(BUSINESS_RULES) == 9


def test_tomorrow_ist_uses_asia_kolkata() -> None:
    # 2026-12-29 23:30 UTC is 2026-12-30 05:00 IST -> tomorrow IST is 2026-12-31
    utc_dt = datetime.fromisoformat("2026-12-29T23:30:00+00:00")
    tomorrow = get_tomorrow_ist(utc_dt)
    assert tomorrow.isoformat() == "2026-12-31"
    assert APP_TIMEZONE.key == "Asia/Kolkata"


def test_mock_data_counts_languages_and_no_initial_conflicts() -> None:
    assert len(TECHNICIANS_SPEC) == 3
    assert len(BOOKED_VISITS_SPEC) == 10
    assert len(WAITING_LIST_SPEC) == 4

    languages = {v.language for v in BOOKED_VISITS_SPEC} | {
        w.language for w in WAITING_LIST_SPEC
    }
    assert languages == {Language.ENGLISH, Language.HINDI}

    # Ensure zero (technician_key, time_slot) conflicts and specialization match
    tech_specs = {key: set(specs) for key, _name, specs in TECHNICIANS_SPEC}
    allocated_pairs: set[tuple[str, TimeSlot]] = set()
    for visit in BOOKED_VISITS_SPEC:
        pair = (visit.technician_key, visit.time_slot)
        assert pair not in allocated_pairs, f"Duplicate initial slot {pair}"
        allocated_pairs.add(pair)
        assert visit.appliance.value in tech_specs[visit.technician_key]
