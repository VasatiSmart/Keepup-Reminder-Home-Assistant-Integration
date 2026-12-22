"""Translate backend reminder events into public Home Assistant events."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time


async def run_deduplicated_action(
    cache,
    locks,
    reminder_id: str | int,
    action: str,
    payload: dict,
    operation,
    *,
    now: float | None = None,
    window_seconds: float = 3.0,
) -> bool:
    """Serialize matching actions and deduplicate only the latest successful payload."""
    scope = f"{reminder_id}:{action}"
    request_key = action_dedupe_key(reminder_id, action, payload)
    lock = locks.setdefault(scope, asyncio.Lock())
    async with lock:
        timestamp = time.time() if now is None else now
        previous = cache.get(scope)
        if (
            isinstance(previous, dict)
            and previous.get("key") == request_key
            and timestamp - previous.get("at", 0) < window_seconds
        ):
            return True

        await operation()
        cache[scope] = {
            "key": request_key,
            "at": time.time() if now is None else now,
        }
        return False


def action_dedupe_key(reminder_id: str | int, action: str, payload: dict) -> str:
    """Build a stable idempotency key that distinguishes different edits."""
    canonical_payload = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    return f"action:{reminder_id}:{action}:{digest}"


def event_dedupe_key(queue_id: str | int | None) -> str | None:
    """Deduplicate only redelivery of the same queued event."""
    if queue_id is None:
        return None
    return f"queue:{queue_id}"


def public_event_type(backend_event_type: str, status: str | None) -> str:
    """Route by the event that occurred instead of a reminder state label.

    Older update payloads labeled every open reminder as ``due``. Routing from
    that label turned ordinary edits into due notifications.
    """
    if status == "completed":
        return "keepup_reminder_reminder_completed"

    event_types = {
        "keepup_backend_reminder_due": "keepup_reminder_reminder_due",
        "keepup_backend_reminder_followup": "keepup_reminder_reminder_followup",
        "keepup_backend_reminder_updated": "keepup_reminder_reminder_updated",
    }
    return event_types.get(backend_event_type, "keepup_reminder_reminder_updated")
