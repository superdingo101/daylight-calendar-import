"""Read-only HA calendar observation and pure matching integration."""

import asyncio

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from zoneinfo import ZoneInfo

import pytest
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.calendar import CalendarEvent
from homeassistant.components.calendar.const import DATA_COMPONENT
from homeassistant.core import Context
from homeassistant.exceptions import Unauthorized

from custom_components.daylight_calendar_import.calendar_observation import (
    CalendarObservationError,
    _candidate,
    async_classify_conflicts,
    async_observe_candidates,
    observation_window,
)
from custom_components.daylight_calendar_import.models import EventDraft


ZONE = ZoneInfo("America/Los_Angeles")


def draft(*, all_day=False):
    return EventDraft(
        title="Practice",
        start="2026-10-31" if all_day else "2026-10-08T17:30:00-07:00",
        end="2026-11-02" if all_day else "2026-10-08T18:30:00-07:00",
        all_day=all_day,
    )


READ_CONTEXT = Context(user_id="reviewer")


def hass(response):
    """Fake the read-only entity API, not the control-only HA service."""
    providers = {}
    for calendar_id, record in (response if isinstance(response, dict) else {}).items():
        if record is None:
            continue
        values = record.get("events") if isinstance(record, dict) else record
        if isinstance(values, list):
            values = [SimpleNamespace(**value) if isinstance(value, dict) else value
                      for value in values]
        providers[calendar_id] = SimpleNamespace(async_get_events=AsyncMock(
            return_value=values,
        ))
    component = SimpleNamespace(get_entity=Mock(side_effect=providers.get))
    user = SimpleNamespace(permissions=SimpleNamespace(check_entity=Mock(return_value=True)))
    auth = SimpleNamespace(async_get_user=AsyncMock(return_value=user))
    fake = SimpleNamespace(
        auth=auth, data={DATA_COMPONENT: component},
        services=SimpleNamespace(async_call=AsyncMock(
            side_effect=AssertionError("get_events service requires control permission"),
        )),
        providers=providers, user=user,
    )
    return fake


def existing(**changes):
    result = {"summary": "Practice", "start": "2026-10-08T17:30:00-07:00",
              "end": "2026-10-08T18:30:00-07:00"}
    result.update(changes)
    return result


def test_observation_window_retains_local_timezone_and_dst_boundaries():
    start, end = observation_window(draft(all_day=True), local_zone=ZONE)
    assert start.isoformat() == "2026-10-31T00:00:00-07:00"
    assert end.isoformat() == "2026-11-02T00:00:00-08:00"
    timed_start, timed_end = observation_window(draft(), local_zone=ZONE)
    assert timed_start.hour == 17
    assert timed_end.hour == 18


def test_window_rejects_reversed_dates():
    invalid = EventDraft("Practice", "2026-10-09", "2026-10-08", True)
    with pytest.raises(CalendarObservationError, match="^Invalid event interval$"):
        observation_window(invalid, local_zone=ZONE)


async def test_empty_observation_scope_never_queries_home_assistant():
    fake = hass(None)
    assert await async_observe_candidates(
        fake, draft(), observed_calendars=[], local_zone=ZONE, context=READ_CONTEXT
    ) == ()
    fake.services.async_call.assert_not_awaited()


@pytest.mark.parametrize("entities", [["sensor.fake"], [None], ["calendar.family", 7], [["calendar.work"]]])
async def test_invalid_observation_scope_rejected_before_provider_call(entities):
    fake = hass(None)
    with pytest.raises(CalendarObservationError, match="Invalid observation calendar"):
        await async_observe_candidates(fake, draft(), observed_calendars=entities, local_zone=ZONE, context=READ_CONTEXT)
    fake.services.async_call.assert_not_awaited()


async def test_read_only_query_uses_requested_scope_context_and_local_interval():
    context = READ_CONTEXT
    fake = hass({
        "calendar.work": {"events": [existing()]},
        "calendar.other": {"events": []},
    })
    found = await async_observe_candidates(
        fake, draft(),
        observed_calendars=["calendar.work", "calendar.work", "calendar.other"],
        local_zone=ZONE, context=context,
    )
    assert len(found) == 1
    assert found[0].calendar_entity == "calendar.work"
    assert found[0].title == "Practice"
    fake.services.async_call.assert_not_awaited()
    fake.auth.async_get_user.assert_awaited_once_with("reviewer")
    assert fake.user.permissions.check_entity.call_args_list == [
        call("calendar.work", POLICY_READ), call("calendar.other", POLICY_READ)
    ]
    start = datetime.fromisoformat("2026-10-08T17:30:00-07:00").astimezone(ZONE)
    end = datetime.fromisoformat("2026-10-08T18:30:00-07:00").astimezone(ZONE)
    fake.providers["calendar.work"].async_get_events.assert_awaited_once_with(
        fake, start, end
    )
    fake.providers["calendar.other"].async_get_events.assert_awaited_once_with(
        fake, start, end
    )


@pytest.mark.parametrize("response", [
    None, [],
    {"calendar.work": None},
    {"calendar.work": {}},
    {"calendar.work": {"events": "not a list"}},
])
async def test_missing_or_invalid_provider_responses_are_not_empty_agendas(response):
    fake = hass(response)
    with pytest.raises(CalendarObservationError):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT
        )


@pytest.mark.parametrize("event", [
    None,
    {"start": "2026-10-08", "end": "2026-10-09"},
    {"summary": "Practice", "start": "2026-10-08", "end": 17},
    {"summary": "Practice", "start": "2026-10-08", "end": "2026-10-09T10:00:00+00:00"},
    {"summary": "Practice", "start": "bad-date-!", "end": "2026-10-09"},
])
async def test_malformed_calendar_items_raise_instead_of_disappearing(event):
    fake = hass({"calendar.work": {"events": [event]}})
    with pytest.raises(CalendarObservationError):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT
        )


async def test_all_day_calendar_response_maps_to_all_day_candidate():
    fake = hass({"calendar.work": {"events": [
        {"summary": "Vacation", "start": "2026-10-31", "end": "2026-11-02"}
    ]}})
    result = await async_observe_candidates(
        fake, draft(all_day=True), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT
    )
    assert result[0].all_day is True
    assert result[0].start == "2026-10-31"


