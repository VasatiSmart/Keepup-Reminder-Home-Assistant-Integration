"""Pure time-window and stable ordering helpers for calendar events."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo


def event_overlaps_window(start, end, window_start, window_end) -> bool:
    """Return whether an event overlaps a half-open query interval."""
    return end > window_start and start < window_end



def normalize_calendar_start(value, timezone_name: str) -> datetime:
    """Normalize CalendarEntity ``dtstart`` including all-day dates."""
    local_zone = ZoneInfo(timezone_name or "UTC")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=local_zone)
    if isinstance(value, str):
        if len(value) == 10:
            try:
                return datetime.combine(date.fromisoformat(value), time.min, tzinfo=local_zone)
            except ValueError:
                pass
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed
    raise ValueError("Calendar event dtstart must be a date or datetime")


def reject_unsupported_recurrence_scope(recurrence_id=None, recurrence_range=None) -> None:
    """Reject occurrence/range edits until the backend supports recurrence exceptions."""
    if recurrence_id is not None or recurrence_range is not None:
        raise ValueError(
            "Occurrence-specific recurring reminder edits are not supported; "
            "the series was not changed."
        )


def sort_calendar_events(events: Iterable[Any]) -> list[Any]:
    """Sort calendar events by start, end, then stable UID."""
    return sorted(
        events,
        key=lambda event: (
            event.start,
            event.end,
            str(getattr(event, "uid", "") or ""),
        ),
    )
