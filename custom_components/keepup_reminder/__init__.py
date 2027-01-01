# =============================================================================
# KEEPUP REMINDER HOME ASSISTANT INTEGRATION - MAIN SETUP
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Sets up the KeepUp Reminder integration for Home Assistant
# - Manages configuration entry setup and teardown
# - Establishes event polling from the KeepUp backend add-on
# - Registers services for managing reminders (complete, postpone, update, etc.)
# - Handles conversion of backend events to Home Assistant events/automations
# 
# KEY COMPONENTS:
# - async_setup_entry: Initializes the integration with a config entry
# - Event polling: Continuously fetches events from the KeepUp backend
# - Event listeners: Converts backend events into Home Assistant events
# - Service handlers: Manage_reminder, get_reminders, add_reminder_natural, etc.
# - Platform setup: Configures calendar, sensor, todo, and button entities
#
# ARCHITECTURE:
# The KeepUp Reminder backend (add-on) and Home Assistant integration work together:
# 1. Backend generates events (due, followup, updated reminders)
# 2. Integration polls /events endpoint for queued events
# 3. Events are converted to Home Assistant event bus events
# 4. Blueprints/automations listen for these events and take actions
# 5. Services allow automations to call backend endpoints (complete, postpone, etc.)
# =============================================================================

import logging
import asyncio
import json
import time
import aiohttp  # type: ignore
import voluptuous as vol  # type: ignore
import homeassistant.helpers.config_validation as cv  # type: ignore
from homeassistant.core import HomeAssistant, SupportsResponse  # type: ignore
from homeassistant.config_entries import ConfigEntry  # type: ignore
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError  # type: ignore
from homeassistant.helpers.typing import ConfigType  # type: ignore
from homeassistant.const import Platform  # type: ignore
from homeassistant.core import callback  # type: ignore
from homeassistant.helpers.event import async_track_time_interval  # type: ignore
from datetime import timedelta
from .helpers import (
    fetch_people_and_tags,
    format_datetime_in_timezone,
    get_entry_poll_interval,
    get_entry_url,
    async_prepare_ingress_session,
    async_check_backend,
    async_validate_ingress_session,
    close_api_session,
    get_api_session as async_get_clientsession,
    normalize_backend_datetime_iso,
    normalize_api_url,
    resolve_entity_references,
)
from .event_routing import event_dedupe_key, public_event_type, run_deduplicated_action
from .service_payloads import reminders_result

_LOGGER = logging.getLogger(__name__)

DOMAIN = "keepup_reminder"
# Use platform name strings; Platform.TODO can be invalid in some HA versions and
# causes setup to raise, which prevents the config flow from completing.
PLATFORMS = ["calendar", "sensor", "todo", "button"]
FOLLOWUP_TTL_SECONDS = 180  # Keep pending follow-up prompts short-lived.


def _prune_recent_cache(cache, max_age_seconds: int = 300, max_entries: int = 1000):
    """Keep dedupe caches bounded in both time and size."""
    import time
    now = time.time()
    def last_seen(value):
        if isinstance(value, dict):
            return value.get("at", 0)
        return value

    stale_keys = [
        key for key, value in cache.items()
        if (now - last_seen(value)) > max_age_seconds
    ]
    for key in stale_keys:
        cache.pop(key, None)
    if len(cache) > max_entries:
        oldest = sorted(cache.items(), key=lambda item: last_seen(item[1]))[: len(cache) - max_entries]
        for key, _ in oldest:
            cache.pop(key, None)

