# =============================================================================
# KEEPUP REMINDER - INTEGRATION HELPER FUNCTIONS
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Provides utility functions for URL normalization and API communication
# - Handles both ingress-relative paths and absolute URLs
# - Resolves Home Assistant's base URL for proper endpoint construction
# - Supports both add-on (ingress) and standalone Docker deployments
#
# KEY FUNCTIONS:
# - normalize_api_url: Converts base URL + path into a complete API endpoint URL
#   Works with both:
#   * Ingress paths (e.g., /api/hassio_ingress/<token>) -> full http(s) URL
#   * Absolute URLs (e.g., http://localhost:11446) -> direct use
#
# =============================================================================

"""
Helper functions for the KeepUp Reminder integration.
"""
import logging
import asyncio
import aiohttp
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from homeassistant.helpers import network as _network
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

try:
    from dateutil import parser as date_parser
except ImportError:  # pragma: no cover - fallback for smoke-test environments
    class _DateParserFallback:
        @staticmethod
        def isoparse(value):
            if isinstance(value, datetime):
                return value
            if isinstance(value, str):
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            raise TypeError(f"Unsupported datetime value: {type(value)!r}")

    date_parser = _DateParserFallback()

_LOGGER = logging.getLogger(__name__)
_INGRESS_CLIENT_SESSION_KEY = "keepup_reminders_ingress_client_session"
_INGRESS_SESSION_STATE_KEY = "keepup_reminders_ingress_session_state"


def get_api_session(hass):
    """Return the dedicated Ingress client when configured, otherwise HA's shared client."""
    return hass.data.get(_INGRESS_CLIENT_SESSION_KEY) or async_get_clientsession(hass)


def close_api_session(hass) -> None:
    """Close and remove the dedicated Ingress client when the entry unloads."""
    hass.data.pop(_INGRESS_SESSION_STATE_KEY, None)
    session = hass.data.pop(_INGRESS_CLIENT_SESSION_KEY, None)
    if session is not None and not session.closed:
        session.detach()


def get_entry_url(entry, default: str | None = None):
    """Return the effective backend URL, preferring user-edited options."""
    options = getattr(entry, "options", {}) or {}
    data = getattr(entry, "data", {}) or {}
    return options.get("url") or data.get("url") or default


def get_entry_poll_interval(entry, default: int = 2) -> int:
    """Return a validated event polling interval from a config entry."""
    options = getattr(entry, "options", {}) or {}
    data = getattr(entry, "data", {}) or {}
    try:
        interval = int(options.get("poll_interval", data.get("poll_interval", default)))
    except (TypeError, ValueError):
        interval = default
    return max(1, interval)


def reminder_assignment_ids(reminder, relationship: str):
    """Extract assignment IDs from either API response or request-shaped data.

    Reminder responses expose nested ``tags`` and ``people`` objects, while
    create/update requests use ``tag_ids`` and ``person_ids``. Supporting both
    shapes prevents Home Assistant edits from silently clearing assignments.
    """
    reminder = reminder or {}
    id_field = "tag_ids" if relationship == "tags" else "person_ids"
    if id_field in reminder:
        values = reminder.get(id_field) or []
    else:
        values = reminder.get(relationship) or []

    result = []
    seen = set()
    for value in values:
        entity_id = value.get("id") if isinstance(value, dict) else value
        if entity_id is None:
            continue
        key = str(entity_id)
        if key not in seen:
            seen.add(key)
            result.append(entity_id)
    return result


def reminder_id_from_event_uid(event_uid):
    """Return the backend reminder ID from a recurring calendar occurrence UID."""
    return str(event_uid).split("_", 1)[0]


