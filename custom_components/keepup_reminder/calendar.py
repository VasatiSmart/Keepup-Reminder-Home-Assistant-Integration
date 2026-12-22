# =============================================================================
# KEEPUP REMINDER - HOME ASSISTANT CALENDAR PLATFORM
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Creates calendar entities for Home Assistant
# - Provides a calendar view for each person's reminders
# - Provides a calendar view for each tag's reminders
# - Displays reminders as calendar events on their due dates
# - Supports recurring reminders with proper recurrence patterns
# - Handles timezone conversion for proper event display
#
# KEY FEATURES:
# - Dynamic entity creation based on people and tags in the backend
# - Recurring event support: Shows repeated reminders on their recurrence dates
# - Timezone handling: Converts all dates to local time for display
# - Color coding: Events inherit the person/tag color for visual organization
# - Calendar event details: Shows title, description, priority, etc.
# - Real-time sync: Updates every 30 seconds from the backend
#
# ARCHITECTURE:
# - One calendar entity per person showing all their reminders
# - One calendar entity per tag showing all reminders with that tag
# - Calendar events pulled from the KeepUp backend /reminders endpoint
# - Recurring event expansion: Generates events for multiple dates based on rrule
#
# =============================================================================

"""
Calendar platform for KeepUp Reminder integration.
Creates a calendar entity for each person in the backend.
"""
import logging
from .helpers import get_api_session as async_get_clientsession
from datetime import date, datetime, timedelta, timezone
from homeassistant.components.calendar import CalendarEntity, CalendarEvent, CalendarEntityFeature
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from . import DOMAIN
from .helpers import (
    build_calendar_update_payload,
    fetch_all_reminders,
    fetch_people_and_tags,
    get_entry_url,
    normalize_api_url,
    parse_backend_datetime,
    reminder_id_from_event_uid,
)
from .calendar_utils import (
    event_overlaps_window,
    normalize_calendar_start,
    reject_unsupported_recurrence_scope,
    sort_calendar_events,
)
import dateutil.rrule
from dateutil import tz

_LOGGER = logging.getLogger(__name__)

# =============================================================================
# HELPER FUNCTIONS FOR DATETIME HANDLING
# =============================================================================

