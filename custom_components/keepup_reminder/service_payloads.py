"""Small, transport-independent response builders for KeepUp services."""

from __future__ import annotations

from typing import Any


def reminders_result(
    reminders: list[dict[str, Any]] | None,
    filters: dict[str, Any],
    action_id: str,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    """Represent an empty successful result separately from a failed fetch."""
    result: dict[str, Any] = {
        "success": error is None,
        "filters": filters,
        "action_id": action_id,
    }
    if error is not None:
        result["error"] = error
    else:
        result["reminders"] = reminders or []
    return result
