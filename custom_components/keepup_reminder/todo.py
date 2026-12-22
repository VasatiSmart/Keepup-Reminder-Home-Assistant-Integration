# =============================================================================
# KEEPUP REMINDER - HOME ASSISTANT TODO PLATFORM
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Creates todo list entities for Home Assistant
# - Provides per-person todo lists (all reminders for that person)
# - Provides per-tag todo lists (all reminders with that tag)
# - Creates special summary todo lists:
#   * Recent Reminders: Recently created/modified reminders
#   * Upcoming Reminders: Reminders due soon (next 7 days)
#   * Random Reminders: Randomly ordered list of all incomplete reminders
# - Creates randomized lists per person and per tag
# - Supports adding, editing, deleting, and completing reminders from writable person/tag todo lists
# - Syncs with the KeepUp backend for real-time updates
#
# KEY FEATURES:
# - Dynamic entity creation based on people and tags in the backend
# - Bi-directional sync: Changes in Home Assistant update the backend
# - Randomization: Shuffle reminder order to encourage variety
# - Filtering: Multiple ways to view reminders (by person, tag, status)
# - Update interval: Refreshes every 30 seconds from backend
#
# =============================================================================

"""
Home Assistant platform for tag-based and person-based todo lists from KeepUp Reminder backend.
Each tag and person gets their own todo list entity.
"""
import logging
import asyncio
import aiohttp  # type: ignore
from datetime import timedelta, datetime, timezone
from homeassistant.components.todo import TodoListEntity, TodoItem, TodoListEntityFeature  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.config_entries import ConfigEntry  # type: ignore
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, CoordinatorEntity  # type: ignore
import random
from . import DOMAIN
from .helpers import (
    fetch_all_reminders,
    get_entry_url,
    normalize_api_url,
    parse_backend_datetime,
    reminder_assignment_ids,
)
from .helpers import get_api_session as async_get_clientsession

_LOGGER = logging.getLogger(__name__)


def _serialize_todo_due(due):
    """Normalize a Home Assistant todo due value into backend-friendly ISO text."""
    if due is None:
        return None
    if isinstance(due, datetime):
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        else:
            due = due.astimezone(timezone.utc)
        return due.isoformat()
    if hasattr(due, "isoformat"):
        return due.isoformat()
    return str(due)


def _find_reminder_by_uid(reminders, uid):
    """Find the reminder with the matching backend id in a reminder list."""
    for reminder in reminders or []:
        if str(reminder.get("id")) == str(uid):
            return reminder
    return None


async def _require_todo_status(resp, expected, operation):
    """Raise instead of treating an unsuccessful backend write as success."""
    if resp.status != expected:
        error_text = await resp.text()
        raise RuntimeError(
            f"Failed to {operation}: HTTP {resp.status} - {error_text}"
        )


def _merge_context_ids(existing_ids, fallback_id):
    """Keep existing IDs, and ensure the current entity context id stays included."""
    merged = []
    seen = set()
    for value in list(existing_ids or []):
        key = str(value)
        if key not in seen:
            seen.add(key)
            merged.append(value)
    if fallback_id is not None:
        key = str(fallback_id)
        if key not in seen:
            merged.append(fallback_id)
    return merged


def _build_reminder_payload(item: TodoItem, *, existing=None, tag_id=None, person_id=None):
    """Build a backend reminder payload from a Home Assistant todo item."""
    existing = existing or {}
    return {
        "title": item.summary,
        "description": item.description or "",
        "due_date": _serialize_todo_due(item.due),
        "color": existing.get("color", "#FF6F1F"),
        "priority": existing.get("priority", "normal"),
        "is_recurring": existing.get("is_recurring", False),
        "rrule": existing.get("rrule", ""),
        "completed": item.status == "completed",
        "tag_ids": _merge_context_ids(
            reminder_assignment_ids(existing, "tags"), tag_id
        ),
        "person_ids": _merge_context_ids(
            reminder_assignment_ids(existing, "people"), person_id
        ),
    }