async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up via configuration.yaml (not used, use config flow)."""
    return True

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up KeepUp Reminder from a config entry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    active_entry_id = domain_data.get("active_entry_id")
    if active_entry_id not in (None, entry.entry_id):
        _LOGGER.error(
            "[async_setup_entry] KeepUp supports one integration entry; "
            "entry %s is already active, so %s will not be loaded",
            active_entry_id,
            entry.entry_id,
        )
        return False
    # Validate configured backend URL early and provide clear errors
    configured_url = get_entry_url(entry)
    if not configured_url:
        _LOGGER.error("[async_setup_entry] No backend 'url' configured for KeepUp Reminder integration. "
                      "Set the integration's backend URL to the add-on ingress path (e.g. '/api/hassio_ingress/...') "
                      "or to an absolute URL (e.g. 'http://host:11446') for standalone Docker.")
        return False
    if not (configured_url.startswith('/') or configured_url.startswith('http://') or configured_url.startswith('https://')):
        _LOGGER.error("[async_setup_entry] Invalid backend 'url' configured ('%s'). "
                      "It must be an ingress path starting with '/' or an absolute http(s) URL.", configured_url)
        return False
    try:
        await async_prepare_ingress_session(hass, configured_url)
        await async_check_backend(hass, configured_url)
    except RuntimeError as err:
        raise ConfigEntryNotReady(str(err)) from err
    # Forward to configured platforms. Wrap in try/except to log setup failures
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception as e:
        _LOGGER.error("[async_setup_entry] Failed to forward entry setups: %s", e, exc_info=True)
        return False

    # Remove periodic notification clearing and active_notifications tracking
    # Only event-driven notification logic remains

    async def handle_reminder_event(event):
        """Handle both due and updated events for reminders."""
        data = event.data
        reminder_id = data.get("id")
        title = data.get("title", "Reminder")
        description = data.get("description", "")
        due_date = data.get("due_date")
        priority = data.get("priority", "normal")
        status = data.get("status", "due")
        # device_id = None  # No longer used here
        notification_tag = f"keepup_reminder_{reminder_id}"

        # Instead of sending or clearing notifications, just fire events with all relevant data
        # The blueprint/automation will handle all notification logic
        # Route from the backend event that actually occurred. Reminder status
        # describes state and must not turn an ordinary update into a due event.
        event_type = public_event_type(event.event_type, status)

        hass.bus.async_fire(event_type, {
            "id": reminder_id,
            "title": title,
            "description": description,
            "due_date": due_date,
            "priority": priority,
            "status": status,
            # Add any other fields needed by the blueprint
            **{k: v for k, v in data.items() if k not in ["id", "title", "description", "due_date", "priority", "status"]}
        })
        _LOGGER.info(f"Fired event {event_type} for reminder {reminder_id}")

    # Register event listeners for backend events from the ADDON
    event_listeners = [
        hass.bus.async_listen('keepup_backend_reminder_due', handle_reminder_event),
        hass.bus.async_listen('keepup_backend_reminder_updated', handle_reminder_event),
        hass.bus.async_listen('keepup_backend_reminder_followup', handle_reminder_event),
    ]
    # Determine poll interval (seconds) from entry options or data; default 2 seconds
    poll_seconds = get_entry_poll_interval(entry)

    # Start a poller to fetch queued events from the backend add-on (ingress)
    poll_interval = timedelta(seconds=poll_seconds)

    async def poll_backend_events(now):
        api_url = get_entry_url(entry)
        if not api_url:
            return
        events_url = await normalize_api_url(api_url, '/events', hass)
        events_ack_url = await normalize_api_url(api_url, '/events/ack', hass)
        # Prepare recent events cache for simple deduplication
        recent = hass.data.setdefault(DOMAIN, {}).setdefault('recent_events', {})
        try:
            session = async_get_clientsession(hass)
            async with session.get(
                events_url,
                params={"consume": "false"},
                timeout=10,
            ) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    evs = payload.get('events', []) if isinstance(payload, dict) else []
                    acknowledged_ids = []
                    import time
                    _prune_recent_cache(recent)
                    for ev in evs:
                        queue_id = ev.get("id")
                        ev_type = ev.get('type')
                        ev_data = ev.get('data', {})
                        # Deduplicate retries by the unique queue-entry ID, not
                        # reminder identity: separate updates may arrive close together.
                        key = event_dedupe_key(queue_id)
                        now_ts = time.time()
                        fired = False
                        if key:
                            last = recent.get(key)
                            # If seen within last 5 seconds, skip firing
                            if last and (now_ts - last) < 5:
                                _LOGGER.debug("[event_poller] Skipping duplicate event %s", key)
                                fired = True
                            else:
                                recent[key] = now_ts
                        if ev_type and not fired:
                            hass.bus.async_fire(ev_type, ev_data)
                            _LOGGER.debug(f"[event_poller] Fired event {ev_type}")
                        if queue_id:
                            acknowledged_ids.append(queue_id)
                    if acknowledged_ids:
                        async with session.post(
                            events_ack_url,
                            json={"ids": acknowledged_ids},
                            timeout=10,
                        ) as ack_resp:
                            if ack_resp.status != 200:
                                _LOGGER.debug(
                                    "[event_poller] Event acknowledgement returned %s",
                                    ack_resp.status,
                                )
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError) as e:
            _LOGGER.debug(f"[event_poller] Error polling backend events: {e}")

    remover = async_track_time_interval(hass, poll_backend_events, poll_interval)
    hass.data[DOMAIN].setdefault(entry.entry_id, {})['event_poller'] = remover

    if configured_url.startswith("/api/hassio_ingress/"):
        async def keep_ingress_session_alive(_now):
            try:
                if await async_validate_ingress_session(hass):
                    _LOGGER.debug("Renewed KeepUp Home Assistant Ingress session")
            except Exception as err:
                _LOGGER.warning("Could not maintain KeepUp Home Assistant Ingress session: %s", err)

        ingress_session_remover = async_track_time_interval(
            hass,
            keep_ingress_session_alive,
            timedelta(seconds=50),
        )
        hass.data[DOMAIN].setdefault(entry.entry_id, {})['ingress_session_validator'] = ingress_session_remover
    # Do NOT listen for the same events that are fired below, to avoid recursion.

    # Register the manage_reminder service for actionable notification buttons
    async def handle_manage_reminder(call):
        """Handle complete, postpone, and update actions from notification buttons or service calls."""
        reminder_id = call.data.get("id")
        action = call.data.get("action", "complete")
        postpone_hours = call.data.get("postpone_hours")
        if action == "postpone" and postpone_hours is None:
            postpone_hours = 1

        backend_url = get_entry_url(entry)
        if not backend_url:
            raise HomeAssistantError("No backend URL configured in integration entry")

        _LOGGER.debug(f"[manage_reminder] Action: {action}, Reminder ID: {reminder_id}, Backend URL: {backend_url}")

        # Validate inputs
        if not reminder_id:
            raise HomeAssistantError("No reminder ID provided")
        if not action:
            raise HomeAssistantError("No action provided")
        if action == "postpone" and not postpone_hours:
            raise HomeAssistantError("Postpone action requires postpone_hours")

        try:
            timeout = aiohttp.ClientTimeout(total=30, connect=10)
            session = async_get_clientsession(hass)
            domain_data = hass.data.setdefault(DOMAIN, {})
            recent_actions = domain_data.setdefault("recent_manage_actions", {})
            action_locks = domain_data.setdefault("manage_action_locks", {})
            _prune_recent_cache(recent_actions, max_age_seconds=60, max_entries=500)
            payload_fields = {
                "postpone_hours", "title", "description", "priority", "color",
                "due_date", "expected_due_date", "tag_ids", "person_ids", "message",
            }
            payload = {key: call.data[key] for key in payload_fields if key in call.data}

            async def perform_action():
                if action == "complete":
                    url = await normalize_api_url(backend_url, f"/reminders/{reminder_id}/complete", hass)
                    async with session.patch(
                        url,
                        params={"expected_due_date": payload["expected_due_date"]} if payload.get("expected_due_date") else None,
                        json=True,
                        timeout=timeout,
                    ) as resp:
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"Failed to complete reminder {reminder_id}: {resp.status} {text}")
                elif action == "postpone":
                    url = await normalize_api_url(backend_url, f"/reminders/{reminder_id}/postpone", hass)
                    postpone_payload = int(postpone_hours) if postpone_hours is not None else None
                    async with session.patch(url, json=postpone_payload, timeout=timeout) as resp:
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"Failed to postpone reminder {reminder_id}: {resp.status} {text}")
                elif action == "update":
                    update_fields = {
                        field: call.data[field]
                        for field in ["title", "description", "priority", "color", "due_date", "tag_ids", "person_ids"]
                        if field in call.data
                    }
                    url = await normalize_api_url(backend_url, f"/reminders/{reminder_id}", hass)
                    async with session.put(url, json=update_fields, timeout=timeout) as resp:
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"Failed to update reminder {reminder_id}: {resp.status} {text}")
                elif action == "followup":
                    url = await normalize_api_url(backend_url, f"/reminders/{reminder_id}/followup", hass)
                    message = call.data.get("message") if "message" in call.data else None
                    async with session.post(url, json=message, timeout=timeout) as resp:
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"Failed to trigger followup for reminder {reminder_id}: {resp.status} {text}")
                else:
                    raise ValueError(f"Unknown action for manage_reminder: {action}")

            deduplicated = await run_deduplicated_action(
                recent_actions,
                action_locks,
                reminder_id,
                action,
                payload,
                perform_action,
            )
        except Exception as exc:
            _LOGGER.error("Exception in handle_manage_reminder: %s", exc, exc_info=True)
            if isinstance(exc, HomeAssistantError):
                raise
            raise HomeAssistantError(f"KeepUp reminder action failed: {exc}") from exc
        result = {"success": True, "deduplicated": deduplicated}
        return result if call.return_response else None

    # Register the service
    hass.services.async_register(
        DOMAIN,
        "manage_reminder",
        handle_manage_reminder,
        supports_response=SupportsResponse.OPTIONAL,
    )

    # Register get_reminders service
    async def handle_get_reminders(call):
        api_url = get_entry_url(entry)
        action_id = call.data.get("action_id", "")
        if not api_url:
            result = reminders_result(None, {}, action_id, error="No backend URL configured")
        else:
            params = {}
            # Helper: join lists to comma-separated strings for person_ids/tag_ids
            def join_if_list(val):
                if isinstance(val, list):
                    return ','.join(str(v) for v in val)
                return str(val) if val is not None else ''
            # Accept all filters, pass as strings (backend is robust)
            for key in [
                'person_ids', 'tag_ids', 'priority', 'order_by', 'no_tags', 'no_people', 'no_due_date',
                'date_start', 'date_end', 'search', 'is_recurring', 'has_followup', 'color', 'limit', 'skip', 'action']:
                if key in call.data and call.data[key] not in (None, ''):
                    if key in ('person_ids', 'tag_ids'):
                        params[key] = join_if_list(call.data[key])
                    else:
                        params[key] = str(call.data[key])
            url = await normalize_api_url(api_url, '/reminders', hass)
            _LOGGER.debug(f"[get_reminders] Calling GET {url} with params: {params}")
            try:
                session = async_get_clientsession(hass)
                async with session.get(url, params=params) as resp:
                    _LOGGER.debug(f"[get_reminders] Response status: {resp.status}")
                    if resp.status == 200:
                        reminders = await resp.json()
                        _LOGGER.debug(f"[get_reminders] Retrieved {len(reminders)} reminders")
                        result = reminders_result(reminders, params, action_id)
                    else:
                        error_text = await resp.text()
                        error = f"HTTP {resp.status}: {error_text}"
                        _LOGGER.warning("[get_reminders] Backend request failed: %s", error)
                        result = reminders_result(None, params, action_id, error=error)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
                _LOGGER.error("Failed to fetch reminders: %s", exc, exc_info=True)
                result = reminders_result(None, params, action_id, error=str(exc))

        # Keep the legacy event and direct response behavior while marking errors explicitly.
        hass.bus.async_fire(f"{DOMAIN}_reminders", result)
        return result if call.return_response else None

    # Register get_reminders as an optional-response service for direct consumers.
    hass.services.async_register(
        DOMAIN,
        "get_reminders",
        handle_get_reminders,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def handle_import_calendar_event(call):
        """Upsert a structured calendar event and apply configured tags/people."""
        api_url = get_entry_url(entry)
        result = {"success": False, "created_or_updated": False}
        if not api_url:
            result["error"] = "No backend URL configured"
            return result if call.return_response else None

        people, tags = await fetch_people_and_tags(hass, api_url)
        tag_ids, missing_tags = resolve_entity_references(call.data.get("tag_ids", []), tags)
        person_ids, missing_people = resolve_entity_references(call.data.get("person_ids", []), people)
        if missing_tags or missing_people:
            missing_bits = []
            if missing_tags:
                missing_bits.append(f"unknown tags: {', '.join(missing_tags)}")
            if missing_people:
                missing_bits.append(f"unknown people: {', '.join(missing_people)}")
            result["error"] = "; ".join(missing_bits)
            _LOGGER.warning("[import_calendar_event] %s", result["error"])
            return result if call.return_response else None

        payload = {
            "external_source": call.data["external_source"],
            "external_id": call.data["external_id"],
            "legacy_external_source": call.data.get("legacy_external_source"),
            "title": call.data["title"],
            "due_date": call.data["due_date"],
            "description": call.data.get("description"),
            "priority": call.data.get("priority", "normal"),
            "tag_ids": tag_ids,
            "person_ids": person_ids,
        }
        url = await normalize_api_url(api_url, "/reminders/import", hass)
        try:
            timeout = aiohttp.ClientTimeout(total=30, connect=10)
            session = async_get_clientsession(hass)
            async with session.post(url, json=payload, timeout=timeout) as resp:
                if resp.status == 200:
                    reminder = await resp.json()
                    result = {
                        "success": True,
                        "created_or_updated": True,
                        "reminder": reminder,
                    }
                else:
                    response_text = await resp.text()
                    result["error"] = f"Backend returned {resp.status}: {response_text}"
                    _LOGGER.error("[import_calendar_event] %s", result["error"])
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
            result["error"] = str(exc)
            _LOGGER.error("[import_calendar_event] Failed: %s", exc, exc_info=True)
        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "import_calendar_event",
        handle_import_calendar_event,
        schema=vol.Schema({
            vol.Required("external_source"): cv.string,
            vol.Required("external_id"): cv.string,
            vol.Optional("legacy_external_source"): cv.string,
            vol.Required("title"): cv.string,
            vol.Required("due_date"): cv.string,
            vol.Optional("description"): vol.Any(cv.string, None),
            vol.Optional("priority", default="normal"): vol.In(["low", "normal", "high"]),
            vol.Optional("tag_ids", default=[]): vol.Any(list, cv.string),
            vol.Optional("person_ids", default=[]): vol.Any(list, cv.string),
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def handle_reconcile_calendar_events(call):
        """Mark calendar imports missing from a successful scan as completed."""
        api_url = get_entry_url(entry)
        result = {"completed_count": 0, "completed_ids": []}
        if not api_url:
            result["error"] = "No backend URL configured"
            return result if call.return_response else None

        try:
            external_ids = json.loads(call.data["external_ids"])
            if not isinstance(external_ids, list) or any(not isinstance(item, str) for item in external_ids):
                raise ValueError("external_ids must be a JSON array of strings")
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            result["error"] = f"Invalid external_ids: {exc}"
            return result if call.return_response else None

        payload = {
            "external_source": call.data["external_source"],
            "external_ids": external_ids,
            "window_start": call.data["window_start"],
            "window_end": call.data["window_end"],
        }
        url = await normalize_api_url(api_url, "/reminders/import/reconcile", hass)
        try:
            session = async_get_clientsession(hass)
            async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=30, connect=10)) as resp:
                if resp.status == 200:
                    result = await resp.json()
                else:
                    response_text = await resp.text()
                    result["error"] = f"Backend returned {resp.status}: {response_text}"
                    _LOGGER.error("[reconcile_calendar_events] %s", result["error"])
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
            result["error"] = str(exc)
            _LOGGER.error("[reconcile_calendar_events] Failed: %s", exc, exc_info=True)
        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "reconcile_calendar_events",
        handle_reconcile_calendar_events,
        schema=vol.Schema({
            vol.Required("external_source"): cv.string,
            vol.Required("external_ids"): cv.string,
            vol.Required("window_start"): cv.string,
            vol.Required("window_end"): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def handle_format_datetime(call):
        """Format an ISO datetime in a configured or Home Assistant timezone."""
        selected_timezone = call.data.get("timezone") or hass.config.time_zone or "UTC"
        result = format_datetime_in_timezone(
            call.data.get("datetime"),
            call.data.get("date_format"),
            selected_timezone,
            hass.config.time_zone or "UTC",
        )
        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "format_datetime",
        handle_format_datetime,
        schema=vol.Schema({
            vol.Required("datetime"): cv.string,
            vol.Optional("date_format", default="%b %d, %I:%M %p"): cv.string,
            vol.Optional("timezone", default=""): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    # Register get_next_reminder service
    async def handle_get_next_reminder(call):
        api_url = get_entry_url(entry)
        if not api_url:
            _LOGGER.error("[get_next_reminder] No backend URL configured in integration entry; aborting")
            return
        person = call.data.get('person')
        count = call.data.get('count', 1)
        if not person:
            _LOGGER.error("No person provided for get_next_reminder service call.")
            return
        url = await normalize_api_url(api_url, '/next_reminder', hass)
        params = {"person": person, "count": count}
        _LOGGER.debug(f"[get_next_reminder] Calling GET {url} with params: {params}")
        try:
            session = async_get_clientsession(hass)
            async with session.get(url, params=params) as resp:
                _LOGGER.debug(f"[get_next_reminder] Response status: {resp.status}")
                if resp.status == 200:
                    data = await resp.json()
                    _LOGGER.debug(f"[get_next_reminder] Successfully retrieved data")
                else:
                    error_text = await resp.text()
                    _LOGGER.warning(f"[get_next_reminder] Non-200 status {resp.status}: {error_text}")
                    data = {"result": f"Error: {error_text}"}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Failed to fetch next reminder: {e}", exc_info=True)
            data = {"result": f"Error: {e}"}
        # Fire an event with the result (string or list)
        hass.bus.async_fire(f"{DOMAIN}_next_reminder", {"person": person, "result": data["result"]})

    hass.services.async_register(
        DOMAIN,
        "get_next_reminder",
        handle_get_next_reminder,
        schema=vol.Schema({
            vol.Required("person"): cv.string,
            vol.Optional("count", default=1): vol.All(cv.positive_int, vol.Range(min=1, max=20)),
        }),
    )

    # Register add_reminder_natural service
    async def handle_add_reminder_natural(call):
        api_url = get_entry_url(entry)
        if not api_url:
            _LOGGER.error("[add_reminder_natural] No backend URL configured in integration entry; aborting")
            hass.bus.async_fire(f"{DOMAIN}_add_reminder_natural", {"text": call.data.get('text',''), "result": {"error": "No backend URL configured"}, "conversation_id": call.data.get('conversation_id', None)})
            return
        text = call.data.get('text', '')
        conversation_id = call.data.get('conversation_id', None)
        # Validate conversation_id - ensure it's a valid string, not None or empty
        if conversation_id is None or conversation_id == '' or str(conversation_id).strip() == '':
            conversation_id = None
            _LOGGER.debug(f"[add_reminder_natural] No valid conversation_id provided, response will not be sent")
        else:
            conversation_id = str(conversation_id).strip()
        _LOGGER.debug(f"[add_reminder_natural] Text: '{text}', Backend URL: {api_url}, Conversation ID: {conversation_id}")
        if not text:
            _LOGGER.error("No text provided for add_reminder_natural service call.")
            return
        result = {}
        try:
            # Step 1: Parse the text
            parse_url = await normalize_api_url(api_url, '/parse_reminder_string', hass)
            _LOGGER.debug(f"[add_reminder_natural] Step 1: Calling POST {parse_url}")
            timeout = aiohttp.ClientTimeout(total=30, connect=10)
            session = async_get_clientsession(hass)
            async with session.post(
                parse_url,
                json={"text": text},
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            ) as resp:
                _LOGGER.debug(f"[add_reminder_natural] Parse response status: {resp.status}")
                if resp.status == 200:
                    parsed = await resp.json()
                    _LOGGER.debug(f"[add_reminder_natural] Parse successful, reminder data keys: {list(parsed.get('reminder', {}).keys())}")
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to parse reminder string: {resp.status} - {error_text}")
                    result = {"error": "Failed to parse", "status": resp.status, "text": error_text}
                    hass.bus.async_fire(f"{DOMAIN}_add_reminder_natural", {"text": text, "result": result, "conversation_id": conversation_id})
                    return
            # Step 2: Create the reminder
            reminder_data = parsed.get("reminder")
            if not reminder_data:
                _LOGGER.error("[add_reminder_natural] Parser did not return a reminder object")
                result = {"error": "Parser did not return a reminder object."}
                hass.bus.async_fire(f"{DOMAIN}_add_reminder_natural", {"text": text, "result": result, "conversation_id": conversation_id})
                return
            create_url = await normalize_api_url(api_url, '/reminders', hass)
            _LOGGER.debug(f"[add_reminder_natural] Step 2: Calling POST {create_url} with reminder title: {reminder_data.get('title', 'N/A')}")
            timeout = aiohttp.ClientTimeout(total=30, connect=10)
            session = async_get_clientsession(hass)
            async with session.post(
                create_url,
                json=reminder_data,
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            ) as resp:
                _LOGGER.debug(f"[add_reminder_natural] Create response status: {resp.status}")
                if resp.status == 201:
                    created = await resp.json()
                    # SQLite may return stored UTC datetimes without an offset.
                    # Restore the UTC marker before the Assist blueprint applies
                    # Home Assistant's local timezone for its confirmation.
                    if created.get("due_date"):
                        created["due_date"] = normalize_backend_datetime_iso(
                            created["due_date"]
                        )
                    _LOGGER.debug(f"[add_reminder_natural] Reminder created successfully with ID: {created.get('id', 'N/A')}")
                    result = {"success": True, "reminder": created, "summary": parsed.get("summary", "")}
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to create reminder: {resp.status} - {error_text}")
                    result = {"error": "Failed to create reminder", "status": resp.status, "text": error_text}
        except aiohttp.ClientError as e:
            _LOGGER.error(f"Connection error in add_reminder_natural: {e}", exc_info=True)
            result = {"error": f"Connection error: Unable to reach the KeepUp Reminder backend. Please check the URL configuration and ensure the add-on is running."}
        except asyncio.TimeoutError as e:
            _LOGGER.error(f"Timeout error in add_reminder_natural: {e}", exc_info=True)
            result = {"error": f"Timeout: The backend did not respond in time. Please check the add-on status."}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError) as e:
            _LOGGER.error(f"Exception in add_reminder_natural: {e}", exc_info=True)
            result = {"error": f"Exception: {e}"}
        hass.bus.async_fire(f"{DOMAIN}_add_reminder_natural", {"text": text, "result": result, "conversation_id": conversation_id})
        return result if call.return_response else None

    # Register a pending follow-up so the add blueprint can accept a short reply like "yeah, 3:00".
    async def handle_register_followup(call):
        reminder_id = call.data.get("reminder_id")
        conversation_id = call.data.get("conversation_id")
        if not reminder_id:
            _LOGGER.debug("[register_followup] Missing reminder_id")
            return
        state = hass.data[DOMAIN].setdefault(entry.entry_id, {}).setdefault("pending_followups", {})
        conversation_key = str(conversation_id).strip() if conversation_id else ""
        state_key = f"conversation:{conversation_key}" if conversation_key else str(reminder_id)
        state[state_key] = {
            "reminder_id": int(reminder_id),
            "conversation_id": conversation_key,
            "missing_due_date": bool(call.data.get("missing_due_date", False)),
            "missing_tags": bool(call.data.get("missing_tags", False)),
            "missing_people": bool(call.data.get("missing_people", False)),
            "allow_title_correction": bool(call.data.get("allow_title_correction", False)),
            "single_turn": bool(call.data.get("single_turn", False)),
            "registered_at": time.time(),
        }
        _LOGGER.debug(
            "[register_followup] Stored pending follow-up for reminder %s",
            reminder_id,
        )

    def _get_active_pending_followup(pending_state):
        """Return the lone active follow-up, if exactly one is still fresh."""
        now = time.time()
        active = []
        for pending_key, pending_value in pending_state.items():
            registered_at = float(pending_value.get("registered_at") or 0)
            if registered_at and (now - registered_at) <= FOLLOWUP_TTL_SECONDS:
                active.append((registered_at, pending_key, pending_value))

        if len(active) == 1:
            _, pending_key, pending_value = active[0]
            return pending_key, pending_value

        return None, None

    def _find_pending_followup_key(pending_state, reminder_id=None, conversation_id=None):
        """Find a matching pending follow-up key by reminder or conversation id."""
        if conversation_id:
            lookup_conv = str(conversation_id).strip()
            for pending_key, pending_value in pending_state.items():
                if str(pending_value.get("conversation_id") or "").strip() == lookup_conv:
                    if (
                        reminder_id is not None
                        and str(pending_value.get("reminder_id")) != str(reminder_id).strip()
                    ):
                        return None, None
                    return pending_key, pending_value
            return None, None

        if reminder_id is not None:
            lookup_reminder = str(reminder_id).strip()
            matches = [
                (pending_key, pending_value)
                for pending_key, pending_value in pending_state.items()
                if str(pending_value.get("reminder_id")) == lookup_reminder
            ]
            if len(matches) == 1:
                return matches[0]

        return None, None

    hass.services.async_register(
        DOMAIN,
        "register_followup",
        handle_register_followup,
        schema=vol.Schema({
            vol.Required("reminder_id"): cv.positive_int,
            vol.Optional("conversation_id"): cv.string,
            vol.Optional("missing_due_date", default=False): cv.boolean,
            vol.Optional("missing_tags", default=False): cv.boolean,
            vol.Optional("missing_people", default=False): cv.boolean,
            vol.Optional("allow_title_correction", default=False): cv.boolean,
            vol.Optional("single_turn", default=False): cv.boolean,
        }),
    )

    async def handle_has_pending_followup(call):
        result = {"pending": False, "pending_followup": None}
        pending_state = hass.data[DOMAIN].setdefault(entry.entry_id, {}).setdefault("pending_followups", {})
        conversation_id = call.data.get("conversation_id")
        _, pending = _find_pending_followup_key(pending_state, conversation_id=conversation_id)
        if not pending and not conversation_id:
            _, pending = _get_active_pending_followup(pending_state)

        if pending:
            result = {"pending": True, "pending_followup": pending}

        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "has_pending_followup",
        handle_has_pending_followup,
        schema=vol.Schema({
            vol.Optional("conversation_id"): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def handle_clear_followup(call):
        pending_state = hass.data[DOMAIN].setdefault(entry.entry_id, {}).setdefault("pending_followups", {})
        reminder_id = call.data.get("reminder_id")
        conversation_id = call.data.get("conversation_id")
        pending_key, pending = _find_pending_followup_key(
            pending_state,
            reminder_id=reminder_id,
            conversation_id=conversation_id,
        )
        if not pending and not (conversation_id or reminder_id):
            pending_key, pending = _get_active_pending_followup(pending_state)
        removed = False
        if pending_key:
            pending_state.pop(pending_key, None)
            removed = True
        result = {
            "cleared": removed,
            "pending_followup": pending,
        }
        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "clear_followup",
        handle_clear_followup,
        schema=vol.Schema({
            vol.Optional("conversation_id"): cv.string,
            vol.Optional("reminder_id"): cv.positive_int,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def handle_process_followup_reply(call):
        api_url = get_entry_url(entry)
        conversation_id = call.data.get("conversation_id")
        reminder_id = call.data.get("reminder_id")
        text = call.data.get("text", "")
        result = {"handled": False, "updated_fields": [], "pending": None}
        if not api_url:
            result["error"] = "No backend URL configured"
        else:
            pending_state = hass.data[DOMAIN].setdefault(entry.entry_id, {}).setdefault("pending_followups", {})
            lookup_key, pending = _find_pending_followup_key(
                pending_state, reminder_id=reminder_id, conversation_id=conversation_id
            )

            if not pending and not (conversation_id or reminder_id):
                pending_key, pending = _get_active_pending_followup(pending_state)
                if pending:
                    lookup_key = pending_key

            if pending:
                registered_at = float(pending.get("registered_at") or 0)
                if registered_at and (time.time() - registered_at) > FOLLOWUP_TTL_SECONDS:
                    pending_state.pop(lookup_key, None)
                    pending = None

            if not pending:
                result["error"] = "No pending follow-up"
            else:
                registered_at = float(pending.get("registered_at") or 0)
                reminder_id = pending.get("reminder_id")
                missing_due_date = bool(pending.get("missing_due_date"))
                missing_tags = bool(pending.get("missing_tags"))
                missing_people = bool(pending.get("missing_people"))
                allow_title_correction = bool(pending.get("allow_title_correction"))
                single_turn = bool(pending.get("single_turn"))
                cleaned = (text or "").strip()
                cleaned = cleaned.lstrip(".?!,;: ")
                import re
                cleaned = re.sub(r"^(?:yeah|yep|yes|ok|okay|sure|yup|uh huh|uh-huh)\b[\s,;:.-]*", "", cleaned, flags=re.IGNORECASE).strip()
                if not cleaned:
                    cleaned = text.strip()

                timeout = aiohttp.ClientTimeout(total=30, connect=10)
                session = async_get_clientsession(hass)
                try:
                    parse_url = await normalize_api_url(api_url, '/parse_followup_reply', hass)
                    payload = {
                        "text": cleaned,
                        "missing_due_date": missing_due_date,
                        "missing_tags": missing_tags,
                        "missing_people": missing_people,
                        "allow_title_correction": allow_title_correction,
                    }
                    async with session.post(parse_url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout) as resp:
                        if resp.status == 200:
                            parsed = await resp.json()
                        else:
                            result["error"] = f"Failed to parse reply ({resp.status})"
                            parsed = None

                    if parsed:
                        update_fields = parsed.get("update", {}) or {}
                        if update_fields:
                            current_url = await normalize_api_url(api_url, f"/reminders/{reminder_id}", hass)
                            async with session.get(current_url, timeout=timeout) as current_resp:
                                if current_resp.status == 200:
                                    current = await current_resp.json()
                                    if "tag_ids" in update_fields:
                                        existing_tag_ids = list(current.get("tag_ids") or [])
                                        update_fields["tag_ids"] = list(dict.fromkeys(existing_tag_ids + list(update_fields.get("tag_ids") or [])))
                                    if "person_ids" in update_fields:
                                        existing_person_ids = list(current.get("person_ids") or [])
                                        update_fields["person_ids"] = list(dict.fromkeys(existing_person_ids + list(update_fields.get("person_ids") or [])))
                                else:
                                    _LOGGER.debug("[process_followup_reply] Could not fetch reminder before update, continuing")

                            update_url = await normalize_api_url(api_url, f"/reminders/{reminder_id}", hass)
                            async with session.put(update_url, json=update_fields, timeout=timeout) as update_resp:
                                if update_resp.status != 200:
                                    result["error"] = f"Failed to update reminder ({update_resp.status})"
                                else:
                                    result["handled"] = True
                                    result["reminder"] = await update_resp.json()

                        if not result.get("handled") and not result.get("error"):
                            result["error"] = "I didn\'t catch a correction, due date, tag, or person. Try 'change it to buy milk', '3:00', 'work', or 'John'."

                        if update_fields.get("due_date"):
                            missing_due_date = False
                        if update_fields.get("tag_ids"):
                            missing_tags = False
                        if update_fields.get("person_ids"):
                            missing_people = False

                        if result.get("handled") and single_turn:
                            pending_state.pop(lookup_key, None)
                        elif missing_due_date or missing_tags or missing_people:
                            pending_state[lookup_key] = {
                                "reminder_id": int(reminder_id),
                                "conversation_id": str(conversation_id).strip() if conversation_id else str(pending.get("conversation_id") or ""),
                                "missing_due_date": missing_due_date,
                                "missing_tags": missing_tags,
                                "missing_people": missing_people,
                                "allow_title_correction": allow_title_correction,
                                "single_turn": single_turn,
                                "registered_at": registered_at or time.time(),
                            }
                            result["pending"] = pending_state[lookup_key]
                        else:
                            pending_state.pop(lookup_key, None)

                        if result.get("handled") and single_turn:
                            result["message"] = "Got it. Updated your reminder."
                        elif result.get("handled"):
                            prompt_bits = []
                            if missing_due_date:
                                prompt_bits.append("Want to add a due date?")
                            if missing_tags:
                                prompt_bits.append("Want to add tags?")
                            if missing_people:
                                prompt_bits.append("Want to add people?")
                            result["message"] = f"Got it. {' '.join(prompt_bits)}" if prompt_bits else "Got it. Updated your reminder."
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError) as e:
                    _LOGGER.error(f"[process_followup_reply] Exception: {e}", exc_info=True)
                    result["error"] = str(e)

        hass.bus.async_fire(f"{DOMAIN}_followup_processed", {"conversation_id": conversation_id, "result": result})
        return result if call.return_response else None

    hass.services.async_register(
        DOMAIN,
        "process_followup_reply",
        handle_process_followup_reply,
        schema=vol.Schema({
            vol.Optional("conversation_id"): cv.string,
            vol.Optional("reminder_id"): cv.positive_int,
            vol.Required("text"): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    # Register the add_reminder_natural service
    hass.services.async_register(
        DOMAIN,
        "add_reminder_natural",
        handle_add_reminder_natural,
        schema=vol.Schema({
            vol.Required("text"): cv.string,
            vol.Optional("conversation_id"): cv.string,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    # Register trigger_reminder_due service for manual testing and blueprint support.
    async def handle_trigger_reminder_due(call):
        api_url = get_entry_url(entry)
        if not api_url:
            _LOGGER.error("[trigger_reminder_due] No backend URL configured in integration entry; aborting")
            return
        reminder_id = call.data.get("reminder_id")
        if not reminder_id:
            _LOGGER.error("[trigger_reminder_due] No reminder_id provided")
            return
        try:
            timeout = aiohttp.ClientTimeout(total=30, connect=10)
            session = async_get_clientsession(hass)
            url = await normalize_api_url(api_url, "/events/trigger_reminder_due", hass)
            _LOGGER.debug(f"[trigger_reminder_due] Calling POST {url} for reminder {reminder_id}")
            async with session.post(url, params={"reminder_id": reminder_id}, timeout=timeout) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    event_type = payload.get("event_type")
                    event_data = payload.get("event_data", {})
                    if event_type:
                        hass.bus.async_fire(event_type, event_data)
                        _LOGGER.debug(f"[trigger_reminder_due] Fired event {event_type} for reminder {reminder_id}")
                else:
                    text = await resp.text()
                    _LOGGER.error(f"Failed to trigger reminder due event for {reminder_id}: {resp.status} {text}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError) as e:
            _LOGGER.error(f"Exception in trigger_reminder_due: {e}", exc_info=True)

    hass.services.async_register(
        DOMAIN,
        "trigger_reminder_due",
        handle_trigger_reminder_due,
        schema=vol.Schema({
            vol.Required("reminder_id"): cv.positive_int,
        })
    )

    entry_data = hass.data[DOMAIN].setdefault(entry.entry_id, {})
    entry_data['event_listeners'] = event_listeners
    entry_data['pending_followups'] = entry_data.get('pending_followups', {})
    entry_data['registered_services'] = [
        'manage_reminder',
        'get_reminders',
        'import_calendar_event',
        'reconcile_calendar_events',
        'format_datetime',
        'get_next_reminder',
        'add_reminder_natural',
        'register_followup',
        'process_followup_reply',
        'has_pending_followup',
        'clear_followup',
        'trigger_reminder_due',
        'update_random_reminders',
    ]

    # Register update_random_reminders service (handler is in todo.py)
    # This is registered in todo.py's async_setup_entry, so no need to duplicate here.

    domain_data["active_entry_id"] = entry.entry_id
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the integration when URL or polling options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        is_active_entry = hass.data[DOMAIN].get("active_entry_id") == entry.entry_id
        # Cancel event poller if present
        info = hass.data[DOMAIN].pop(entry.entry_id, None)
        if info:
            remover = info.get('event_poller')
            if remover:
                try:
                    remover()
                except (TypeError, RuntimeError, AttributeError):
                    _LOGGER.debug("Error cancelling event poller", exc_info=True)
            for sync_name in ('calendar_entity_sync', 'button_entity_sync', 'sensor_entity_sync', 'todo_entity_sync', 'ingress_session_validator'):
                sync_remover = info.get(sync_name)
                if sync_remover:
                    try:
                        sync_remover()
                    except (TypeError, RuntimeError, AttributeError):
                        _LOGGER.debug("Error cancelling %s", sync_name, exc_info=True)
            for unsubscribe in info.get('event_listeners', []):
                try:
                    unsubscribe()
                except (TypeError, RuntimeError, AttributeError):
                    _LOGGER.debug("Error cancelling event listener", exc_info=True)
            for service_name in info.get('registered_services', []):
                if is_active_entry:
                    try:
                        hass.services.async_remove(DOMAIN, service_name)
                    except (TypeError, RuntimeError, AttributeError):
                        _LOGGER.debug("Error removing service %s", service_name, exc_info=True)
        if is_active_entry:
            hass.data[DOMAIN].pop("active_entry_id", None)
            close_api_session(hass)
    return unload_ok 