def build_calendar_update_payload(kwargs, timezone_name="UTC"):
    """Build a partial backend update from Home Assistant calendar fields."""
    data = {}
    if "summary" in kwargs:
        data["title"] = kwargs["summary"]
    if "description" in kwargs:
        data["description"] = kwargs["description"]
    start_key = "dtstart" if "dtstart" in kwargs else "start"
    if start_key in kwargs:
        start = kwargs[start_key]
        if start is None:
            raise ValueError("Invalid start time provided.")
        if isinstance(start, date) and not isinstance(start, datetime):
            start = datetime.combine(
                start,
                datetime_time.min,
                tzinfo=ZoneInfo(timezone_name or "UTC"),
            )
        elif isinstance(start, datetime) and start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        elif not isinstance(start, datetime):
            raise ValueError("Calendar event start must be a date or datetime")
        data["due_date"] = start.isoformat()
    if "rrule" in kwargs:
        rrule = kwargs.get("rrule") or ""
        data["rrule"] = rrule
        data["is_recurring"] = bool(rrule)
    return data


def local_period_boundaries(time_zone: str, now=None):
    """Return UTC instants for the current local day and Monday-based week."""
    try:
        local_zone = ZoneInfo(time_zone or "UTC")
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        local_zone = ZoneInfo("UTC")

    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        now_utc = now_utc.astimezone(timezone.utc)
    local_now = now_utc.astimezone(local_zone)
    local_date = local_now.date()
    week_date = local_date - timedelta(days=local_date.weekday())

    def midnight_utc(day):
        return datetime.combine(
            day,
            datetime_time.min,
            tzinfo=local_zone,
        ).astimezone(timezone.utc)

    return (
        now_utc,
        midnight_utc(local_date),
        midnight_utc(local_date + timedelta(days=1)),
        midnight_utc(week_date),
        midnight_utc(week_date + timedelta(days=7)),
    )


def split_entity_references(value):
    """Normalize a comma-separated string or list of KeepUp names/IDs."""
    if value in (None, ""):
        return []
    raw_values = value if isinstance(value, (list, tuple, set)) else [value]
    references = []
    for raw_value in raw_values:
        if isinstance(raw_value, str):
            references.extend(part.strip() for part in raw_value.split(","))
        else:
            references.append(str(raw_value).strip())
    return [reference for reference in references if reference]


def resolve_entity_references(value, entities):
    """Resolve KeepUp entity IDs, names, or aliases exactly and case-insensitively."""
    references = split_entity_references(value)
    by_id = {str(entity.get("id")): entity.get("id") for entity in entities if entity.get("id") is not None}
    by_name = {}
    for entity in entities:
        entity_id = entity.get("id")
        if entity_id is None:
            continue
        names = [entity.get("name")]
        names.extend(alias.get("name") for alias in (entity.get("aliases") or []) if isinstance(alias, dict))
        for name in names:
            if name:
                by_name[str(name).strip().casefold()] = entity_id

    resolved = []
    missing = []
    for reference in references:
        entity_id = by_id.get(reference)
        if entity_id is None:
            entity_id = by_name.get(reference.casefold())
        if entity_id is None:
            missing.append(reference)
        elif entity_id not in resolved:
            resolved.append(entity_id)
    return resolved, missing


