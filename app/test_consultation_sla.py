"""Consultation follow-up SLA uses backend-configured working time."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.services.consultation_sla import consultation_deadline, consultation_follow_up


VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


def test_deadline_stays_in_same_workday_when_capacity_is_available(monkeypatch):
    monkeypatch.setattr(settings, "CONSULTATION_RESPONSE_SLA_HOURS", 8)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_START_HOUR", 9)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_END_HOUR", 21)
    monkeypatch.setattr(settings, "CONSULTATION_WORKING_DAYS", "0,1,2,3,4,5,6")

    deadline = consultation_deadline(datetime(2026, 11, 26, 10, 0, tzinfo=VIETNAM))

    assert deadline == datetime(2026, 11, 26, 18, 0, tzinfo=VIETNAM)


def test_deadline_carries_remaining_hours_to_next_workday(monkeypatch):
    monkeypatch.setattr(settings, "CONSULTATION_RESPONSE_SLA_HOURS", 8)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_START_HOUR", 9)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_END_HOUR", 21)
    monkeypatch.setattr(settings, "CONSULTATION_WORKING_DAYS", "0,1,2,3,4,5,6")

    deadline = consultation_deadline(datetime(2026, 11, 26, 18, 0, tzinfo=VIETNAM))

    assert deadline == datetime(2026, 11, 27, 14, 0, tzinfo=VIETNAM)


def test_deadline_sent_to_writer_has_exact_backend_values(monkeypatch):
    monkeypatch.setattr(settings, "CONSULTATION_RESPONSE_SLA_HOURS", 8)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_START_HOUR", 9)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_END_HOUR", 21)
    monkeypatch.setattr(settings, "CONSULTATION_WORKING_DAYS", "0,1,2,3,4,5,6")

    facts = consultation_follow_up(datetime(2026, 11, 26, 18, 0, tzinfo=VIETNAM))

    assert facts["expected_contact_within_working_hours"] == 8
    assert facts["expected_contact_deadline"] == "2026-11-27T14:00:00+07:00"
    assert facts["expected_contact_deadline_display"] == "14:00 ngày 27/11/2026"
    assert facts["working_hours_display"] == "09:00–21:00"


def test_non_working_days_are_skipped(monkeypatch):
    monkeypatch.setattr(settings, "CONSULTATION_RESPONSE_SLA_HOURS", 8)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_START_HOUR", 9)
    monkeypatch.setattr(settings, "CONSULTATION_WORKDAY_END_HOUR", 21)
    monkeypatch.setattr(settings, "CONSULTATION_WORKING_DAYS", "0,1,2,3,4")

    deadline = consultation_deadline(datetime(2026, 11, 27, 18, 0, tzinfo=VIETNAM))

    assert deadline == datetime(2026, 11, 30, 14, 0, tzinfo=VIETNAM)