async def test_match_classifies_duplicate_conflict_and_ignores_unrelated_events():
    fake = hass({"calendar.work": {"events": [
        existing(),
        existing(summary="Other appointment"),
        existing(summary="Later", start="2026-10-09T09:00:00-07:00",
                 end="2026-10-09T10:00:00-07:00"),
    ]}})
    matches = await async_classify_conflicts(
        fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT
    )
    assert [match.kind for match in matches] == ["exact_duplicate", "conflict"]
    assert all(match.calendar_entity == "calendar.work" for match in matches)


async def test_unavailable_calendar_failure_propagates():
    fake = hass(None)
    fake.data[DATA_COMPONENT].get_entity.side_effect = lambda _entity: SimpleNamespace(
        async_get_events=AsyncMock(side_effect=RuntimeError("provider timeout")),
    )
    with pytest.raises(CalendarObservationError, match="Calendar observation is incomplete"):
        await async_classify_conflicts(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
        )


def test_observation_window_accepts_elapsed_time_across_fall_dst_fold():
    # 01:30 PDT precedes 01:15 PST by 45 minutes, despite reversed wall time.
    folded = EventDraft(
        "DST practice", "2026-11-01T01:30:00-07:00",
        "2026-11-01T01:15:00-08:00", False,
    )
    start, end = observation_window(folded, local_zone=ZONE)
    assert start.isoformat() == "2026-11-01T01:30:00-07:00"
    assert end.isoformat() == "2026-11-01T01:15:00-08:00"


def test_observation_window_rejects_naive_timed_drafts():
    naive = EventDraft(
        "Practice", "2026-10-08T17:30:00", "2026-10-08T18:30:00-07:00", False,
    )
    with pytest.raises(CalendarObservationError, match="require UTC offsets"):
        observation_window(naive, local_zone=ZONE)
    naive_end = EventDraft(
        "Practice", "2026-10-08T17:30:00-07:00", "2026-10-08T18:30:00", False,
    )
    with pytest.raises(CalendarObservationError, match="require UTC offsets"):
        observation_window(naive_end, local_zone=ZONE)


@pytest.mark.parametrize(("start", "end"), [
    ("nonsense-time", "2026-10-08T18:00:00-07:00"),
    ("2026-10-08T17:00:00-07:00", "bad-end"),
    ("2026-10-08T17:00:00", "2026-10-08T18:00:00-07:00"),
    ("2026-10-08T17:00:00-07:00", "2026-10-08T18:00:00"),
    ("2026-10-08T19:00:00-07:00", "2026-10-08T18:00:00-07:00"),
])
async def test_invalid_timed_provider_events_are_rejected_at_observation_boundary(
    start, end,
):
    fake = hass({"calendar.work": {"events": [existing(start=start, end=end)]}})
    with pytest.raises(CalendarObservationError, match="timed calendar interval|timezone offsets"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
        )


@pytest.mark.parametrize(("start", "end"), [
    ("2026-10-09", "2026-10-08"),
    ("2026-10-08", "2026-10-08"),
])
async def test_invalid_all_day_provider_duration_is_rejected(start, end):
    fake = hass({"calendar.work": {"events": [
        existing(start=start, end=end)
    ]}})
    with pytest.raises(CalendarObservationError, match="all-day calendar interval"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
        )


async def test_zero_duration_timed_provider_event_is_observable_but_not_a_conflict():
    # HA 2026.7.4 permits zero-duration provider events, e.g. from Google.
    point = existing(
        summary="Practice",
        start="2026-10-08T17:30:00-07:00",
        end="2026-10-09T00:30:00+00:00",
    )
    fake = hass({"calendar.work": {"events": [
        point,
        existing(summary="Real conflict"),
        existing(summary="Outside", start="2026-10-09T09:00:00-07:00",
                 end="2026-10-09T10:00:00-07:00"),
    ]}})
    observed = await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
    )
    assert len(observed) == 3
    assert observed[0].start == point["start"]
    assert observed[0].end == point["end"]
    matches = await async_classify_conflicts(
        fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
    )
    assert [(m.kind, m.existing_title) for m in matches] == [
        ("conflict", "Real conflict")
    ]


def test_invalid_timed_draft_is_rejected_as_observation_error():
    broken = EventDraft(
        "Broken", "not-a-datetime", "2026-10-08T18:30:00-07:00", False,
    )
    with pytest.raises(CalendarObservationError, match="Invalid timed observation"):
        observation_window(broken, local_zone=ZONE)
    broken_end = EventDraft(
        "Broken", "2026-10-08T17:30:00-07:00", "not-a-datetime", False,
    )
    with pytest.raises(CalendarObservationError, match="Invalid timed observation"):
        observation_window(broken_end, local_zone=ZONE)


async def test_all_day_provider_events_still_reach_classifier():
    fake = hass({"calendar.work": {"events": [
        {"summary": "Practice", "start": "2026-10-31", "end": "2026-11-02"},
        {"summary": "Next holiday", "start": "2026-11-02", "end": "2026-11-03"},
    ]}})
    matches = await async_classify_conflicts(
        fake, draft(all_day=True),
        observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
    )
    assert [(match.kind, match.existing_title) for match in matches] == [
        ("exact_duplicate", "Practice")
    ]


async def test_valid_timed_provider_interval_crosses_repeated_dst_hour():
    fake = hass({"calendar.work": {"events": [
        existing(start="2026-11-01T01:30:00-07:00",
                 end="2026-11-01T01:15:00-08:00"),
    ]}})
    observed = await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE, context=READ_CONTEXT,
    )
    assert len(observed) == 1
    assert observed[0].start == "2026-11-01T01:30:00-07:00"



async def test_read_only_user_can_observe_but_control_service_is_never_called():
    fake = hass({"calendar.school": {"events": [existing()]}})
    results = await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
        context=READ_CONTEXT,
    )
    assert len(results) == 1
    fake.user.permissions.check_entity.assert_called_once_with(
        "calendar.school", POLICY_READ
    )
    fake.services.async_call.assert_not_awaited()


async def test_user_without_calendar_read_permission_is_denied_before_provider_access():
    fake = hass({"calendar.school": {"events": [existing()]}})
    fake.user.permissions.check_entity.return_value = False
    with pytest.raises(Unauthorized):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
            context=READ_CONTEXT,
        )
    fake.providers["calendar.school"].async_get_events.assert_not_awaited()


