# =============================================================================
# KEEPUP REMINDER - HOME ASSISTANT SENSOR PLATFORM
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Creates sensor entities that display reminder statistics
# - Provides system-wide counters (total reminders, overdue, due today, etc.)
# - Creates per-person sensors (reminders due today per person, etc.)
# - Creates per-tag sensors (reminders tagged with specific categories)
# - Updates data from the KeepUp backend at regular intervals (30 seconds)
#
# KEY SENSOR TYPES:
# - System sensors: Total, overdue, upcoming, due today, due this week, high priority, completed today
# - Person sensors: Overdue, due today, due this week, total reminders per person
# - Tag sensors: Same as person sensors but grouped by tag
#
# ARCHITECTURE:
# - Uses DataUpdateCoordinator to manage data fetching (fetches from /reminders endpoint)
# - Sensors inherit from CoordinatorEntity to get automatic update management
# - Refreshes data every 30 seconds to keep sensor values current
#
# =============================================================================

import logging
import aiohttp  # type: ignore
from .helpers import get_api_session as async_get_clientsession
from datetime import datetime, timedelta, timezone
from homeassistant.components.sensor import SensorEntity  # type: ignore
from homeassistant.const import CONF_URL  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.config_entries import ConfigEntry  # type: ignore
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, CoordinatorEntity, UpdateFailed  # type: ignore
from . import DOMAIN
from .helpers import (
    fetch_all_reminders,
    get_entry_url,
    local_period_boundaries,
    normalize_api_url,
    parse_backend_datetime,
)

_LOGGER = logging.getLogger(__name__)