def ensure_aware(dt):
    """
    Ensure a datetime object has timezone information.
    
    If the datetime is naive (no timezone), it's assumed to be UTC.
    This prevents errors when working with timezone-aware operations.
    
    Args:
        dt: A datetime object (naive or timezone-aware)
        
    Returns:
        A timezone-aware datetime object, or None if input is None
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz.UTC)
    return dt


def _build_calendar_events(
    reminders, start_date, end_date, description_formatter, timezone_name="UTC"
):
    """Expand reminders into sorted events, using the configured zone for RRULEs."""
    from zoneinfo import ZoneInfo

    events = []
    local_zone = ZoneInfo(timezone_name)
    expansion_start = start_date - timedelta(minutes=30)
    for reminder in reminders:
        raw_due_date = reminder.get("due_date")
        if not raw_due_date:
            continue
        due_date = ensure_aware(parse_backend_datetime(raw_due_date))
        if due_date is None:
            continue

        recurring = bool(reminder.get("is_recurring") and reminder.get("rrule"))
        if recurring:
            try:
                local_due_date = due_date.astimezone(local_zone)
                local_expansion_start = expansion_start.astimezone(local_zone)
                local_end_date = end_date.astimezone(local_zone)
                rule = dateutil.rrule.rrulestr(
                    reminder["rrule"], dtstart=local_due_date
                )
                occurrences = rule.between(
                    local_expansion_start, local_end_date, inc=True
                )
            except (TypeError, ValueError, OverflowError) as exc:
                _LOGGER.error("Failed to expand RRULE for reminder %s: %s", reminder.get("id"), exc)
                continue
        else:
            occurrences = [due_date]

        for occurrence in occurrences:
            occurrence = ensure_aware(occurrence)
            if occurrence is None:
                continue
            event_end = occurrence + timedelta(minutes=30)
            if not event_overlaps_window(occurrence, event_end, start_date, end_date):
                continue
            events.append(
                CalendarEvent(
                    summary=reminder.get("title") or "Untitled reminder",
                    start=occurrence,
                    end=event_end,
                    description=description_formatter(reminder),
                    location=None,
                    uid=str(reminder["id"]),
                    recurrence_id=occurrence.isoformat() if recurring else None,
                )
            )
    return sort_calendar_events(events)


def get_local_timezone():
    """
    Get the local timezone for the Home Assistant instance.
    
    Attempts to detect the system timezone from environment or defaults to UTC.
    This is used when converting reminder times for display in local time.
    
    Returns:
        A timezone object (zoneinfo.ZoneInfo or dateutil.tz)
    """
    try:
        import zoneinfo
        # Try to get the system timezone
        import os
        tzname = os.environ.get('TZ')
        if tzname:
            return zoneinfo.ZoneInfo(tzname)
        else:
            # Fallback to UTC rather than guessing a region-specific timezone.
            return zoneinfo.ZoneInfo('UTC')
    except ImportError:
        # Fallback for older Python versions
        return tz.UTC

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """
    Set up calendar entities for each person and tag.
    
    This function:
    1. Fetches people and tags from the KeepUp backend
    2. Creates a calendar entity for each person
    3. Creates a calendar entity for each tag
    4. Registers all entities with Home Assistant
    5. Sets up periodic data updates
    
    Args:
        hass: The Home Assistant instance
        entry: The configuration entry for this integration
        async_add_entities: Callback to register entities with Home Assistant
    """
    api_url = get_entry_url(entry, 'http://localhost:11446')
    reminders_url = await normalize_api_url(api_url, '/reminders', hass)
    people, tags = await fetch_people_and_tags(hass, api_url)

    entities = []
    known_people = {str(person.get("id")) for person in people}
    known_tags = {str(tag.get("id")) for tag in tags}

    # Add a writable calendar for all reminders with no automatic person/tag assignment.
    entities.append(KeepUpAllRemindersCalendar(reminders_url))
    
    # Create person-based calendar entities
    for person in people:
        entities.append(KeepUpPersonCalendar(person, reminders_url))
    
    # Create tag-based calendar entities
    for tag in tags:
        entities.append(KeepUpTagCalendar(tag, reminders_url))
    
    async_add_entities(entities, update_before_add=True)

    async def sync_calendar_entities(now):
        people_now, tags_now = await fetch_people_and_tags(hass, api_url)
        new_entities = []
        for person in people_now:
            pid = str(person.get("id"))
            if pid not in known_people:
                known_people.add(pid)
                new_entities.append(KeepUpPersonCalendar(person, reminders_url))
        for tag in tags_now:
            tid = str(tag.get("id"))
            if tid not in known_tags:
                known_tags.add(tid)
                new_entities.append(KeepUpTagCalendar(tag, reminders_url))
        if new_entities:
            _LOGGER.info("[calendar] Adding %d new calendar entities", len(new_entities))
            async_add_entities(new_entities, update_before_add=True)

    remover = async_track_time_interval(hass, sync_calendar_entities, timedelta(minutes=10))
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})["calendar_entity_sync"] = remover

class KeepUpPersonCalendar(CalendarEntity):
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(self, person, reminders_url):
        self._person = person
        self._reminders_url = reminders_url
        self._events = []
        self._attr_name = f"{person['name']}'s Reminders"
        self._attr_unique_id = f"keepup_reminder_{person['id']}"
        self._attr_icon = "mdi:account-group"

    @property
    def event(self):
        return self._events[0] if self._events else None

    @property
    def device_info(self):
        """
        Returns device information for grouping this calendar entity under the specific person's device in Home Assistant.
        """
        return {
            "identifiers": {(DOMAIN, f"person_{self._person['id']}")},
            "name": f"KeepUp {self._person['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Person"
        }

    async def async_get_events(self, hass, start_date, end_date):
        start_date = ensure_aware(start_date)
        end_date = ensure_aware(end_date)
        params = {"person_ids": self._person['id']}
        _LOGGER.debug(f"[calendar] Fetching reminders for person {self._person['id']} from {self._reminders_url}")
        reminders = await fetch_all_reminders(hass, self._reminders_url, params)
        _LOGGER.debug("[calendar] Person %s has %d reminders", self._person["id"], len(reminders))
        return _build_calendar_events(
            reminders,
            start_date,
            end_date,
            self._format_description,
            getattr(getattr(hass, "config", None), "time_zone", "UTC"),
        )

    def _format_description(self, r):
        desc = r.get('description', '') or ''
        if r.get('follow_up_interval_minutes') or r.get('follow_up_duration_minutes'):
            desc += f"\nFollow-up: "
            if r.get('follow_up_interval_minutes'):
                desc += f"every {r['follow_up_interval_minutes']} min"
            if r.get('follow_up_duration_minutes'):
                desc += f" for {r['follow_up_duration_minutes']} min"
        return desc.strip()

    async def async_update(self):
        now = ensure_aware(datetime.now(get_local_timezone()))
        if now is None:
            _LOGGER.error(f"Failed to get current time for {self._person['name']}")
            return
        # Pass the Home Assistant instance so helpers like async_get_clientsession have a valid hass
        self._events = await self.async_get_events(self.hass, now, now + timedelta(days=30))

    async def async_create_event(self, **kwargs):
        """Create a new reminder in the backend."""
        try:
            title = kwargs.get("summary")
            start_value = kwargs.get("dtstart")
            if not title or start_value is None:
                raise ValueError("Title and start time are required.")
            start = normalize_calendar_start(
                start_value,
                getattr(getattr(self.hass, "config", None), "time_zone", "UTC"),
            )
            if start is None:
                raise ValueError("Invalid start time provided.")
            
            data = {
                "title": title,
                "description": kwargs.get("description", ""),
                "due_date": start.isoformat(),
                "color": "#FF6F1F",  # Default color
                "priority": "normal",
                "is_recurring": bool(kwargs.get("rrule")),
                "rrule": kwargs.get("rrule", ""),
                "completed": False,
                "person_ids": [self._person['id']],
                "tag_ids": []
            }
            
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 201:
                    result = await resp.json()
                    # Refresh events after creation
                    await self.async_update()
                    return str(result.get('id'))
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to create reminder for {self._person['name']}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to create reminder: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception creating reminder for {self._person['name']}: {e}")
            raise

    async def async_update_event(self, event_uid, event, recurrence_id=None, recurrence_range=None):
        """Update an existing reminder without clearing its other metadata."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            reminder_id = reminder_id_from_event_uid(event_uid)
            data = build_calendar_update_payload(event, self.hass.config.time_zone)
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.put(url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 200:
                    # Refresh events after update
                    await self.async_update()
                    return True
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to update reminder {event_uid} for {self._person['name']}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to update reminder: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception updating reminder {event_uid} for {self._person['name']}: {e}")
            raise

    async def async_delete_event(self, event_uid, recurrence_id=None, recurrence_range=None):
        """Delete a reminder from the backend."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            reminder_id = reminder_id_from_event_uid(event_uid)
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.delete(url) as resp:
                if resp.status == 204:
                    # Refresh events after deletion
                    await self.async_update()
                    return True
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to delete reminder {event_uid} for {self._person['name']}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to delete reminder: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception deleting reminder {event_uid} for {self._person['name']}: {e}")
            raise


class KeepUpAllRemindersCalendar(CalendarEntity):
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(self, reminders_url):
        self._reminders_url = reminders_url
        self._events = []
        self._attr_name = "All Reminders"
        self._attr_unique_id = "keepup_reminder_all"
        self._attr_icon = "mdi:calendar-multiple"

    @property
    def event(self):
        return self._events[0] if self._events else None

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System",
        }

    async def async_get_events(self, hass, start_date, end_date):
        start_date = ensure_aware(start_date)
        end_date = ensure_aware(end_date)
        _LOGGER.debug("[calendar] Fetching all reminders from %s", self._reminders_url)
        reminders = await fetch_all_reminders(hass, self._reminders_url)
        return _build_calendar_events(
            reminders,
            start_date,
            end_date,
            self._format_description,
            getattr(getattr(hass, "config", None), "time_zone", "UTC"),
        )

    def _format_description(self, r):
        desc = r.get('description', '') or ''
        if r.get('follow_up_interval_minutes') or r.get('follow_up_duration_minutes'):
            desc += f"\nFollow-up: "
            if r.get('follow_up_interval_minutes'):
                desc += f"every {r['follow_up_interval_minutes']} min"
            if r.get('follow_up_duration_minutes'):
                desc += f" for {r['follow_up_duration_minutes']} min"
        return desc.strip()

    async def async_update(self):
        now = ensure_aware(datetime.now(get_local_timezone()))
        if now is None:
            _LOGGER.error("Failed to get current time for All Reminders")
            return
        self._events = await self.async_get_events(self.hass, now, now + timedelta(days=30))

    async def async_create_event(self, **kwargs):
        """Create an unassigned reminder in the backend."""
        try:
            title = kwargs.get("summary")
            start_value = kwargs.get("dtstart")
            if not title or start_value is None:
                raise ValueError("Title and start time are required.")
            start = normalize_calendar_start(
                start_value,
                getattr(getattr(self.hass, "config", None), "time_zone", "UTC"),
            )
            if start is None:
                raise ValueError("Invalid start time provided.")

            data = {
                "title": title,
                "description": kwargs.get("description", ""),
                "due_date": start.isoformat(),
                "color": "#FF6F1F",
                "priority": "normal",
                "is_recurring": bool(kwargs.get("rrule")),
                "rrule": kwargs.get("rrule", ""),
                "completed": False,
                "person_ids": [],
                "tag_ids": [],
            }

            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 201:
                    result = await resp.json()
                    await self.async_update()
                    return result
                error_text = await resp.text()
                _LOGGER.error(f"Failed to create reminder for All Reminders: {resp.status} - {error_text}")
                raise Exception(f"Failed to create reminder: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception creating reminder for All Reminders: {e}")
            raise

    async def async_update_event(self, event_uid, event, recurrence_id=None, recurrence_range=None):
        """Update an existing reminder in the backend without changing its assignments."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            reminder_id = reminder_id_from_event_uid(event_uid)
            data = build_calendar_update_payload(event, self.hass.config.time_zone)
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.put(url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 200:
                    await self.async_update()
                    return await resp.json()
                error_text = await resp.text()
                _LOGGER.error(f"Failed to update event {event_uid} for All Reminders: {resp.status} - {error_text}")
                raise Exception(f"Failed to update event: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception updating event {event_uid} for All Reminders: {e}")
            raise

    async def async_delete_event(self, event_uid, recurrence_id=None, recurrence_range=None):
        """Delete a reminder from the backend."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            reminder_id = reminder_id_from_event_uid(event_uid)
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.delete(url) as resp:
                if resp.status == 204:
                    await self.async_update()
                    return True
                error_text = await resp.text()
                _LOGGER.error(f"Failed to delete event {event_uid} for All Reminders: {resp.status} - {error_text}")
                raise Exception(f"Failed to delete event: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception deleting event {event_uid} for All Reminders: {e}")
            raise

class KeepUpTagCalendar(CalendarEntity):
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(self, tag, reminders_url):
        self._tag = tag
        self._reminders_url = reminders_url
        self._events = []
        self._attr_name = f"{tag['name']} Reminders"
        self._attr_unique_id = f"keepup_tag_reminder_{tag['id']}"
        self._attr_icon = "mdi:tag"

    @property
    def event(self):
        return self._events[0] if self._events else None

    @property
    def device_info(self):
        """
        Returns device information for grouping this calendar entity under the specific tag's device in Home Assistant.
        """
        return {
            "identifiers": {(DOMAIN, f"tag_{self._tag['id']}")},
            "name": f"KeepUp {self._tag['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Tag"
        }

    async def async_get_events(self, hass, start_date, end_date):
        start_date = ensure_aware(start_date)
        end_date = ensure_aware(end_date)
        params = {"tag_ids": self._tag['id']}
        _LOGGER.debug(f"[calendar] Fetching reminders for tag {self._tag['id']} from {self._reminders_url}")
        reminders = await fetch_all_reminders(hass, self._reminders_url, params)
        _LOGGER.debug("[calendar] Tag %s has %d reminders", self._tag["id"], len(reminders))
        return _build_calendar_events(
            reminders,
            start_date,
            end_date,
            self._format_description,
            getattr(getattr(hass, "config", None), "time_zone", "UTC"),
        )

    def _format_description(self, r):
        desc = r.get('description', '') or ''
        if r.get('follow_up_interval_minutes') or r.get('follow_up_duration_minutes'):
            desc += f"\nFollow-up: "
            if r.get('follow_up_interval_minutes'):
                desc += f"every {r['follow_up_interval_minutes']} min"
            if r.get('follow_up_duration_minutes'):
                desc += f" for {r['follow_up_duration_minutes']} min"
        return desc.strip()

    async def async_update(self):
        now = ensure_aware(datetime.now(get_local_timezone()))
        if now is None:
            _LOGGER.error(f"Failed to get current time for {self._tag['name']}")
            return
        # Pass the Home Assistant instance so helpers like async_get_clientsession have a valid hass
        self._events = await self.async_get_events(self.hass, now, now + timedelta(days=30))

    async def async_create_event(self, **kwargs):
        """Create a new reminder in the backend."""
        try:
            title = kwargs.get("summary")
            start_value = kwargs.get("dtstart")
            if not title or start_value is None:
                raise ValueError("Title and start time are required.")
            start = normalize_calendar_start(
                start_value,
                getattr(getattr(self.hass, "config", None), "time_zone", "UTC"),
            )
            if start is None:
                raise ValueError("Invalid start time provided.")
            
            data = {
                "title": title,
                "description": kwargs.get("description", ""),
                "due_date": start.isoformat(),
                "color": "#FF6F1F",  # Default color
                "priority": "normal",
                "is_recurring": bool(kwargs.get("rrule")),
                "rrule": kwargs.get("rrule", ""),
                "completed": False,
                "person_ids": [],
                "tag_ids": [self._tag['id']]
            }
            
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 201:
                    result = await resp.json()
                    # Refresh events after creation
                    await self.async_update()
                    return result
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to create event for {self._attr_name}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to create event: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception creating event for {self._attr_name}: {e}")
            raise

    async def async_update_event(self, event_uid, event, recurrence_id=None, recurrence_range=None):
        """Update an existing reminder without clearing its other assignments."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            reminder_id = reminder_id_from_event_uid(event_uid)
            data = build_calendar_update_payload(event, self.hass.config.time_zone)
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.put(url, json=data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status == 200:
                    # Refresh events after update
                    await self.async_update()
                    return await resp.json()
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to update event {event_uid} for {self._attr_name}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to update event: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception updating event {event_uid} for {self._attr_name}: {e}")
            raise

    async def async_delete_event(self, event_uid, recurrence_id=None, recurrence_range=None):
        """Delete a reminder from the backend."""
        try:
            reject_unsupported_recurrence_scope(recurrence_id, recurrence_range)
            # Extract the original reminder ID from the event UID
            reminder_id = reminder_id_from_event_uid(event_uid)
            
            url = f"{self._reminders_url}/{reminder_id}"
            session = async_get_clientsession(self.hass)
            async with session.delete(url) as resp:
                if resp.status == 204:
                    # Refresh events after deletion
                    await self.async_update()
                    return True
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to delete event {event_uid} for {self._attr_name}: {resp.status} - {error_text}")
                    raise Exception(f"Failed to delete event: {error_text}")
        except Exception as e:
            _LOGGER.error(f"Exception deleting event {event_uid} for {self._attr_name}: {e}")
            raise 