async def test_no_user_or_missing_user_is_denied_before_provider_access():
    fake = hass({"calendar.school": {"events": [existing()]}})
    with pytest.raises(Unauthorized):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
        )
    with pytest.raises(Unauthorized):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
            context=Context(),
        )
    fake.auth.async_get_user.return_value = None
    with pytest.raises(Unauthorized):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
            context=READ_CONTEXT,
        )
    fake.providers["calendar.school"].async_get_events.assert_not_awaited()


async def test_read_permission_checks_all_calendars_before_fetching_any():
    fake = hass({
        "calendar.school": {"events": [existing()]},
        "calendar.private": {"events": [existing(summary="Secret")]},
    })
    fake.user.permissions.check_entity.side_effect = lambda entity, policy: (
        policy == POLICY_READ and entity == "calendar.school"
    )
    with pytest.raises(Unauthorized):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school", "calendar.private"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    fake.providers["calendar.school"].async_get_events.assert_not_awaited()
    fake.providers["calendar.private"].async_get_events.assert_not_awaited()


async def test_missing_calendar_component_and_entity_fail_closed():
    fake = hass({"calendar.school": {"events": [existing()]}})
    fake.data.pop(DATA_COMPONENT)
    with pytest.raises(CalendarObservationError, match="unavailable"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
            context=READ_CONTEXT,
        )
    fake = hass({"calendar.school": {"events": [existing()]}})
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school", "calendar.missing"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    fake.providers["calendar.school"].async_get_events.assert_not_awaited()


async def test_native_provider_date_datetime_values_and_missing_fields():
    raw = [
        SimpleNamespace(summary="Holiday", start=date(2026, 10, 8),
                        end=date(2026, 10, 9)),
        SimpleNamespace(summary="Meeting",
                        start=datetime.fromisoformat("2026-10-08T17:30:00-07:00"),
                        end=datetime.fromisoformat("2026-10-08T18:30:00-07:00")),
    ]
    fake = hass({"calendar.school": {"events": []}})
    fake.providers["calendar.school"].async_get_events.return_value = raw
    candidates = await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.school"], local_zone=ZONE,
        context=READ_CONTEXT,
    )
    assert [value.all_day for value in candidates] == [True, False]
    assert candidates[0].start == "2026-10-08"
    assert candidates[1].start == "2026-10-08T17:30:00-07:00"

    fake.providers["calendar.school"].async_get_events.return_value = [
        SimpleNamespace(start=date(2026, 10, 8), end=date(2026, 10, 9))
    ]
    with pytest.raises(CalendarObservationError, match="Missing calendar event"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.school"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


def test_candidate_rejects_non_mapping_response():
    with pytest.raises(CalendarObservationError, match="Invalid calendar event response"):
        _candidate("calendar.work", None)


async def test_native_same_day_all_day_event_is_normalized_and_counted_as_conflict():
    """Native HA CalendarEvent expands a same-date all-day event to one day."""
    native = CalendarEvent(
        start=date(2026, 10, 31),
        end=date(2026, 10, 31),
        summary="Same-day holiday",
    )
    assert native.end == date(2026, 11, 1)
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].async_get_events.return_value = [
        native,
        CalendarEvent(
            start=date(2026, 10, 31),
            end=date(2026, 11, 2),
            summary="Practice",
        ),
    ]
    observed = await async_observe_candidates(
        fake, draft(all_day=True),
        observed_calendars=["calendar.work"], local_zone=ZONE,
        context=READ_CONTEXT,
    )
    assert [(event.start, event.end) for event in observed] == [
        ("2026-10-31", "2026-11-01"),
        ("2026-10-31", "2026-11-02"),
    ]
    matches = await async_classify_conflicts(
        fake, draft(all_day=True),
        observed_calendars=["calendar.work"], local_zone=ZONE,
        context=READ_CONTEXT,
    )
    assert [(match.kind, match.existing_title) for match in matches] == [
        ("conflict", "Same-day holiday"),
        ("exact_duplicate", "Practice"),
    ]


async def test_native_same_day_event_can_be_an_exact_duplicate():
    """Do not silently discard a normalized event with the same title."""
    native = CalendarEvent(
        start=date(2026, 10, 31),
        end=date(2026, 10, 31),
        summary="Practice",
    )
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].async_get_events.return_value = [native]
    one_day_draft = EventDraft(
        "Practice", "2026-10-31", "2026-11-01", True,
    )
    matches = await async_classify_conflicts(
        fake, one_day_draft,
        observed_calendars=["calendar.work"], local_zone=ZONE,
        context=READ_CONTEXT,
    )
    assert [(match.kind, match.existing_title) for match in matches] == [
        ("exact_duplicate", "Practice"),
    ]


async def test_native_timed_zero_duration_remains_a_non_overlapping_point():
    """Unlike all-day events, native timed events retain equal timestamps."""
    start = datetime.fromisoformat("2026-10-08T17:30:00-07:00")
    native = CalendarEvent(start=start, end=start, summary="Practice")
    assert native.end == native.start
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].async_get_events.return_value = [
        native,
        CalendarEvent(
            start=start,
            end=datetime.fromisoformat("2026-10-08T18:30:00-07:00"),
            summary="Other appointment",
        ),
    ]
    matches = await async_classify_conflicts(
        fake, draft(), observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT,
    )
    assert [(match.kind, match.existing_title) for match in matches] == [
        ("conflict", "Other appointment"),
    ]


@pytest.mark.parametrize(("start", "end"), [
    ("not-a-date", "2026-10-09"),
    ("2026-10-08", "not-a-date"),
])
def test_invalid_all_day_draft_uses_observation_error(start, end):
    with pytest.raises(CalendarObservationError, match="Invalid all-day observation interval"):
        observation_window(EventDraft("Practice", start, end, True), local_zone=ZONE)


@pytest.mark.parametrize(("start", "end"), [
    ("0001-01-01T00:00:00+01:00", "0001-01-01T01:00:00+01:00"),
    ("9999-12-31T22:00:00-02:00", "9999-12-31T23:00:00-02:00"),
])
def test_draft_timezone_conversion_overflow_fails_at_observation_boundary(
    start, end,
):
    """Both ends of Python's supported datetime range can overflow UTC."""
    extreme = EventDraft("Extremely early or late", start, end, False)
    with pytest.raises(CalendarObservationError, match="Invalid timed observation"):
        observation_window(extreme, local_zone=ZONE)