def _period_boundaries(hass):
    """Use Home Assistant's configured timezone for day/week sensor windows."""
    return local_period_boundaries(
        getattr(getattr(hass, "config", None), "time_zone", "UTC")
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """
    Set up sensor entities for the KeepUp Reminder integration.
    
    This function:
    1. Creates a DataUpdateCoordinator to fetch reminder data periodically
    2. Creates system-wide sensors (total, overdue, due today, etc.)
    3. Creates per-person sensors
    4. Creates per-tag sensors
    5. Registers all entities with Home Assistant
    
    Args:
        hass: The Home Assistant instance
        entry: The configuration entry for this integration
        async_add_entities: Callback to register entities with Home Assistant
    """
    api_url = get_entry_url(entry, "http://localhost:11446")
    people_url = await normalize_api_url(api_url, '/people', hass)
    tags_url = await normalize_api_url(api_url, '/tags', hass)
    reminders_url = await normalize_api_url(api_url, '/reminders', hass)
    
    # Create coordinator for managing data updates
    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="keepup_sensor",
        update_method=lambda: fetch_people_tags_and_reminders(hass, people_url, tags_url, reminders_url),
        update_interval=timedelta(seconds=30),  # Update every 30 seconds
    )
    
    # Store coordinator in hass data for entities to access without clobbering
    # other platform data for the same config entry.
    hass.data.setdefault(DOMAIN, {})
    entry_data = hass.data[DOMAIN].setdefault(entry.entry_id, {})
    entry_data["sensor_coordinator"] = coordinator
    
    # Initial data fetch
    await coordinator.async_config_entry_first_refresh()
    
    # Create system-wide sensors
    system_sensors = [
        KeepUpSystemSensor(coordinator, "total_reminders", "Total Reminders", "mdi:format-list-numbered"),
        KeepUpSystemSensor(coordinator, "overdue_reminders", "Overdue Reminders", "mdi:alert"),
        KeepUpSystemSensor(coordinator, "upcoming_reminders", "Upcoming Reminders", "mdi:calendar-clock"),
        KeepUpSystemSensor(coordinator, "due_today", "Due Today", "mdi:calendar-today"),
        KeepUpSystemSensor(coordinator, "due_this_week", "Due This Week", "mdi:calendar-week"),
        KeepUpSystemSensor(coordinator, "high_priority", "High Priority", "mdi:priority-high"),
        KeepUpSystemSensor(coordinator, "completed_today", "Completed Today", "mdi:check-circle"),
    ]
    
    # Create person-based sensors
    person_sensors = []
    known_people = set()
    if coordinator.data and "people" in coordinator.data:
        for person in coordinator.data["people"]:
            known_people.add(str(person.get("id")))
            person_sensors.extend([
                KeepUpPersonSensor(coordinator, person, "overdue", f"{person['name']} Overdue", "mdi:alert"),
                KeepUpPersonSensor(coordinator, person, "due_today", f"{person['name']} Due Today", "mdi:calendar-today"),
                KeepUpPersonSensor(coordinator, person, "due_this_week", f"{person['name']} Due This Week", "mdi:calendar-week"),
                KeepUpPersonSensor(coordinator, person, "total", f"{person['name']} Total", "mdi:format-list-numbered"),
            ])
    
    # Create tag-based sensors
    tag_sensors = []
    known_tags = set()
    if coordinator.data and "tags" in coordinator.data:
        for tag in coordinator.data["tags"]:
            known_tags.add(str(tag.get("id")))
            tag_sensors.extend([
                KeepUpTagSensor(coordinator, tag, "overdue", f"{tag['name']} Overdue", "mdi:alert"),
                KeepUpTagSensor(coordinator, tag, "due_today", f"{tag['name']} Due Today", "mdi:calendar-today"),
                KeepUpTagSensor(coordinator, tag, "due_this_week", f"{tag['name']} Due This Week", "mdi:calendar-week"),
                KeepUpTagSensor(coordinator, tag, "total", f"{tag['name']} Total", "mdi:format-list-numbered"),
            ])
    
    filter_sensors = [
        KeepUpFilterSensor(coordinator, "person", person)
        for person in (coordinator.data or {}).get("people", [])
    ] + [
        KeepUpFilterSensor(coordinator, "tag", tag)
        for tag in (coordinator.data or {}).get("tags", [])
    ]

    all_sensors = system_sensors + person_sensors + tag_sensors + filter_sensors
    async_add_entities(all_sensors, update_before_add=True)

    async def sync_dynamic_sensors():
        data = coordinator.data or {}
        new_entities = []
        for person in data.get("people", []):
            pid = str(person.get("id"))
            if pid not in known_people:
                known_people.add(pid)
                new_entities.extend([
                    KeepUpPersonSensor(coordinator, person, "overdue", f"{person['name']} Overdue", "mdi:alert"),
                    KeepUpPersonSensor(coordinator, person, "due_today", f"{person['name']} Due Today", "mdi:calendar-today"),
                    KeepUpPersonSensor(coordinator, person, "due_this_week", f"{person['name']} Due This Week", "mdi:calendar-week"),
                    KeepUpPersonSensor(coordinator, person, "total", f"{person['name']} Total", "mdi:format-list-numbered"),
                ])
                new_entities.append(KeepUpFilterSensor(coordinator, "person", person))
        for tag in data.get("tags", []):
            tid = str(tag.get("id"))
            if tid not in known_tags:
                known_tags.add(tid)
                new_entities.extend([
                    KeepUpTagSensor(coordinator, tag, "overdue", f"{tag['name']} Overdue", "mdi:alert"),
                    KeepUpTagSensor(coordinator, tag, "due_today", f"{tag['name']} Due Today", "mdi:calendar-today"),
                    KeepUpTagSensor(coordinator, tag, "due_this_week", f"{tag['name']} Due This Week", "mdi:calendar-week"),
                    KeepUpTagSensor(coordinator, tag, "total", f"{tag['name']} Total", "mdi:format-list-numbered"),
                ])
                new_entities.append(KeepUpFilterSensor(coordinator, "tag", tag))
        if new_entities:
            _LOGGER.info("[sensor] Adding %d new sensor entities", len(new_entities))
            async_add_entities(new_entities, update_before_add=True)

    def handle_coordinator_update():
        hass.async_create_task(sync_dynamic_sensors())

    remover = coordinator.async_add_listener(handle_coordinator_update)
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})["sensor_entity_sync"] = remover


