"""Tests for deduplication fingerprints."""

from dataclasses import replace
import time

import pytest

from custom_components.daylight_calendar_import.dedup import (
    event_fingerprint,
    source_fingerprint,
)
from custom_components.daylight_calendar_import.models import EventDraft
from custom_components.daylight_calendar_import.timezone_resolution import TemporalEvidence


def draft(
    *,
    title="Soccer Practice",
    start="2026-10-08T17:30:00-07:00",
    end="2026-10-08T18:30:00-07:00",
    all_day=False,
    location="Rancho Bernardo Community Park",
    description="Bring water",
    confidence=0.9,
):
    return EventDraft(
        title=title,
        start=start,
        end=end,
        all_day=all_day,
        location=location,
        description=description,
        confidence=confidence,
    )


def test_source_fingerprint_is_stable_private_and_case_sensitive():
    first = source_fingerprint("  Message-ID:ABC  ")

    assert first == source_fingerprint("Message-ID:ABC")
    assert first != source_fingerprint("Message-ID:abc")
    assert "Message-ID" not in first
    assert first.startswith("v1:source:")
    assert first == "v1:source:631bc23dac49c5dd8a213030d41a01ac6481712384b874aec60168ee33b84dcf"


def test_source_fingerprint_rejects_blank_id():
    with pytest.raises(ValueError, match="^source_id must be a non-empty string$"):
        source_fingerprint("   ")


def test_event_fingerprint_normalizes_text_timezone_and_confidence():
    first = draft()
    equivalent = draft(
        title="  SOCCER   practice ",
        start="2026-10-09T00:30:00+00:00",
        end="2026-10-09T01:30:00+00:00",
        location="rancho bernardo\u00a0community park",
        description="BRING   WATER",
        confidence=0.1,
    )

    assert event_fingerprint(first) == event_fingerprint(equivalent)
    assert event_fingerprint(first).startswith("v1:event:")


def test_event_fingerprint_keeps_meaningful_event_differences():
    baseline = event_fingerprint(draft())

    assert baseline != event_fingerprint(draft(title="Soccer Game"))
    assert baseline != event_fingerprint(draft(location="Different Park"))
    assert baseline != event_fingerprint(draft(description="Bring cleats"))
    assert baseline != event_fingerprint(
        draft(
            start="2026-10-08T18:30:00-07:00",
            end="2026-10-08T19:30:00-07:00",
        )
    )


def test_event_fingerprint_handles_all_day_dates():
    first = draft(
        title="Picture Day",
        start="2026-10-09",
        end="2026-10-10",
        all_day=True,
        location=None,
        description=None,
    )
    second = draft(
        title="picture day",
        start="2026-10-09",
        end="2026-10-10",
        all_day=True,
        location="",
        description="",
    )

    assert event_fingerprint(first) == event_fingerprint(second)


def test_event_fingerprint_v1_wire_format_is_stable():
    """Persisted v1 fingerprints must not change without a version bump."""
    timed_event = draft(
        title="Café Practice",
        location="Parque",
        description="Bring crème brûlée",
    )
    assert event_fingerprint(timed_event) == (
        "v1:event:1126c90f3cb7609ce8a8c602a273b60c64e1c9a5ad220fc285a44dd55b992c54"
    )

    all_day_event = draft(
        title="Picture Day",
        start="2026-10-09",
        end="2026-10-10",
        all_day=True,
        location=None,
        description=None,
    )
    assert event_fingerprint(all_day_event) == (
        "v1:event:235ce1fe9f1b079d695417d776dc46a2d1c6a58e8c20d3de110c5c9d93c8a693"
    )


def test_unresolved_event_fingerprint_v1_wire_format_is_stable():
    """Pending review identity persists across upgrades and provisional offsets."""
    temporal = TemporalEvidence(
        "2026-10-08T17:30:00", "2026-10-08T18:30:00",
        "America/Los_Angeles", "America/Los_Angeles",
        "explicit", "confirmation_required",
        start_location_type="venue", start_location_value="  Café de la Gare ",
        end_location_type="venue", end_location_value="Central Station",
        explicit_timezone="America/Los_Angeles", source_evidence_id="a" * 64,
    )
    event = replace(draft(), temporal=temporal)
    expected = "v1:event:c849fcf612ccac25e7b4821491d2a03e260057a39c4ca4aa72debc387fb59283"
    assert event_fingerprint(event) == expected
    assert event_fingerprint(EventDraft.from_mapping(event.as_dict())) == expected
    assert event_fingerprint(replace(
        event, start="2026-10-08T17:30:00-05:00", end="2026-10-08T18:30:00-05:00",
    )) == expected
    for changes in (
        {"start_local": "2026-10-08T17:45:00"},
        {"end_local": "2026-10-08T18:45:00"},
        {"start_location_value": "Other Station"},
        {"end_location_value": "Other Station"},
        {"explicit_timezone": "America/New_York"},
        {"source_evidence_id": "b" * 64},
    ):
        assert event_fingerprint(replace(event, temporal=replace(temporal, **changes))) != expected


def test_timed_event_fingerprint_does_not_depend_on_host_timezone(monkeypatch):
    """Previously persisted UTC identity must survive a host TZ change."""
    event = draft(
        title="Café Practice", location="Parque", description="Bring crème brûlée",
    )
    expected = "v1:event:1126c90f3cb7609ce8a8c602a273b60c64e1c9a5ad220fc285a44dd55b992c54"
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "America/New_York")
            time.tzset()
            assert event_fingerprint(event) == expected
    finally:
        time.tzset()