def test_all_day_draft_utc_range_overflow_has_explicit_observation_error():
    """All-day local midnight at year 1 can precede the minimum UTC instant."""
    extreme = EventDraft("Year one", "0001-01-01", "0001-01-02", True)
    with pytest.raises(CalendarObservationError, match="^Invalid event interval$"):
        observation_window(extreme, local_zone=timezone(timedelta(hours=1)))


@pytest.mark.parametrize(("start", "end"), [
    ("0001-01-01T00:00:00+01:00", "0001-01-01T01:00:00+01:00"),
    ("9999-12-31T22:00:00-02:00", "9999-12-31T23:00:00-02:00"),
])
async def test_provider_timezone_conversion_overflow_fails_before_classification(
    start, end,
):
    """Invalid UTC bounds must not be interpreted as an empty agenda."""
    fake = hass({"calendar.work": {"events": [
        existing(start=start, end=end),
    ]}})
    with pytest.raises(CalendarObservationError, match="^Invalid timed calendar interval$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


async def test_all_day_provider_utc_overflow_is_observation_error_not_raw_overflow():
    """The pure matcher also converts local all-day dates to UTC."""
    fake = hass({"calendar.work": {"events": [
        {"summary": "Year one", "start": "0001-01-01", "end": "0001-01-02"},
    ]}})
    fixed_zone = timezone(timedelta(hours=1))
    with pytest.raises(
        CalendarObservationError, match="Invalid calendar interval for classification"
    ):
        await async_classify_conflicts(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=fixed_zone, context=READ_CONTEXT,
        )


# Mutation gates must check the public error contract, not only exception type.
# The review UI depends on distinguishing malformed inputs from incomplete HA
# calendar reads and read authorization failures.
@pytest.mark.parametrize(("item", "expected"), [
    (None, "Invalid calendar event response"),
    ({}, "Missing calendar event fields"),
    ({"summary": "Practice", "start": "bad-date-!", "end": "2026-10-09"},
     "Invalid all-day calendar interval"),
    ({"summary": "Practice", "start": "2026-10-09", "end": "2026-10-08"},
     "Invalid all-day calendar interval"),
    ({"summary": "Practice", "start": "2026-10-08", "end": "2026-10-08"},
     "Invalid all-day calendar interval"),
    ({"summary": "Practice", "start": "2026-10-08", "end":
      "2026-10-08T18:00:00-07:00"}, "Mixed calendar event date formats"),
    ({"summary": "Practice", "start": "2026-10-08T17:00:00-07:00",
      "end": "2026-10-08"}, "Mixed calendar event date formats"),
    ({"summary": "Practice", "start": "nonsense", "end":
      "2026-10-08T18:00:00-07:00"}, "Invalid timed calendar interval"),
    ({"summary": "Practice", "start": "2026-10-08T17:00:00-07:00",
      "end": "nonsense"}, "Invalid timed calendar interval"),
    ({"summary": "Practice", "start": "2026-10-08T17:00:00",
      "end": "2026-10-08T18:00:00-07:00"},
     "Timed calendar events require timezone offsets"),
    ({"summary": "Practice", "start": "2026-10-08T17:00:00-07:00",
      "end": "2026-10-08T18:00:00"},
     "Timed calendar events require timezone offsets"),
    ({"summary": "Practice", "start": "2026-10-08T18:00:00-07:00",
      "end": "2026-10-08T17:00:00-07:00"}, "Invalid timed calendar interval"),
    ({"summary": "Practice", "start": "0001-01-01T00:00:00+01:00",
      "end": "0001-01-01T01:00:00+01:00"}, "Invalid timed calendar interval"),
    ({"summary": "Practice", "start": "9999-12-31T22:00:00-02:00",
      "end": "9999-12-31T23:00:00-02:00"}, "Invalid timed calendar interval"),
])
def test_calendar_candidate_exact_validation_errors(item, expected):
    with pytest.raises(CalendarObservationError) as exc:
        _candidate("calendar.family", item)
    assert str(exc.value) == expected


@pytest.mark.parametrize(("item", "expected"), [
    (EventDraft("Practice", "bad-date", "2026-10-09", True),
     "Invalid all-day observation interval"),
    (EventDraft("Practice", "bad-datetime", "2026-10-08T18:00:00-07:00", False),
     "Invalid timed observation interval"),
    (EventDraft("Practice", "2026-10-08T17:00:00-07:00", "bad-datetime", False),
     "Invalid timed observation interval"),
    (EventDraft("Practice", "2026-10-08T17:00:00", "2026-10-08T18:00:00-07:00", False),
     "Timed observations require UTC offsets"),
    (EventDraft("Practice", "2026-10-08T17:00:00-07:00", "2026-10-08T18:00:00", False),
     "Timed observations require UTC offsets"),
    (EventDraft("Practice", "2026-10-08", "2026-10-08", True),
     "Invalid event interval"),
    (EventDraft("Practice", "2026-10-09", "2026-10-08", True),
     "Invalid event interval"),
    (EventDraft("Practice", "2026-10-08T18:00:00-07:00",
      "2026-10-08T18:00:00-07:00", False), "Invalid event interval"),
    (EventDraft("Practice", "2026-10-08T19:00:00-07:00",
      "2026-10-08T18:00:00-07:00", False), "Invalid event interval"),
    (EventDraft("Practice", "0001-01-01T00:00:00+01:00",
      "0001-01-01T01:00:00+01:00", False), "Invalid timed observation interval"),
    (EventDraft("Practice", "9999-12-31T22:00:00-02:00",
      "9999-12-31T23:00:00-02:00", False), "Invalid timed observation interval"),
])
def test_observation_window_exact_validation_errors(item, expected):
    with pytest.raises(CalendarObservationError) as exc:
        observation_window(item, local_zone=ZONE)
    assert str(exc.value) == expected


@pytest.mark.parametrize(("calendar_ids", "expected"), [
    (["sensor.illegal"], "Invalid observation calendar"),
    ([["calendar.unhashable"]], "Invalid observation calendar"),
])
async def test_rejected_calendar_scope_error_is_precise(calendar_ids, expected):
    fake = hass(None)
    with pytest.raises(CalendarObservationError) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=calendar_ids,
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == expected
    fake.auth.async_get_user.assert_not_awaited()


@pytest.mark.parametrize(("fake_response", "expected"), [
    (None, "Calendar observation is incomplete"),
    ({"calendar.work": {"events": "bad-provider-data"}},
     "Calendar observation is incomplete"),
])
async def test_calendar_provider_incomplete_response_message(fake_response, expected):
    fake = hass(fake_response)
    with pytest.raises(CalendarObservationError) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == expected


async def test_missing_calendar_component_and_entity_exact_error_contract():
    fake = hass({"calendar.work": {"events": []}})
    fake.data.pop(DATA_COMPONENT)
    with pytest.raises(CalendarObservationError) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == "Calendar observation is unavailable"

    fake = hass({"calendar.work": {"events": []}})
    with pytest.raises(CalendarObservationError) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work", "calendar.missing"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == "Calendar observation is incomplete"
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


@pytest.mark.parametrize("missing", ["context", "user", "calendar_permission"])
async def test_calendar_authorization_denials_include_expected_metadata(missing):
    fake = hass({"calendar.work": {"events": [existing()]}})
    context = Context(user_id="reviewer")
    if missing == "context":
        context = Context()
    elif missing == "user":
        fake.auth.async_get_user.return_value = None
    elif missing == "calendar_permission":
        fake.user.permissions.check_entity.return_value = False
    with pytest.raises(Unauthorized) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=context,
        )
    denied = exc.value
    assert denied.context is context
    assert denied.permission == POLICY_READ
    assert denied.user_id == context.user_id
    assert denied.entity_id == (
        "calendar.work" if missing == "calendar_permission" else None
    )
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