class KeepUpFilterSensor(CoordinatorEntity, SensorEntity):
    """Stable person/tag identity entity for blueprint entity selectors."""

    def __init__(self, coordinator, filter_type, item):
        super().__init__(coordinator)
        self._filter_type = filter_type
        self._item_id = item["id"]
        self._item_name = item["name"]
        self._attr_name = f"KeepUp {filter_type.title()} Filter: {self._item_name}"
        self._attr_unique_id = f"keepup_filter_{filter_type}_{self._item_id}"
        self._attr_icon = "mdi:account-filter" if filter_type == "person" else "mdi:tag-filter"

    @property
    def state(self):
        return self._item_name

    @property
    def available(self):
        data = self.coordinator.data or {}
        collection = "people" if self._filter_type == "person" else "tags"
        return any(
            str(item.get("id")) == str(self._item_id)
            for item in data.get(collection, [])
        )

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"{self._filter_type}_filter_{self._item_id}")},
            "name": self._attr_name,
            "manufacturer": "KeepUp Reminder",
            "model": f"KeepUp {self._filter_type.title()} Filter",
        }

    @property
    def extra_state_attributes(self):
        return {
            "keepup_filter_type": self._filter_type,
            "keepup_id": self._item_id,
            "keepup_name": self._item_name,
        }

async def fetch_people_tags_and_reminders(hass, people_url, tags_url, reminders_url):
    """Fetch people, tags, and reminders for the coordinator."""
    _LOGGER.debug(f"[sensor] Fetching data from URLs - People: {people_url}, Tags: {tags_url}, Reminders: {reminders_url}")
    try:
        session = async_get_clientsession(hass)
        # Fetch people
        _LOGGER.debug(f"[sensor] Calling GET {people_url}")
        async with session.get(people_url) as resp:
            _LOGGER.debug(f"[sensor] People response status: {resp.status}")
            if resp.status == 200:
                people = await resp.json()
                if not isinstance(people, list):
                    raise RuntimeError("People endpoint returned a non-list payload")
                _LOGGER.debug(f"[sensor] Retrieved {len(people)} people")
            else:
                error_text = await resp.text()
                raise RuntimeError(f"People fetch returned HTTP {resp.status}: {error_text}")

        # Fetch tags
        _LOGGER.debug(f"[sensor] Calling GET {tags_url}")
        async with session.get(tags_url) as resp:
            _LOGGER.debug(f"[sensor] Tags response status: {resp.status}")
            if resp.status == 200:
                tags = await resp.json()
                if not isinstance(tags, list):
                    raise RuntimeError("Tags endpoint returned a non-list payload")
                _LOGGER.debug(f"[sensor] Retrieved {len(tags)} tags")
            else:
                error_text = await resp.text()
                raise RuntimeError(f"Tags fetch returned HTTP {resp.status}: {error_text}")

        # Fetch all reminders
        _LOGGER.debug(f"[sensor] Calling GET {reminders_url}")
        reminders = await fetch_all_reminders(
            hass, reminders_url, raise_on_error=True
        )

        # Fetch reminders for each person
        person_reminders = {}
        for person in people:
            person_params = {"person_ids": str(person['id'])}
            _LOGGER.debug(f"[sensor] Fetching reminders for person {person['id']} ({person.get('name', 'N/A')})")
            person_reminders[person['id']] = await fetch_all_reminders(
                hass, reminders_url, person_params, raise_on_error=True
            )

        # Fetch reminders for each tag
        tag_reminders = {}
        for tag in tags:
            tag_params = {"tag_ids": str(tag['id'])}
            _LOGGER.debug(f"[sensor] Fetching reminders for tag {tag['id']} ({tag.get('name', 'N/A')})")
            tag_reminders[tag['id']] = await fetch_all_reminders(
                hass, reminders_url, tag_params, raise_on_error=True
            )

        _LOGGER.debug(f"[sensor] Fetch complete - {len(people)} people, {len(tags)} tags, {len(reminders)} total reminders")
        return {
            "people": people,
            "tags": tags,
            "reminders": reminders,
            "person_reminders": person_reminders,
            "tag_reminders": tag_reminders,
        }
    except Exception as e:
        _LOGGER.error(f"Failed to fetch people, tags and reminders: {e}", exc_info=True)
        raise UpdateFailed(f"Failed to fetch KeepUp sensor data: {e}") from e