def _deserialize_todo_due(value):
    """Convert backend due text into a Home Assistant-friendly datetime."""
    return parse_backend_datetime(value)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """
    Set up the KeepUp Reminder todo platform.
    
    This function:
    1. Creates a DataUpdateCoordinator to fetch data from the KeepUp backend
    2. Creates todo list entities for each person (their reminders)
    3. Creates todo list entities for each tag (reminders with that tag)
    4. Creates special summary lists (recent, upcoming, random)
    5. Creates randomized lists per person and per tag
    6. Registers all entities with Home Assistant
    
    Args:
        hass: The Home Assistant instance
        entry: The configuration entry for this integration
        async_add_entities: Callback to register entities with Home Assistant
    """
    api_url = get_entry_url(entry, 'http://localhost:11446')
    tags_url = await normalize_api_url(api_url, '/tags', hass)
    people_url = await normalize_api_url(api_url, '/people', hass)
    reminders_url = await normalize_api_url(api_url, '/reminders', hass)
    
    # Create coordinator for managing data updates
    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="keepup_todo",
        update_method=lambda: fetch_tags_people_and_reminders(hass, tags_url, people_url, reminders_url),
        update_interval=timedelta(seconds=30),  # Update every 30 seconds
    )
    
    # Store coordinator in hass data for entities to access without clobbering
    # data written by other platforms for the same config entry.
    hass.data.setdefault(DOMAIN, {})
    entry_data = hass.data[DOMAIN].setdefault(entry.entry_id, {})
    entry_data["coordinator"] = coordinator
    
    # Initial data fetch
    await coordinator.async_config_entry_first_refresh()
    
    # Create entities for each tag and person
    entities = []
    known_people = set()
    known_tags = set()
    if coordinator.data:
        # Create tag-based entities
        if "tags" in coordinator.data:
            for tag in coordinator.data["tags"]:
                known_tags.add(str(tag.get("id")))
                entities.append(TagTodoListEntity(coordinator, tag, reminders_url))
        
        # Create person-based entities
        if "people" in coordinator.data:
            for person in coordinator.data["people"]:
                known_people.add(str(person.get("id")))
                entities.append(PersonTodoListEntity(coordinator, person, reminders_url))
    
    # Add stats todo lists
    recent_list = RecentRemindersTodoList(coordinator, reminders_url)
    upcoming_list = UpcomingRemindersTodoList(coordinator, reminders_url)
    random_list = RandomRemindersTodoList(reminders_url)
    
    # Add individual random lists for each person and tag
    person_random_lists = []
    tag_random_lists = []
    
    if coordinator.data:
        # Create random lists for each person
        if "people" in coordinator.data:
            for person in coordinator.data["people"]:
                person_random = PersonRandomRemindersTodoList(reminders_url, person)
                person_random_lists.append(person_random)
        
        # Create random lists for each tag
        if "tags" in coordinator.data:
            for tag in coordinator.data["tags"]:
                tag_random = TagRandomRemindersTodoList(reminders_url, tag)
                tag_random_lists.append(tag_random)
    
    # Initialize stats lists with data
    # Ensure these entity-like objects have `hass` set before they perform HTTP calls
    for obj in (recent_list, upcoming_list, random_list):
        setattr(obj, 'hass', hass)
    for pr in person_random_lists:
        setattr(pr, 'hass', hass)
    for tr in tag_random_lists:
        setattr(tr, 'hass', hass)

    await recent_list.async_update()
    await upcoming_list.async_update()
    await random_list.update_random()
    
    # Initialize individual random lists
    for person_random in person_random_lists:
        await person_random.update_random()
    for tag_random in tag_random_lists:
        await tag_random.update_random()
    
    # Store entities in hass data for service access
    all_entities = entities + [recent_list, upcoming_list, random_list] + person_random_lists + tag_random_lists
    entry_data["entities"] = all_entities
    
    async_add_entities(all_entities, update_before_add=True)

    async def _sync_dynamic_entities():
        data = coordinator.data or {}
        new_entities = []
        for tag in data.get("tags", []):
            tid = str(tag.get("id"))
            if tid not in known_tags:
                known_tags.add(tid)
                tag_entity = TagTodoListEntity(coordinator, tag, reminders_url)
                tag_random = TagRandomRemindersTodoList(reminders_url, tag)
                setattr(tag_random, 'hass', hass)
                await tag_random.update_random()
                new_entities.extend([tag_entity, tag_random])
        for person in data.get("people", []):
            pid = str(person.get("id"))
            if pid not in known_people:
                known_people.add(pid)
                person_entity = PersonTodoListEntity(coordinator, person, reminders_url)
                person_random = PersonRandomRemindersTodoList(reminders_url, person)
                setattr(person_random, 'hass', hass)
                await person_random.update_random()
                new_entities.extend([person_entity, person_random])
        if new_entities:
            entry_data["entities"].extend(new_entities)
            _LOGGER.info("[todo] Adding %d new todo entities", len(new_entities))
            async_add_entities(new_entities, update_before_add=True)

    def sync_dynamic_entities():
        hass.async_create_task(_sync_dynamic_entities())

    remover = coordinator.async_add_listener(sync_dynamic_entities)
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})["todo_entity_sync"] = remover
    
    async def handle_update_random_reminders(call):
        """Handle the update_random_reminders service call."""
        person_id = call.data.get("person_id")
        tag_id = call.data.get("tag_id")
        
        # Debug: Log available entities
        entities = entry_data.get("entities", [])
        _LOGGER.debug(f"Available entities: {[e.unique_id for e in entities]}")
        
        if person_id:
            # Update specific person's random list
            target_id = f"keepup_person_random_reminders_todo_{person_id}"
            _LOGGER.debug(f"Looking for person random list with ID: {target_id}")
            for entity in entities:
                if (getattr(entity, 'unique_id', None) == target_id and hasattr(entity, 'update_random')):
                    _LOGGER.debug("Found person random list candidate: %s (hass=%s)", target_id, getattr(entity, 'hass', None))
                    if getattr(entity, 'hass', None) is None:
                        _LOGGER.warning("Entity %s not initialised (hass is None); skipping update", target_id)
                        continue
                    _LOGGER.debug("Updating person random list %s", target_id)
                    await entity.update_random()
                    if hasattr(entity, 'async_write_ha_state') and getattr(entity, 'hass', None) is not None:
                        res = entity.async_write_ha_state()
                        if res is not None:
                            await res
                    return
            _LOGGER.error(f"Person random reminders todo list not found for person_id: {person_id}")
        elif tag_id:
            # Update specific tag's random list
            target_id = f"keepup_tag_random_reminders_todo_{tag_id}"
            _LOGGER.debug(f"Looking for tag random list with ID: {target_id}")
            for entity in entities:
                if (getattr(entity, 'unique_id', None) == target_id and hasattr(entity, 'update_random')):
                    _LOGGER.debug("Found tag random list candidate: %s (hass=%s)", target_id, getattr(entity, 'hass', None))
                    if getattr(entity, 'hass', None) is None:
                        _LOGGER.warning("Entity %s not initialised (hass is None); skipping update", target_id)
                        continue
                    _LOGGER.debug("Updating tag random list %s", target_id)
                    await entity.update_random()
                    if hasattr(entity, 'async_write_ha_state') and getattr(entity, 'hass', None) is not None:
                        res = entity.async_write_ha_state()
                        if res is not None:
                            await res
                    return
            _LOGGER.error(f"Tag random reminders todo list not found for tag_id: {tag_id}")
        else:
            # Update global random list (existing behavior)
            target_id = "keepup_random_reminders_todo"
            _LOGGER.debug(f"Looking for global random list with ID: {target_id}")
            random_list = None
            for entity in entities:
                if getattr(entity, 'unique_id', None) == target_id:
                    random_list = entity
                    break

            if random_list and hasattr(random_list, 'update_random'):
                _LOGGER.debug("Found global random list candidate: %s (hass=%s)", target_id, getattr(random_list, 'hass', None))
                if getattr(random_list, 'hass', None) is None:
                    _LOGGER.warning("Global random list entity not initialised; skipping update")
                else:
                    _LOGGER.debug("Updating global random list %s", target_id)
                    await random_list.update_random()
                    if hasattr(random_list, 'async_write_ha_state') and getattr(random_list, 'hass', None) is not None:
                        res = random_list.async_write_ha_state()
                        if res is not None:
                            await res
            else:
                _LOGGER.error("Random reminders todo list not found or does not have update_random method")
    hass.services.async_register(
        DOMAIN,
        "update_random_reminders",
        handle_update_random_reminders
    )