def test_all_day_window_utc_underflow_message_is_exact():
    fixed_zone = timezone(timedelta(hours=1))
    with pytest.raises(CalendarObservationError) as exc:
        observation_window(
            EventDraft("Year one", "0001-01-01", "0001-01-02", True),
            local_zone=fixed_zone,
        )
    assert str(exc.value) == "Invalid event interval"


async def test_classifier_overflow_preserves_exact_boundary_message():
    fake = hass({"calendar.work": {"events": [
        {"summary": "Year one", "start": "0001-01-01", "end": "0001-01-02"},
    ]}})
    with pytest.raises(CalendarObservationError) as exc:
        await async_classify_conflicts(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=timezone(timedelta(hours=1)), context=READ_CONTEXT,
        )
    assert str(exc.value) == "Invalid calendar interval for classification"


async def test_classifier_rejects_bad_timed_point_with_exact_error(monkeypatch):
    """Exercise the classifier's defensive UTC conversion after observation."""
    from custom_components.daylight_calendar_import import calendar_observation
    from custom_components.daylight_calendar_import.calendar_match import CalendarCandidate

    unsafe = CalendarCandidate(
        "calendar.work", "Practice",
        "0001-01-01T00:00:00+01:00", "0001-01-01T00:00:00+01:00", False,
    )
    monkeypatch.setattr(
        calendar_observation, "async_observe_candidates",
        AsyncMock(return_value=(unsafe,)),
    )
    with pytest.raises(CalendarObservationError) as exc:
        await async_classify_conflicts(
            hass(None), draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == "Invalid timed calendar interval"


@pytest.mark.parametrize("all_day", [True, False])
def test_observation_range_limit_rejects_91_days_before_provider_work(all_day):
    from custom_components.daylight_calendar_import.calendar_observation import MAX_OBSERVATION_WINDOW
    assert MAX_OBSERVATION_WINDOW == timedelta(days=90)
    if all_day:
        too_long = EventDraft("Long", "2026-01-01", "2026-04-02", True)
    else:
        too_long = EventDraft("Long", "2026-01-01T12:00:00+00:00",
                              "2026-04-02T12:00:00+00:00", False)
    with pytest.raises(CalendarObservationError, match="exceeds 90 days"):
        observation_window(too_long, local_zone=ZONE)


async def test_observation_range_limit_allows_90_days():
    event = EventDraft("Long", "2026-01-01", "2026-04-01", True)
    fake = hass({"calendar.work": {"events": []}})
    assert await async_observe_candidates(
        fake, event, observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT
    ) == ()


async def test_observation_scope_limit_rejects_more_than_16_calendars_without_reads():
    ids = [f"calendar.room_{i}" for i in range(17)]
    fake = hass({calendar: {"events": []} for calendar in ids})
    with pytest.raises(CalendarObservationError, match="exceeds 16 calendars"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=ids,
            local_zone=ZONE, context=READ_CONTEXT,
        )
    for provider in fake.providers.values():
        provider.async_get_events.assert_not_awaited()


async def test_provider_response_over_500_events_fails_explicitly_without_truncation():
    raw_events = [existing() for _ in range(501)]
    fake = hass({"calendar.work": {"events": raw_events}})
    with pytest.raises(CalendarObservationError, match="exceeds 500 events"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


async def test_cumulative_event_limit_checks_across_selected_calendars():
    fake = hass({
        "calendar.one": {"events": [existing() for _ in range(260)]},
        "calendar.two": {"events": [existing() for _ in range(241)]},
    })
    with pytest.raises(CalendarObservationError, match="exceeds 500 events"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.one", "calendar.two"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    fake.providers["calendar.one"].async_get_events.assert_awaited_once()
    fake.providers["calendar.two"].async_get_events.assert_awaited_once()


async def test_exactly_500_observed_events_are_returned_without_truncation():
    fake = hass({"calendar.work": {"events": [existing() for _ in range(500)]}})
    matches = await async_classify_conflicts(
        fake, draft(), observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT,
    )
    assert len(matches) == 500
    assert all(match.kind == "exact_duplicate" for match in matches)


async def test_unbounded_provider_title_is_an_explicit_incomplete_observation():
    fake = hass({"calendar.work": {"events": [
        existing(summary="x" * 513)
    ]}})
    with pytest.raises(CalendarObservationError, match="title exceeds 512 characters"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


@pytest.mark.parametrize("position", ["first", "second"])
async def test_unavailable_calendar_entity_fails_before_any_provider_read(position):
    """An HA entity marked unavailable must not act like an empty calendar."""
    fake = hass({
        "calendar.family": {"events": []},
        "calendar.work": {"events": [existing()]},
    })
    target = "calendar.family" if position == "first" else "calendar.work"
    fake.providers[target].available = False
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.family", "calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    fake.providers["calendar.family"].async_get_events.assert_not_awaited()
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


async def test_available_calendar_entity_remains_observable():
    fake = hass({"calendar.family": {"events": []}})
    fake.providers["calendar.family"].available = True
    result = await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.family"],
        local_zone=ZONE, context=READ_CONTEXT,
    )
    assert result == ()
    fake.providers["calendar.family"].async_get_events.assert_awaited_once()


async def test_calendar_becoming_unavailable_during_its_own_read_fails_closed():
    fake = hass({"calendar.work": {"events": []}})
    provider = fake.providers["calendar.work"]

    async def read_then_disconnect(_hass, _start, _end):
        provider.available = False
        return []  # A stale/cached empty agenda must not mean no conflicts.

    provider.available = True
    provider.async_get_events.side_effect = read_then_disconnect
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    provider.async_get_events.assert_awaited_once()


async def test_later_calendar_unavailable_during_first_read_is_never_queried():
    fake = hass({
        "calendar.first": {"events": []},
        "calendar.second": {"events": []},
    })
    first, second = fake.providers["calendar.first"], fake.providers["calendar.second"]

    async def disconnect_later_calendar(_hass, _start, _end):
        second.available = False
        return []

    first.async_get_events.side_effect = disconnect_later_calendar
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(),
            observed_calendars=["calendar.first", "calendar.second"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    first.async_get_events.assert_awaited_once()
    second.async_get_events.assert_not_awaited()


async def test_earlier_calendar_unavailable_during_later_read_invalidates_result():
    fake = hass({
        "calendar.first": {"events": []},
        "calendar.second": {"events": []},
    })
    first, second = fake.providers["calendar.first"], fake.providers["calendar.second"]

    async def disconnect_earlier_calendar(_hass, _start, _end):
        first.available = False
        return []

    second.async_get_events.side_effect = disconnect_earlier_calendar
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(),
            observed_calendars=["calendar.first", "calendar.second"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    first.async_get_events.assert_awaited_once()
    second.async_get_events.assert_awaited_once()


async def test_calendar_entity_replaced_during_read_invalidates_cached_response():
    fake = hass({"calendar.work": {"events": []}})
    provider = fake.providers["calendar.work"]

    async def replace_entity(_hass, _start, _end):
        fake.providers["calendar.work"] = SimpleNamespace(
            available=True, async_get_events=AsyncMock(return_value=[]),
        )
        return []

    provider.async_get_events.side_effect = replace_entity
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


async def test_calendar_component_replaced_during_read_invalidates_result():
    fake = hass({"calendar.work": {"events": []}})
    provider = fake.providers["calendar.work"]

    async def replace_component(_hass, _start, _end):
        fake.data[DATA_COMPONENT] = SimpleNamespace(get_entity=Mock(return_value=provider))
        return []

    provider.async_get_events.side_effect = replace_component
    with pytest.raises(CalendarObservationError, match="^Calendar observation is incomplete$"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


async def test_provider_failure_does_not_expose_internal_error_text():
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].async_get_events.side_effect = RuntimeError(
        "private-provider-token-and-connection-info",
    )
    with pytest.raises(CalendarObservationError) as exc:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(exc.value) == "Calendar observation is incomplete"
    assert isinstance(exc.value.__cause__, RuntimeError)


async def test_observation_cancellation_propagates_without_false_incomplete_result():
    import asyncio
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].async_get_events.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )


def test_exact_ninety_day_timed_window_and_next_second_boundary():
    """A real UTC 90-day duration is admitted; 90 days plus one second is not."""
    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    end = start + timedelta(days=90)
    valid = EventDraft("Long event", start.isoformat(), end.isoformat(), False)
    window = observation_window(valid, local_zone=ZONE)
    assert window[1].astimezone(timezone.utc) - window[0].astimezone(timezone.utc) == timedelta(days=90)

    invalid = EventDraft(
        "Long event", start.isoformat(), (end + timedelta(seconds=1)).isoformat(), False
    )
    with pytest.raises(CalendarObservationError) as error:
        observation_window(invalid, local_zone=ZONE)
    assert str(error.value) == "Calendar observation interval exceeds 90 days"


async def test_exact_sixteen_calendar_boundary_and_seventeen_rejection_message():
    ids = [f"calendar.room_{number}" for number in range(17)]
    fake = hass({identifier: {"events": []} for identifier in ids})
    observed = await async_observe_candidates(
        fake, draft(), observed_calendars=ids[:16], local_zone=ZONE, context=READ_CONTEXT,
    )
    assert observed == ()
    for identifier in ids[:16]:
        fake.providers[identifier].async_get_events.assert_awaited_once()
    fake.providers[ids[-1]].async_get_events.assert_not_awaited()

    with pytest.raises(CalendarObservationError) as error:
        await async_observe_candidates(
            fake, draft(), observed_calendars=ids, local_zone=ZONE, context=READ_CONTEXT,
        )
    assert str(error.value) == "Calendar observation exceeds 16 calendars"


def test_calendar_title_limit_exact_boundary_preserves_title_and_failure_message():
    precise = "T" * 512
    item = existing(summary=precise)
    candidate = _candidate("calendar.work", item)
    assert candidate.title == precise
    with pytest.raises(CalendarObservationError) as error:
        _candidate("calendar.work", existing(summary=precise + "!"))
    assert str(error.value) == "Calendar observation title exceeds 512 characters"


async def test_calendar_observation_count_overflow_preserves_exact_public_message():
    fake = hass({"calendar.work": {"events": [existing() for _ in range(501)]}})
    with pytest.raises(CalendarObservationError) as error:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE,
            context=READ_CONTEXT,
        )
    assert str(error.value) == "Calendar observation exceeds 500 events"


async def test_unavailable_provider_exact_message_and_no_false_empty_results():
    fake = hass({"calendar.work": {"events": []}})
    fake.providers["calendar.work"].available = False
    with pytest.raises(CalendarObservationError) as error:
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.work"], local_zone=ZONE,
            context=READ_CONTEXT,
        )
    assert str(error.value) == "Calendar observation is incomplete"
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


@pytest.mark.parametrize("context", [None, Context(user_id=None)])
async def test_trusted_internal_observation_preserves_automations_without_user(context):
    fake = hass({"calendar.work": {"events": [existing()]}})
    result = await async_classify_conflicts(
        fake, draft(), observed_calendars=["calendar.work"],
        local_zone=ZONE, context=context, trusted_internal=True,
    )
    assert len(result) == 1
    assert result[0].kind == "exact_duplicate"
    fake.auth.async_get_user.assert_not_awaited()
    fake.user.permissions.check_entity.assert_not_called()


async def test_trusted_internal_flag_never_bypasses_authenticated_read_permissions():
    fake = hass({"calendar.work": {"events": []}})
    fake.user.permissions.check_entity.return_value = False
    with pytest.raises(Unauthorized):
        await async_classify_conflicts(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT, trusted_internal=True,
        )


@pytest.mark.parametrize("all_day", [False, True])
async def test_approval_start_probe_supports_long_events_and_full_exact_match(all_day):
    from dataclasses import replace
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    original = draft(all_day=all_day)
    long_end = "2027-06-30" if all_day else "2027-06-30T18:30:00-07:00"
    extended = replace(original, end=long_end)
    start, end = _approval_start_window(extended, local_zone=ZONE)
    assert start.tzinfo == timezone.utc
    assert end.tzinfo == timezone.utc
    assert end > start
    assert end - start == (
        timedelta(days=1) if all_day else timedelta(minutes=1)
    )
    fake = hass({"calendar.work": {"events": [{
        "summary": extended.title, "start": extended.start, "end": extended.end,
    }]}})
    matches = await async_classify_conflicts(
        fake, extended, observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT, approval_start_only=True,
    )
    assert [m.kind for m in matches] == ["exact_duplicate"]
    fake.providers["calendar.work"].async_get_events.assert_awaited_once_with(
        fake, start, end,
    )


@pytest.mark.parametrize("all_day", [False, True])
def test_short_approval_probe_preserves_short_interval(all_day):
    from dataclasses import replace
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    original = draft(all_day=all_day)
    event = replace(original, end=(
        "2026-11-01" if all_day else "2026-10-08T17:30:30-07:00"
    ))
    start, end = _approval_start_window(event, local_zone=ZONE)
    if all_day:
        assert end - start == timedelta(days=1)
    else:
        assert end - start == timedelta(seconds=30)


@pytest.mark.parametrize("all_day", [False, True])
async def test_approval_probe_is_minimal_even_for_short_multiday_events(all_day):
    from dataclasses import replace
    original = draft(all_day=all_day)
    event = replace(original, end=(
        "2026-11-07" if all_day else "2026-10-11T18:30:00-07:00"
    ))
    fake = hass({"calendar.work": {"events": [existing()]}})
    # A dense provider rejects multi-day queries. Approval reads only the
    # first calendar day or minute while classifying against the full draft.
    async def provider_events(_hass, start, end):
        bound = timedelta(days=1, hours=1) if all_day else timedelta(minutes=1)
        if end - start > bound:
            return [SimpleNamespace(**existing()) for _ in range(501)]
        return [SimpleNamespace(summary=event.title, start=event.start, end=event.end)]
    fake.providers["calendar.work"].async_get_events.side_effect = provider_events
    matches = await async_classify_conflicts(
        fake, event, observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT, approval_start_only=True,
    )
    assert [m.kind for m in matches] == ["exact_duplicate"]


def test_approval_probe_crosses_fall_dst_fold_by_elapsed_minute():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    folded = EventDraft(
        "DST meeting", "2026-11-01T01:59:30-07:00",
        "2026-11-01T01:15:00-08:00", False,
    )
    start, end = _approval_start_window(folded, local_zone=ZONE)
    assert end - start == timedelta(minutes=1)
    assert start == datetime.fromisoformat(folded.start).astimezone(timezone.utc)


@pytest.mark.parametrize(("start", "end"), [
    ("9999-12-31T23:59:30+14:00", "9999-12-31T10:01:00+00:00"),
    ("0001-01-01T00:00:30-12:00", "0001-01-01T13:05:00+00:00"),
])
async def test_approval_probe_year_boundary_different_offsets_preserves_exact_match(
    start, end,
):
    """Use direct UTC bounds even when zone-local conversion would overflow."""
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    original = EventDraft("Practice", start, end, False)
    zone = ZoneInfo("Pacific/Kiritimati")
    begin, bound = _approval_start_window(original, local_zone=zone)
    assert begin.tzinfo is timezone.utc
    assert bound.tzinfo is timezone.utc
    assert bound - begin == timedelta(minutes=1)
    fake = hass({"calendar.work": {"events": [{
        "summary": original.title, "start": original.start, "end": original.end,
    }]}})
    matches = await async_classify_conflicts(
        fake, original, observed_calendars=["calendar.work"],
        local_zone=zone, context=READ_CONTEXT, approval_start_only=True,
    )
    assert [match.kind for match in matches] == ["exact_duplicate"]
    fake.providers["calendar.work"].async_get_events.assert_awaited_once_with(
        fake, begin, bound,
    )


def test_approval_probe_unrepresentable_utc_instant_has_classified_failure():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    draft_outside_utc = EventDraft(
        "Out of bounds", "9999-12-31T23:59:00-12:00",
        "9999-12-31T23:59:30-12:00", False,
    )
    with pytest.raises(CalendarObservationError, match="Invalid timed observation interval"):
        _approval_start_window(draft_outside_utc, local_zone=ZONE)


@pytest.mark.parametrize("start,end", [
    ("2026-10-08T17:30:00-07:00", "2026-10-08T17:29:00-07:00"),
    ("2026-10-08T17:30:00", "2026-10-08T18:30:00"),
])
def test_approval_probe_rejects_invalid_timed_interval(start, end):
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    with pytest.raises(CalendarObservationError):
        _approval_start_window(EventDraft("Practice", start, end, False), local_zone=ZONE)


def test_approval_probe_rejects_invalid_all_day_interval():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    with pytest.raises(CalendarObservationError):
        _approval_start_window(
            EventDraft("Practice", "2026-11-01", "2026-11-01", True),
            local_zone=ZONE,
        )


async def test_approval_does_not_use_regular_review_window_limit():
    long = EventDraft(
        "Practice", "2026-10-08T17:30:00-07:00",
        "2027-10-08T17:30:00-07:00", False,
    )
    fake = hass({"calendar.work": {"events": [
        {"summary": long.title, "start": long.start, "end": long.end},
    ]}})
    with pytest.raises(CalendarObservationError, match="exceeds 90 days"):
        await async_classify_conflicts(
            fake, long, observed_calendars=["calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    matches = await async_classify_conflicts(
        fake, long, observed_calendars=["calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT, approval_start_only=True,
    )
    assert [m.kind for m in matches] == ["exact_duplicate"]


def test_all_day_approval_probe_spans_fall_dst_day_in_utc():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    event = EventDraft("Practice", "2026-11-01", "2026-12-31", True)
    start, end = _approval_start_window(event, local_zone=ZONE)
    assert end - start == timedelta(hours=25)
    assert start.tzinfo is timezone.utc
    assert end.tzinfo is timezone.utc


def test_approval_probe_handles_unparseable_timed_input():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    bad = EventDraft(
        "Malformed", "not-a-timestamp", "2026-10-08T18:30:00-07:00", False,
    )
    with pytest.raises(CalendarObservationError, match="Invalid timed observation interval"):
        _approval_start_window(bad, local_zone=ZONE)


def test_approval_probe_skipped_local_calendar_day_is_not_an_empty_query():
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )
    # Pacific/Apia skipped December 30, 2011 entirely when crossing the
    # international date line. Adjacent date midnights can map to one instant.
    skipped = EventDraft("Holiday", "2011-12-30", "2011-12-31", True)
    with pytest.raises(CalendarObservationError, match="^Invalid event interval$"):
        _approval_start_window(skipped, local_zone=ZoneInfo("Pacific/Apia"))


@pytest.mark.parametrize(("event", "message"), [
    (
        EventDraft("Practice", "2026-11-01", "2026-11-01", True),
        "Invalid all-day observation interval",
    ),
    (
        EventDraft("Practice", "2026-11-02", "2026-11-01", True),
        "Invalid all-day observation interval",
    ),
    (
        EventDraft("Practice", "not-a-timestamp", "2026-10-08T18:30:00-07:00", False),
        "Invalid timed observation interval",
    ),
    (
        EventDraft("Practice", "2026-10-08T17:30:00-07:00",
                   "2026-10-08T17:30:00-07:00", False),
        "Invalid event interval",
    ),
    (
        EventDraft("Practice", "2026-10-08T17:30:00-07:00",
                   "2026-10-08T17:29:00-07:00", False),
        "Invalid event interval",
    ),
    (
        # The first instant is earlier than Python's minimum UTC datetime.
        EventDraft("Practice", "0001-01-01T00:00:00+14:00",
                   "0001-01-01T01:00:00+14:00", False),
        "Invalid timed observation interval",
    ),
    (
        # The start is representable in UTC, but the end is not.
        EventDraft("Practice", "9999-12-31T20:00:00+00:00",
                   "9999-12-31T23:00:00-12:00", False),
        "Invalid timed observation interval",
    ),
])
def test_approval_probe_invalid_bounds_report_precise_safe_errors(event, message):
    """Invalid approval probes must not be mistaken for an empty observation."""
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )

    with pytest.raises(CalendarObservationError) as caught:
        _approval_start_window(event, local_zone=ZONE)
    assert str(caught.value) == message


@pytest.mark.parametrize(("start", "end"), [
    ("2026-10-08T17:30:00", "2026-10-08T18:30:00-07:00"),
    ("2026-10-08T17:30:00-07:00", "2026-10-08T18:30:00"),
])
def test_approval_probe_rejects_one_missing_offset_without_provider_access(start, end):
    from custom_components.daylight_calendar_import.calendar_observation import (
        _approval_start_window,
    )

    event = EventDraft("Practice", start, end, False)
    with pytest.raises(CalendarObservationError) as caught:
        _approval_start_window(event, local_zone=ZONE)
    assert str(caught.value) == "Timed observations require UTC offsets"


async def test_conflict_read_does_not_default_to_trusted_internal():
    """Omitting the internal-only flag must never grant anonymous calendar access."""
    fake = hass({"calendar.work": {"events": [existing()]}})
    with pytest.raises(Unauthorized):
        await async_classify_conflicts(
            fake, draft(), observed_calendars=["calendar.work"],
            local_zone=ZONE, context=None,
        )
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


async def test_hung_provider_is_cancelled_at_observation_deadline(monkeypatch):
    """A mandatory advisory check cannot wait forever or leave provider work alive."""
    from custom_components.daylight_calendar_import import calendar_observation

    monkeypatch.setattr(calendar_observation, "MAX_OBSERVATION_SECONDS", 0.01)
    fake = hass({"calendar.family": [], "calendar.work": []})
    cancelled = asyncio.Event()

    async def never_settles(*args):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    fake.providers["calendar.family"].async_get_events.side_effect = never_settles
    with pytest.raises(CalendarObservationError, match="Calendar observation timed out"):
        await async_observe_candidates(
            fake, draft(), observed_calendars=["calendar.family", "calendar.work"],
            local_zone=ZONE, context=READ_CONTEXT,
        )
    assert cancelled.is_set()
    fake.providers["calendar.work"].async_get_events.assert_not_awaited()


async def test_provider_timeouts_share_one_fifteen_second_observation_budget(monkeypatch):
    """Selecting more calendars cannot multiply the maximum waiting budget."""
    from custom_components.daylight_calendar_import import calendar_observation

    assert calendar_observation.MAX_OBSERVATION_SECONDS == 15
    timeout_at = asyncio.timeout_at
    deadlines = []

    def record_deadline(deadline):
        deadlines.append(deadline)
        return timeout_at(deadline)

    monkeypatch.setattr(asyncio, "timeout_at", record_deadline)
    fake = hass({"calendar.family": [], "calendar.work": []})
    before = asyncio.get_running_loop().time()
    assert await async_observe_candidates(
        fake, draft(), observed_calendars=["calendar.family", "calendar.work"],
        local_zone=ZONE, context=READ_CONTEXT,
    ) == ()
    after = asyncio.get_running_loop().time()
    assert len(deadlines) == 2
    assert deadlines[0] == deadlines[1]
    assert before + 15 <= deadlines[0] <= after + 15