class KeepUpSystemSensor(CoordinatorEntity, SensorEntity):
    """System-wide reminder sensors."""
    
    def __init__(self, coordinator, sensor_type, name, icon):
        super().__init__(coordinator)
        self._sensor_type = sensor_type
        self._attr_name = f"KeepUp {name}"
        self._attr_unique_id = f"keepup_system_{sensor_type}"
        self._attr_icon = icon
        self._state = 0

    @property
    def state(self):
        reminders = (self.coordinator.data or {}).get("reminders", [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(self.hass)
        if self._sensor_type == "total_reminders":
            return sum(1 for reminder in reminders if not reminder.get("completed"))
        if self._sensor_type == "overdue_reminders":
            return sum(1 for reminder in reminders if self._is_overdue(reminder, now))
        if self._sensor_type == "upcoming_reminders":
            return sum(1 for reminder in reminders if self._is_upcoming(reminder, now))
        if self._sensor_type == "due_today":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, today_start, today_end))
        if self._sensor_type == "due_this_week":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, week_start, week_end))
        if self._sensor_type == "high_priority":
            return sum(1 for reminder in reminders if reminder.get("priority") == "high" and not reminder.get("completed"))
        if self._sensor_type == "completed_today":
            return sum(
                len(self._completed_times_between(reminder, today_start, today_end))
                for reminder in reminders
            )
        return 0

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System"
        }

    @property
    def extra_state_attributes(self):
        """Return additional state attributes."""
        if not self.coordinator.data or "reminders" not in self.coordinator.data:
            return {}
        
        reminders = self.coordinator.data["reminders"]
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        
        if self._sensor_type == "overdue_reminders":
            overdue = [r for r in reminders if self._is_overdue(r, now)]
            return {
                "overdue_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in overdue[:50]],  # Top 50
                "count": len(overdue)
            }
        elif self._sensor_type == "upcoming_reminders":
            upcoming = [r for r in reminders if self._is_upcoming(r, now)]
            return {
                "upcoming_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in upcoming[:10]],  # Top 10
                "count": len(upcoming)
            }
        elif self._sensor_type == "high_priority":
            high_priority = [r for r in reminders if r.get("priority") == "high" and not r.get("completed")]
            return {
                "high_priority_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date")} for r in high_priority[:10]],  # Top 10
                "count": len(high_priority)
            }
        elif self._sensor_type == "due_today":
            due_today = [r for r in reminders if self._is_due_between(r, today_start, today_end)]
            return {
                "due_today_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_today[:10]],  # Top 10
                "count": len(due_today)
            }
        elif self._sensor_type == "due_this_week":
            due_this_week = [r for r in reminders if self._is_due_between(r, week_start, week_end)]
            return {
                "due_this_week_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_this_week[:10]],  # Top 10
                "count": len(due_this_week)
            }
        elif self._sensor_type == "total_reminders":
            active = [r for r in reminders if not r.get("completed")]
            return {
                "active_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in active[:10]],  # Top 10
                "count": len(active)
            }
        elif self._sensor_type == "completed_today":
            completed_today = [
                (reminder, completed_at)
                for reminder in reminders
                for completed_at in self._completed_times_between(
                    reminder, today_start, today_end
                )
            ]
            return {
                "completed_today_reminders": [
                    {
                        "id": reminder["id"],
                        "title": reminder["title"],
                        "completed_at": completed_at.isoformat(),
                    }
                    for reminder, completed_at in completed_today[:10]
                ],
                "count": len(completed_today),
            }
        
        return {}

    def _is_overdue(self, reminder, now):
        """Check if reminder is overdue."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return due_dt < now
        except (TypeError, ValueError, OverflowError):
            return False

    def _is_upcoming(self, reminder, now):
        """Check if reminder is upcoming (due within 24 hours)."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            tomorrow = now + timedelta(days=1)
            return now <= due_dt <= tomorrow
        except (TypeError, ValueError, OverflowError):
            return False

    async def async_update(self):
        """Update the sensor state."""
        if not self.coordinator.data or "reminders" not in self.coordinator.data:
            self._state = 0
            return
        
        reminders = self.coordinator.data["reminders"]
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        
        if self._sensor_type == "total_reminders":
            self._state = len([r for r in reminders if not r.get("completed")])
        elif self._sensor_type == "overdue_reminders":
            self._state = sum(1 for r in reminders if self._is_overdue(r, now))
        elif self._sensor_type == "upcoming_reminders":
            self._state = sum(1 for r in reminders if self._is_upcoming(r, now))
        elif self._sensor_type == "due_today":
            self._state = sum(1 for r in reminders if self._is_due_between(r, today_start, today_end))
        elif self._sensor_type == "due_this_week":
            self._state = sum(1 for r in reminders if self._is_due_between(r, week_start, week_end))
        elif self._sensor_type == "high_priority":
            self._state = sum(1 for r in reminders if r.get("priority") == "high" and not r.get("completed"))
        elif self._sensor_type == "completed_today":
            self._state = sum(
                len(self._completed_times_between(reminder, today_start, today_end))
                for reminder in reminders
            )

    def _is_due_between(self, reminder, start, end):
        """Check if reminder is due between start and end times."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return start <= due_dt < end
        except (TypeError, ValueError, OverflowError):
            return False

    def _completed_times_between(self, reminder, start, end):
        """Return unique completion instants in the requested interval."""
        values = [
            item.get("completed_at")
            for item in (reminder.get("completions") or [])
            if isinstance(item, dict) and item.get("completed_at")
        ]
        if reminder.get("completed") and reminder.get("completed_at"):
            values.append(reminder["completed_at"])

        matches = {}
        for value in values:
            try:
                completed_at = parse_backend_datetime(value)
                if completed_at is None:
                    continue
                if completed_at.tzinfo is None:
                    completed_at = completed_at.replace(tzinfo=timezone.utc)
                instant = completed_at.astimezone(timezone.utc)
                if start <= instant < end:
                    matches[instant] = instant
            except (TypeError, ValueError, OverflowError):
                continue
        return sorted(matches.values())

class KeepUpPersonSensor(CoordinatorEntity, SensorEntity):
    """Person-specific reminder sensors."""
    
    def __init__(self, coordinator, person, sensor_type, name, icon):
        super().__init__(coordinator)
        self._person = person
        self._sensor_type = sensor_type
        self._attr_name = f"KeepUp {name}"
        self._attr_unique_id = f"keepup_person_{person['id']}_{sensor_type}"
        self._attr_icon = icon
        self._state = 0

    @property
    def state(self):
        data = self.coordinator.data or {}
        reminders = data.get("person_reminders", {}).get(self._person["id"], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(self.hass)
        if self._sensor_type == "overdue":
            return sum(1 for reminder in reminders if self._is_overdue(reminder, now))
        if self._sensor_type == "due_today":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, today_start, today_end))
        if self._sensor_type == "due_this_week":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, week_start, week_end))
        if self._sensor_type == "total":
            return sum(1 for reminder in reminders if not reminder.get("completed"))
        return 0

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"person_{self._person['id']}")},
            "name": f"KeepUp {self._person['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Person"
        }

    @property
    def extra_state_attributes(self):
        """Return additional state attributes."""
        if not self.coordinator.data or "person_reminders" not in self.coordinator.data:
            return {}
        
        reminders = self.coordinator.data["person_reminders"].get(self._person['id'], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        
        if self._sensor_type == "overdue":
            overdue = [r for r in reminders if self._is_overdue(r, now)]
            return {
                "overdue_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in overdue[:50]],  # Top 50
                "count": len(overdue)
            }
        elif self._sensor_type == "due_today":
            due_today = [r for r in reminders if self._is_due_between(r, today_start, today_end)]
            return {
                "due_today_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_today[:10]],  # Top 10
                "count": len(due_today)
            }
        elif self._sensor_type == "due_this_week":
            due_this_week = [r for r in reminders if self._is_due_between(r, week_start, week_end)]
            return {
                "due_this_week_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_this_week[:10]],  # Top 10
                "count": len(due_this_week)
            }
        elif self._sensor_type == "total":
            active = [r for r in reminders if not r.get("completed")]
            return {
                "active_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in active[:10]],  # Top 10
                "count": len(active)
            }
        
        return {}

    async def async_update(self):
        """Update the sensor state."""
        if not self.coordinator.data or "person_reminders" not in self.coordinator.data:
            self._state = 0
            return
        
        reminders = self.coordinator.data["person_reminders"].get(self._person['id'], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        
        if self._sensor_type == "overdue":
            self._state = sum(1 for r in reminders if self._is_overdue(r, now))
        elif self._sensor_type == "due_today":
            self._state = sum(1 for r in reminders if self._is_due_between(r, today_start, today_end))
        elif self._sensor_type == "due_this_week":
            self._state = sum(1 for r in reminders if self._is_due_between(r, week_start, week_end))
        elif self._sensor_type == "total":
            self._state = len([r for r in reminders if not r.get("completed")])

    def _is_overdue(self, reminder, now):
        """Check if reminder is overdue."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return due_dt < now
        except (TypeError, ValueError, OverflowError):
            return False

    def _is_due_between(self, reminder, start, end):
        """Check if reminder is due between start and end times."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return start <= due_dt < end
        except (TypeError, ValueError, OverflowError):
            return False

class KeepUpTagSensor(CoordinatorEntity, SensorEntity):
    """Tag-specific reminder sensors."""
    
    def __init__(self, coordinator, tag, sensor_type, name, icon):
        super().__init__(coordinator)
        self._tag = tag
        self._sensor_type = sensor_type
        self._attr_name = f"KeepUp {name}"
        self._attr_unique_id = f"keepup_tag_{tag['id']}_{sensor_type}"
        self._attr_icon = icon
        self._state = 0

    @property
    def state(self):
        data = self.coordinator.data or {}
        reminders = data.get("tag_reminders", {}).get(self._tag["id"], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(self.hass)
        if self._sensor_type == "overdue":
            return sum(1 for reminder in reminders if self._is_overdue(reminder, now))
        if self._sensor_type == "due_today":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, today_start, today_end))
        if self._sensor_type == "due_this_week":
            return sum(1 for reminder in reminders if self._is_due_between(reminder, week_start, week_end))
        if self._sensor_type == "total":
            return sum(1 for reminder in reminders if not reminder.get("completed"))
        return 0

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"tag_{self._tag['id']}")},
            "name": f"KeepUp {self._tag['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Tag"
        }

    @property
    def extra_state_attributes(self):
        """Return additional state attributes."""
        if not self.coordinator.data or "tag_reminders" not in self.coordinator.data:
            return {}
        
        reminders = self.coordinator.data["tag_reminders"].get(self._tag['id'], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        
        if self._sensor_type == "overdue":
            overdue = [r for r in reminders if self._is_overdue(r, now)]
            return {
                "overdue_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in overdue[:50]],  # Top 50
                "count": len(overdue)
            }
        elif self._sensor_type == "due_today":
            due_today = [r for r in reminders if self._is_due_between(r, today_start, today_end)]
            return {
                "due_today_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_today[:10]],  # Top 10
                "count": len(due_today)
            }
        elif self._sensor_type == "due_this_week":
            due_this_week = [r for r in reminders if self._is_due_between(r, week_start, week_end)]
            return {
                "due_this_week_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in due_this_week[:10]],  # Top 10
                "count": len(due_this_week)
            }
        elif self._sensor_type == "total":
            active = [r for r in reminders if not r.get("completed")]
            return {
                "active_reminders": [{"id": r["id"], "title": r["title"], "due_date": r.get("due_date"), "priority": r.get("priority")} for r in active[:10]],  # Top 10
                "count": len(active)
            }
        
        return {}

    async def async_update(self):
        """Update the sensor state."""
        if not self.coordinator.data or "tag_reminders" not in self.coordinator.data:
            self._state = 0
            return
        reminders = self.coordinator.data["tag_reminders"].get(self._tag['id'], [])
        now, today_start, today_end, week_start, week_end = _period_boundaries(
            self.hass
        )
        if self._sensor_type == "overdue":
            self._state = sum(1 for r in reminders if self._is_overdue(r, now))
        elif self._sensor_type == "due_today":
            self._state = sum(1 for r in reminders if self._is_due_between(r, today_start, today_end))
        elif self._sensor_type == "due_this_week":
            self._state = sum(1 for r in reminders if self._is_due_between(r, week_start, week_end))
        elif self._sensor_type == "total":
            self._state = len([r for r in reminders if not r.get("completed")])

    def _is_overdue(self, reminder, now):
        """Check if reminder is overdue."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return due_dt < now
        except (TypeError, ValueError, OverflowError):
            return False

    def _is_due_between(self, reminder, start, end):
        """Check if reminder is due between start and end times."""
        if reminder.get("completed"):
            return False
        due_date = reminder.get("due_date")
        if not due_date:
            return False
        try:
            due_dt = parse_backend_datetime(due_date)
            if due_dt is None:
                return False
            return start <= due_dt < end
        except (TypeError, ValueError, OverflowError):
            return False

 