def parse_backend_datetime(value):
    """Parse backend ISO datetimes and return a UTC-aware datetime, or None."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        try:
            value = date_parser.isoparse(value)
        except (TypeError, ValueError, OverflowError):
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def format_datetime_in_timezone(value, date_format, time_zone, fallback_timezone="UTC"):
    """Format an ISO datetime in a requested IANA timezone.

    Backend values without an offset are treated as UTC, matching KeepUp's
    storage contract. Invalid requested zones fall back to the provided zone.
    """
    parsed = parse_backend_datetime(value)
    if parsed is None:
        return {"formatted_date": str(value or ""), "timezone": None}

    requested_zone = str(time_zone or "").strip()
    fallback_zone = str(fallback_timezone or "UTC").strip() or "UTC"
    try:
        selected_zone = ZoneInfo(requested_zone) if requested_zone else ZoneInfo(fallback_zone)
        selected_name = requested_zone or fallback_zone
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        try:
            selected_zone = ZoneInfo(fallback_zone)
            selected_name = fallback_zone
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            selected_zone = ZoneInfo("UTC")
            selected_name = "UTC"

    fmt = str(date_format or "%b %d, %I:%M %p")
    return {
        "formatted_date": parsed.astimezone(selected_zone).strftime(fmt),
        "timezone": selected_name,
    }


def normalize_backend_datetime_iso(value):
    """Return a backend datetime as an explicit UTC ISO string.

    KeepUp stores datetimes in UTC, but SQLite can remove timezone metadata when
    rows are read back.  The create-reminder response is used immediately by
    Assist, so a bare value such as ``2026-08-07T13:00:00`` must be identified
    as UTC before Home Assistant converts it to the configured local timezone.
    Invalid values are left unchanged so this display safeguard cannot corrupt
    an unexpected backend response.
    """
    parsed = parse_backend_datetime(value)
    if parsed is None:
        return value
    return parsed.isoformat().replace("+00:00", "Z")

async def normalize_api_url(base_url: str, path: str, hass=None) -> str:
    """
    Normalize API URL construction to handle both absolute URLs and ingress paths.
    
    This function handles two deployment scenarios:
    1. Add-on deployment with Home Assistant ingress:
       - base_url is an ingress path like /api/hassio_ingress/<token>
       - Function resolves Home Assistant's internal URL and constructs full endpoint
       
    2. Standalone Docker deployment:
       - base_url is already a full URL like http://localhost:11446
       - Function returns the URL with the path appended
    
    Args:
        base_url (str): The base URL from config entry
                       Can be:
                       - Absolute URL: http(s)://hostname:port
                       - Ingress path: /api/hassio_ingress/<token>
        path (str): The API path to append (e.g., '/reminders', 'reminders')
        hass: The Home Assistant instance (optional, needed for ingress resolution)
    
    Returns:
        str: Complete normalized URL for the API endpoint
        
    Examples:
        >>> normalize_api_url('http://localhost:11446', '/reminders', None)
        'http://localhost:11446/reminders'
        
        >>> normalize_api_url('/api/hassio_ingress/abc123', '/reminders', hass)
        'http://192.168.1.100:8123/api/hassio_ingress/abc123/reminders'
    """
    # Normalize path (remove leading slash)
    path = path.lstrip('/')

    # If base_url is already a full URL (starts with http:// or https://), join and return
    if base_url.startswith('http://') or base_url.startswith('https://'):
        base = base_url.rstrip('/')
        return f"{base}/{path}"

    # If base_url is an ingress-relative path (starts with '/'), and hass is provided,
    # resolve Home Assistant's base URL via helpers.network and construct a full URL.
    if base_url.startswith('/'):
        base_path = base_url.rstrip('/')
        if hass is not None:
            try:
                base = await _network.async_get_url(hass)
                if base:
                    base = base.rstrip('/')
                    return f"{base}{base_path}/{path}"
            except (AttributeError, RuntimeError, ValueError):
                _LOGGER.debug("Could not resolve HA base URL via network.async_get_url", exc_info=True)
            # Fallback: try internal_url or external_url from hass.config
            try:
                base = hass.config.internal_url or hass.config.external_url
                if base:
                    base = base.rstrip('/')
                    return f"{base}{base_path}/{path}"
            except AttributeError:
                pass
            # Final fallback: localhost with HA default port 8123
            return f"http://127.0.0.1:8123{base_path}/{path}"
        # No hass provided; fall back to localhost with default port
        return f"http://127.0.0.1:8123{base_path}/{path}"

    # Default fallback: join as relative
    base = base_url.rstrip('/')
    return f"{base}/{path}"


async def async_prepare_ingress_session(hass, base_url: str) -> None:
    """Create and install a Supervisor Ingress session cookie for this add-on path."""
    if not base_url.startswith("/api/hassio_ingress/"):
        return

    try:
        from aiohasupervisor.models import CreateSessionOptions
        from homeassistant.components.hassio.handler import get_supervisor_client
        from yarl import URL

        users = await hass.auth.async_get_users()
        owner = next(
            (user for user in users if user.is_owner and user.is_active),
            None,
        )
        if owner is None:
            raise RuntimeError("No active Home Assistant owner is available for Ingress")

        supervisor = get_supervisor_client(hass)
        ingress_session = await supervisor.ingress.create_session(
            CreateSessionOptions(user_id=owner.id)
        )
        if not ingress_session:
            raise RuntimeError("Supervisor returned an empty Ingress session")

        ingress_url = await normalize_api_url(base_url, "", hass)
        session = hass.data.get(_INGRESS_CLIENT_SESSION_KEY)
        if session is None or session.closed:
            session = async_create_clientsession(
                hass,
                cookie_jar=aiohttp.CookieJar(unsafe=True),
            )
            hass.data[_INGRESS_CLIENT_SESSION_KEY] = session
        session.cookie_jar.update_cookies(
            {"ingress_session": ingress_session},
            response_url=URL(ingress_url),
        )
        hass.data[_INGRESS_SESSION_STATE_KEY] = {
            "session": ingress_session,
            "base_url": base_url,
        }
    except Exception as err:
        raise RuntimeError("Could not create an authenticated Home Assistant Ingress session") from err


async def async_validate_ingress_session(hass) -> bool:
    """Validate the Supervisor cookie and renew it when Supervisor no longer recognizes it."""
    session_state = hass.data.get(_INGRESS_SESSION_STATE_KEY)
    if not isinstance(session_state, dict):
        return False

    try:
        from homeassistant.components.hassio.handler import get_supervisor_client

        supervisor = get_supervisor_client(hass)
        valid = await supervisor.ingress.validate_session(session_state["session"])
        if valid is not False:
            return False
    except Exception:
        _LOGGER.debug("KeepUp Ingress session is no longer valid; creating a new session")

    await async_prepare_ingress_session(hass, session_state["base_url"])
    return True


async def async_check_backend(hass, base_url: str) -> None:
    """Verify backend access before Home Assistant forwards setup to platforms."""
    check_url = await normalize_api_url(base_url, "/server_time", hass)
    session = get_api_session(hass)
    try:
        async with session.get(
            check_url,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status != 200:
                response_text = await response.text()
                raise RuntimeError(
                    f"KeepUp backend preflight returned HTTP {response.status}: {response_text}"
                )
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise RuntimeError("Could not reach the KeepUp backend during setup") from err


async def fetch_people_and_tags(hass, api_url: str):
    """Fetch people and tags from the backend."""
    people_url = await normalize_api_url(api_url, '/people', hass)
    tags_url = await normalize_api_url(api_url, '/tags', hass)
    session = get_api_session(hass)

    try:
        async with session.get(people_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status == 200:
                people = await resp.json()
            else:
                _LOGGER.debug("People fetch returned %s from %s", resp.status, people_url)
                people = []
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        _LOGGER.debug("Failed to fetch people from %s: %s", people_url, exc, exc_info=True)
        people = []

    try:
        async with session.get(tags_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status == 200:
                tags = await resp.json()
            else:
                _LOGGER.debug("Tags fetch returned %s from %s", resp.status, tags_url)
                tags = []
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        _LOGGER.debug("Failed to fetch tags from %s: %s", tags_url, exc, exc_info=True)
        tags = []

    return people, tags


async def fetch_all_reminders(
    hass,
    reminders_url: str,
    params=None,
    page_size: int = 500,
    raise_on_error: bool = False,
):
    """Fetch every matching reminder, optionally surfacing API failures."""
    session = get_api_session(hass)
    collected = []
    skip = 0
    while True:
        page_params = dict(params or {})
        page_params.update({"skip": skip, "limit": page_size})
        try:
            async with session.get(
                reminders_url,
                params=page_params,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    message = f"Reminder page fetch returned HTTP {resp.status} from {reminders_url}"
                    _LOGGER.warning(message)
                    if raise_on_error:
                        raise RuntimeError(message)
                    return []
                page = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as exc:
            _LOGGER.warning(
                "Failed to fetch reminder page from %s",
                reminders_url,
                exc_info=True,
            )
            if raise_on_error:
                raise RuntimeError(f"Failed to fetch reminders from {reminders_url}") from exc
            return []

        if not isinstance(page, list):
            message = "Reminder endpoint returned a non-list payload"
            _LOGGER.warning(message)
            if raise_on_error:
                raise RuntimeError(message)
            return []
        collected.extend(page)
        if len(page) < page_size:
            return collected
        skip += page_size