async def fetch_tags_people_and_reminders(hass, tags_url, people_url, reminders_url):
    """Fetch tags, people, and their reminders for the coordinator."""
    _LOGGER.debug(f"[todo] Fetching data from URLs - Tags: {tags_url}, People: {people_url}, Reminders: {reminders_url}")
    try:
        session = async_get_clientsession(hass)

        # Fetch tags
        _LOGGER.debug(f"[todo] Calling GET {tags_url}")
        async with session.get(tags_url) as resp:
            _LOGGER.debug(f"[todo] Tags response status: {resp.status}")
            if resp.status == 200:
                tags = await resp.json()
                _LOGGER.debug(f"[todo] Retrieved {len(tags)} tags")
            else:
                error_text = await resp.text()
                raise RuntimeError(f"Tags request failed: HTTP {resp.status} - {error_text}")

        # Fetch people
        _LOGGER.debug(f"[todo] Calling GET {people_url}")
        async with session.get(people_url) as resp:
            _LOGGER.debug(f"[todo] People response status: {resp.status}")
            if resp.status == 200:
                people = await resp.json()
                _LOGGER.debug(f"[todo] Retrieved {len(people)} people")
            else:
                error_text = await resp.text()
                raise RuntimeError(f"People request failed: HTTP {resp.status} - {error_text}")

        # Fetch reminders for each tag
        tag_reminders = {}
        for tag in tags:
            tag_params = {"tag_ids": str(tag['id'])}
            _LOGGER.debug(f"[todo] Fetching reminders for tag {tag['id']} ({tag.get('name', 'N/A')})")
            tag_specific = await fetch_all_reminders(
                hass, reminders_url, tag_params, raise_on_error=True
            )
            tag_reminders[tag['id']] = tag_specific

        # Fetch reminders for each person
        person_reminders = {}
        for person in people:
            person_params = {"person_ids": str(person['id'])}
            _LOGGER.debug(f"[todo] Fetching reminders for person {person['id']} ({person.get('name', 'N/A')})")
            person_specific = await fetch_all_reminders(
                hass, reminders_url, person_params, raise_on_error=True
            )
            person_reminders[person['id']] = person_specific

        _LOGGER.debug(f"[todo] Fetch complete - {len(tags)} tags, {len(people)} people")
        return {"tags": tags, "people": people, "tag_reminders": tag_reminders, "person_reminders": person_reminders}
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError) as e:
        _LOGGER.error(f"Failed to fetch tags, people and reminders: {e}", exc_info=True)
        raise RuntimeError("KeepUp backend fetch failed") from e

class TagTodoListEntity(CoordinatorEntity, TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )

    def __init__(self, coordinator: DataUpdateCoordinator, tag, reminders_url):
        super().__init__(coordinator)
        self._attr_should_poll = False
        self._tag = tag
        self._reminders_url = reminders_url
        self._attr_name = f"{tag['name']} To-Do"
        self._attr_unique_id = f"keepup_tag_todo_{tag['id']}"
        self._attr_icon = "mdi:tag"

    @property
    def device_info(self):
        """Group each tag's todo list under their individual device."""
        return {
            "identifiers": {(DOMAIN, f"tag_{self._tag['id']}")},
            "name": f"KeepUp {self._tag['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Tag"
        }

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Return the current list of TodoItem objects for this tag."""
        if self.coordinator.data is None:
            return None
        
        reminders = self.coordinator.data.get("tag_reminders", {}).get(self._tag['id'], [])
        items = []
        
        for r in reminders:
            summary = r.get('title', 'Untitled')
            description = r.get('description') or ''
            due_date = r.get('due_date')
            item = TodoItem(
                summary=summary,
                uid=str(r.get('id')),
                status="completed" if r.get('completed') else "needs_action",
                description=description,
                due=_deserialize_todo_due(due_date)
            )
            items.append(item)
        
        return items

    def _current_reminder(self, uid):
        """Look up the backend reminder represented by a todo item."""
        reminders = self.coordinator.data.get("tag_reminders", {}).get(self._tag['id'], [])
        return _find_reminder_by_uid(reminders, uid)

    async def async_create_todo_item(self, item: TodoItem):
        """Create a new reminder in the backend."""
        reminder_data = _build_reminder_payload(item, tag_id=self._tag['id'])
        
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(
                self._reminders_url,
                json=reminder_data,
                headers={"Content-Type": "application/json"},
            ) as resp:
                if resp.status == 201:
                    pass
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to create reminder for {self._attr_name}: {resp.status} - {error_text}")
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception creating reminder for {self._attr_name}: {e}")
            raise RuntimeError("Failed to create reminder") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

    async def async_update_todo_item(self, item: TodoItem):
        """Update an existing reminder in the backend."""
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing, tag_id=self._tag['id'])
        
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(
                f"{self._reminders_url}/{item.uid}",
                json=reminder_data,
                headers={"Content-Type": "application/json"},
            ) as resp:
                await _require_todo_status(resp, 200, f"update reminder {item.uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception updating reminder {item.uid} for {self._attr_name}: {e}")
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

    async def async_delete_todo_items(self, uids: list[str]):
        """Delete reminders from the backend."""
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception deleting reminders for {self._attr_name}: {e}")
            raise RuntimeError("Failed to delete reminder") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

class PersonTodoListEntity(CoordinatorEntity, TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )

    def __init__(self, coordinator: DataUpdateCoordinator, person, reminders_url):
        super().__init__(coordinator)
        self._attr_should_poll = False
        self._person = person
        self._reminders_url = reminders_url
        self._attr_name = f"{person['name']} To-Do"
        self._attr_unique_id = f"keepup_person_todo_{person['id']}"
        self._attr_icon = "mdi:account-group"

    @property
    def device_info(self):
        """Group each person's todo list under their individual device."""
        return {
            "identifiers": {(DOMAIN, f"person_{self._person['id']}")},
            "name": f"KeepUp {self._person['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Person"
        }

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Return the current list of TodoItem objects for this person."""
        if self.coordinator.data is None:
            return None
        
        reminders = self.coordinator.data.get("person_reminders", {}).get(self._person['id'], [])
        items = []
        
        for r in reminders:
            summary = r.get('title', 'Untitled')
            description = r.get('description') or ''
            due_date = r.get('due_date')
            item = TodoItem(
                summary=summary,
                uid=str(r.get('id')),
                status="completed" if r.get('completed') else "needs_action",
                description=description,
                due=_deserialize_todo_due(due_date)
            )
            items.append(item)
        
        return items

    def _current_reminder(self, uid):
        """Look up the backend reminder represented by a todo item."""
        reminders = self.coordinator.data.get("person_reminders", {}).get(self._person['id'], [])
        return _find_reminder_by_uid(reminders, uid)

    async def async_create_todo_item(self, item: TodoItem):
        """Create a new reminder in the backend."""
        reminder_data = _build_reminder_payload(item, person_id=self._person['id'])
        
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(
                self._reminders_url,
                json=reminder_data,
                headers={"Content-Type": "application/json"},
            ) as resp:
                if resp.status == 201:
                    pass
                else:
                    error_text = await resp.text()
                    _LOGGER.error(f"Failed to create reminder for {self._attr_name}: {resp.status} - {error_text}")
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception creating reminder for {self._attr_name}: {e}")
            raise RuntimeError("Failed to create reminder") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

    async def async_update_todo_item(self, item: TodoItem):
        """Update an existing reminder in the backend."""
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing, person_id=self._person['id'])
        
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(
                f"{self._reminders_url}/{item.uid}",
                json=reminder_data,
                headers={"Content-Type": "application/json"},
            ) as resp:
                await _require_todo_status(resp, 200, f"update reminder {item.uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception updating reminder {item.uid} for {self._attr_name}: {e}")
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

    async def async_delete_todo_items(self, uids: list[str]):
        """Delete reminders from the backend."""
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception deleting reminders for {self._attr_name}: {e}")
            raise RuntimeError("Failed to delete reminder") from e
        
        # Refresh data
        await self.coordinator.async_request_refresh()

class RecentRemindersTodoList(CoordinatorEntity, TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )
    def __init__(self, coordinator: DataUpdateCoordinator, reminders_url):
        super().__init__(coordinator)
        self._attr_should_poll = False
        self._reminders_url = reminders_url
        self._attr_name = "Recent Reminders"
        self._attr_unique_id = "keepup_recent_reminders_todo"
        self._reminders = []
        # Listen for coordinator updates and update our data
        coordinator.async_add_listener(self._handle_coordinator_update)
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System"
        }
    @property
    def todo_items(self):
        return [TodoItem(
            summary=r.get('title', 'Untitled'),
            uid=str(r.get('id')),
            status="completed" if r.get('completed') else "needs_action",
            description=r.get('description') or '',
            due=_deserialize_todo_due(r.get('due_date'))
        ) for r in self._reminders]

    def _current_reminder(self, uid):
        return _find_reminder_by_uid(self._reminders, uid)

    async def _refresh_after_write(self):
        await self.async_update()

    async def async_create_todo_item(self, item: TodoItem):
        reminder_data = _build_reminder_payload(item)
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 201:
                    _LOGGER.error("Failed to create reminder for %s: %s - %s", self._attr_name, resp.status, await resp.text())
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception creating reminder for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to create reminder") from e
        await self._refresh_after_write()

    async def async_update_todo_item(self, item: TodoItem):
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing)
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(f"{self._reminders_url}/{item.uid}", json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 200:
                    error_text = await resp.text()
                    _LOGGER.error("Failed to update reminder %s for %s: %s - %s", item.uid, self._attr_name, resp.status, error_text)
                    raise RuntimeError(f"Failed to update reminder {item.uid}: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception updating reminder %s for %s: %s", item.uid, self._attr_name, e)
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        await self._refresh_after_write()

    async def async_delete_todo_items(self, uids: list[str]):
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception deleting reminders for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to delete reminder") from e
        await self._refresh_after_write()
    def _handle_coordinator_update(self):
        """Handle coordinator updates by fetching fresh data."""
        # Schedule the async update
        hass = self.coordinator.hass
        hass.async_create_task(self.async_update())
    async def async_update(self):
        """Fetch recent reminders from the dedicated stats endpoint."""
        try:
            session = async_get_clientsession(self.hass)
            # Extract base URL by removing /reminders suffix
            base_url = self._reminders_url.replace('/reminders', '').rstrip('/')
            url = f"{base_url}/stats/recent_reminders?count=10"
            async with session.get(url) as resp:
                if resp.status == 200:
                    self._reminders = await resp.json()
                else:
                    raise RuntimeError(f"Failed to fetch recent reminders: HTTP {resp.status} - {await resp.text()}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception fetching recent reminders: {e}")
            raise RuntimeError("Failed to fetch recent reminders") from e

class UpcomingRemindersTodoList(CoordinatorEntity, TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )
    def __init__(self, coordinator: DataUpdateCoordinator, reminders_url):
        super().__init__(coordinator)
        self._attr_should_poll = False
        self._reminders_url = reminders_url
        self._attr_name = "Upcoming Reminders"
        self._attr_unique_id = "keepup_upcoming_reminders_todo"
        self._reminders = []
        # Listen for coordinator updates and update our data
        coordinator.async_add_listener(self._handle_coordinator_update)
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System"
        }
    @property
    def todo_items(self):
        return [TodoItem(
            summary=r.get('title', 'Untitled'),
            uid=str(r.get('id')),
            status="completed" if r.get('completed') else "needs_action",
            description=r.get('description') or '',
            due=_deserialize_todo_due(r.get('due_date'))
        ) for r in self._reminders]

    def _current_reminder(self, uid):
        return _find_reminder_by_uid(self._reminders, uid)

    async def _refresh_after_write(self):
        await self.async_update()

    async def async_create_todo_item(self, item: TodoItem):
        reminder_data = _build_reminder_payload(item)
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 201:
                    _LOGGER.error("Failed to create reminder for %s: %s - %s", self._attr_name, resp.status, await resp.text())
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception creating reminder for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to create reminder") from e
        await self._refresh_after_write()

    async def async_update_todo_item(self, item: TodoItem):
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing)
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(f"{self._reminders_url}/{item.uid}", json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 200:
                    error_text = await resp.text()
                    _LOGGER.error("Failed to update reminder %s for %s: %s - %s", item.uid, self._attr_name, resp.status, error_text)
                    raise RuntimeError(f"Failed to update reminder {item.uid}: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception updating reminder %s for %s: %s", item.uid, self._attr_name, e)
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        await self._refresh_after_write()

    async def async_delete_todo_items(self, uids: list[str]):
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception deleting reminders for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to delete reminder") from e
        await self._refresh_after_write()
    def _handle_coordinator_update(self):
        """Handle coordinator updates by fetching fresh data."""
        # Schedule the async update
        hass = self.coordinator.hass
        hass.async_create_task(self.async_update())
    async def async_update(self):
        """Fetch upcoming reminders from the dedicated stats endpoint."""
        try:
            session = async_get_clientsession(self.hass)
            # Extract base URL by removing /reminders suffix
            base_url = self._reminders_url.replace('/reminders', '').rstrip('/')
            url = f"{base_url}/stats/upcoming_reminders?count=10"
            async with session.get(url) as resp:
                if resp.status == 200:
                    self._reminders = await resp.json()
                else:
                    raise RuntimeError(f"Failed to fetch upcoming reminders: HTTP {resp.status} - {await resp.text()}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception fetching upcoming reminders: {e}")
            raise RuntimeError("Failed to fetch upcoming reminders") from e

class RandomRemindersTodoList(TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )
    def __init__(self, reminders_url):
        self._reminders_url = reminders_url
        self._attr_name = "Random Reminders"
        self._attr_unique_id = "keepup_random_reminders_todo"
        self._reminders = []
        self._attr_icon = "mdi:shuffle"
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System"
        }
    @property
    def todo_items(self):
        return [TodoItem(
            summary=r.get('title', 'Untitled'),
            uid=str(r.get('id')),
            status="completed" if r.get('completed') else "needs_action",
            description=r.get('description') or '',
            due=_deserialize_todo_due(r.get('due_date'))
        ) for r in self._reminders]

    def _current_reminder(self, uid):
        return _find_reminder_by_uid(self._reminders, uid)

    async def _refresh_after_write(self):
        await self.update_random()

    async def async_create_todo_item(self, item: TodoItem):
        reminder_data = _build_reminder_payload(item)
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 201:
                    _LOGGER.error("Failed to create reminder for %s: %s - %s", self._attr_name, resp.status, await resp.text())
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception creating reminder for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to create reminder") from e
        await self._refresh_after_write()

    async def async_update_todo_item(self, item: TodoItem):
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing)
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(f"{self._reminders_url}/{item.uid}", json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 200:
                    error_text = await resp.text()
                    _LOGGER.error("Failed to update reminder %s for %s: %s - %s", item.uid, self._attr_name, resp.status, error_text)
                    raise RuntimeError(f"Failed to update reminder {item.uid}: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception updating reminder %s for %s: %s", item.uid, self._attr_name, e)
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        await self._refresh_after_write()

    async def async_delete_todo_items(self, uids: list[str]):
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception deleting reminders for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to delete reminder") from e
        await self._refresh_after_write()
    async def async_update(self):
        # Do not auto-update; only update when triggered
        pass
    async def update_random(self):
        """Update the random reminders list with a new random selection."""
        try:
            session = async_get_clientsession(self.hass)
            # Extract base URL by removing /reminders suffix
            base_url = self._reminders_url.replace('/reminders', '').rstrip('/')
            url = f"{base_url}/stats/random_reminders?count=10"
            async with session.get(url) as resp:
                if resp.status == 200:
                    self._reminders = await resp.json()
                else:
                    raise RuntimeError(f"Failed to fetch random reminders: HTTP {resp.status} - {await resp.text()}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception fetching random reminders: {e}")
            raise RuntimeError("Failed to fetch random reminders") from e

class PersonRandomRemindersTodoList(TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )
    def __init__(self, reminders_url, person):
        self._reminders_url = reminders_url
        self._person = person
        self._attr_name = f"{person['name']} Random Reminders"
        self._attr_unique_id = f"keepup_person_random_reminders_todo_{person['id']}"
        self._reminders = []
        self._attr_icon = "mdi:shuffle"
        self._attr_entity_registry_enabled_default = False
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"person_{self._person['id']}")},
            "name": f"KeepUp {self._person['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Person"
        }
    @property
    def todo_items(self):
        return [TodoItem(
            summary=r.get('title', 'Untitled'),
            uid=str(r.get('id')),
            status="completed" if r.get('completed') else "needs_action",
            description=r.get('description') or '',
            due=_deserialize_todo_due(r.get('due_date'))
        ) for r in self._reminders]

    def _current_reminder(self, uid):
        return _find_reminder_by_uid(self._reminders, uid)

    async def _refresh_after_write(self):
        await self.update_random()

    async def async_create_todo_item(self, item: TodoItem):
        reminder_data = _build_reminder_payload(
            item, person_id=self._person["id"]
        )
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 201:
                    _LOGGER.error("Failed to create reminder for %s: %s - %s", self._attr_name, resp.status, await resp.text())
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception creating reminder for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to create reminder") from e
        await self._refresh_after_write()

    async def async_update_todo_item(self, item: TodoItem):
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing)
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(f"{self._reminders_url}/{item.uid}", json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 200:
                    error_text = await resp.text()
                    _LOGGER.error("Failed to update reminder %s for %s: %s - %s", item.uid, self._attr_name, resp.status, error_text)
                    raise RuntimeError(f"Failed to update reminder {item.uid}: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception updating reminder %s for %s: %s", item.uid, self._attr_name, e)
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        await self._refresh_after_write()

    async def async_delete_todo_items(self, uids: list[str]):
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception deleting reminders for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to delete reminder") from e
        await self._refresh_after_write()
    async def async_update(self):
        # Do not auto-update; only update when triggered
        pass
    async def update_random(self):
        """Update the random reminders list with a new random selection for this person."""
        try:
            data = await fetch_all_reminders(
                self.hass,
                self._reminders_url,
                {"person_ids": str(self._person["id"])},
            )
            self._reminders = (
                random.sample(data, min(10, len(data))) if data else []
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception fetching random reminders for {self._person['name']}: {e}")
            raise RuntimeError("Failed to fetch person reminders") from e

class TagRandomRemindersTodoList(TodoListEntity):
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
    )
    def __init__(self, reminders_url, tag):
        self._reminders_url = reminders_url
        self._tag = tag
        self._attr_name = f"{tag['name']} Random Reminders"
        self._attr_unique_id = f"keepup_tag_random_reminders_todo_{tag['id']}"
        self._reminders = []
        self._attr_icon = "mdi:shuffle"
        self._attr_entity_registry_enabled_default = False
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"tag_{self._tag['id']}")},
            "name": f"KeepUp {self._tag['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Tag"
        }
    @property
    def todo_items(self):
        return [TodoItem(
            summary=r.get('title', 'Untitled'),
            uid=str(r.get('id')),
            status="completed" if r.get('completed') else "needs_action",
            description=r.get('description') or '',
            due=_deserialize_todo_due(r.get('due_date'))
        ) for r in self._reminders]

    def _current_reminder(self, uid):
        return _find_reminder_by_uid(self._reminders, uid)

    async def _refresh_after_write(self):
        await self.update_random()

    async def async_create_todo_item(self, item: TodoItem):
        reminder_data = _build_reminder_payload(
            item, tag_id=self._tag["id"]
        )
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(self._reminders_url, json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 201:
                    _LOGGER.error("Failed to create reminder for %s: %s - %s", self._attr_name, resp.status, await resp.text())
                    raise RuntimeError(f"Failed to create reminder: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception creating reminder for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to create reminder") from e
        await self._refresh_after_write()

    async def async_update_todo_item(self, item: TodoItem):
        existing = self._current_reminder(item.uid)
        reminder_data = _build_reminder_payload(item, existing=existing)
        try:
            session = async_get_clientsession(self.hass)
            async with session.put(f"{self._reminders_url}/{item.uid}", json=reminder_data, headers={"Content-Type": "application/json"}) as resp:
                if resp.status != 200:
                    error_text = await resp.text()
                    _LOGGER.error("Failed to update reminder %s for %s: %s - %s", item.uid, self._attr_name, resp.status, error_text)
                    raise RuntimeError(f"Failed to update reminder {item.uid}: HTTP {resp.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception updating reminder %s for %s: %s", item.uid, self._attr_name, e)
            raise RuntimeError(f"Failed to update reminder {item.uid}") from e
        await self._refresh_after_write()

    async def async_delete_todo_items(self, uids: list[str]):
        try:
            session = async_get_clientsession(self.hass)
            for uid in uids:
                async with session.delete(f"{self._reminders_url}/{uid}") as resp:
                    await _require_todo_status(resp, 204, f"delete reminder {uid}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error("Exception deleting reminders for %s: %s", self._attr_name, e)
            raise RuntimeError("Failed to delete reminder") from e
        await self._refresh_after_write()
    async def async_update(self):
        # Do not auto-update; only update when triggered
        pass
    async def update_random(self):
        """Update the random reminders list with a new random selection for this tag."""
        try:
            data = await fetch_all_reminders(
                self.hass,
                self._reminders_url,
                {"tag_ids": str(self._tag["id"])},
            )
            self._reminders = (
                random.sample(data, min(10, len(data))) if data else []
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError) as e:
            _LOGGER.error(f"Exception fetching random reminders for {self._tag['name']}: {e}")
            raise RuntimeError("Failed to fetch tag reminders") from e
