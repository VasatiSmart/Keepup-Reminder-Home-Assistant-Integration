# =============================================================================
# KEEPUP REMINDER - HOME ASSISTANT BUTTON PLATFORM
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Creates button entities that trigger reminder list refreshes
# - Provides a global "Refresh Random Reminders" button
# - Creates per-person "Refresh Random Reminders" buttons
# - Creates per-tag "Refresh Random Reminders" buttons
# - Buttons call the backend to randomize the order of reminder lists
#
# KEY FEATURES:
# - System-wide refresh button affects all randomized reminder lists
# - Person-specific buttons refresh only that person's random lists
# - Tag-specific buttons refresh only that tag's random lists
# - Buttons trigger HTTP POST requests to the /randomize endpoints
#
# =============================================================================

import logging
import aiohttp
from .helpers import get_api_session as async_get_clientsession
# The following imports are only resolved at runtime within Home Assistant
from homeassistant.components.button import ButtonEntity  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.config_entries import ConfigEntry  # type: ignore
from homeassistant.helpers.event import async_track_time_interval
from datetime import timedelta
from . import DOMAIN
from .helpers import fetch_people_and_tags, get_entry_url, normalize_api_url

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """
    Set up button entities for the KeepUp Reminder integration.
    
    Creates buttons that allow users to trigger reminder list randomization.
    This function:
    1. Creates a global "Refresh Random Reminders" button
    2. Fetches all people and creates per-person refresh buttons
    3. Fetches all tags and creates per-tag refresh buttons
    4. Registers all buttons with Home Assistant
    
    Args:
        hass: The Home Assistant instance
        entry: The configuration entry for this integration
        async_add_entities: Callback to register entities with Home Assistant
    """
    api_url = get_entry_url(entry, 'http://localhost:11446')
    people_url = await normalize_api_url(api_url, '/people', hass)
    tags_url = await normalize_api_url(api_url, '/tags', hass)
    
    buttons = []
    known_people = set()
    known_tags = set()
    
    # Add the global refresh random button
    buttons.append(RefreshRandomRemindersButton(hass, entry))
    
    # Fetch people and tags to create individual refresh buttons
    people, tags = await fetch_people_and_tags(hass, api_url)
    known_people.update(str(p.get("id")) for p in people)
    known_tags.update(str(t.get("id")) for t in tags)
    
    # Create refresh buttons for each person
    _LOGGER.debug(f"Creating {len(people)} person refresh buttons")
    for person in people:
        buttons.append(PersonRefreshRandomButton(hass, person))
    
    # Create refresh buttons for each tag
    _LOGGER.debug(f"Creating {len(tags)} tag refresh buttons")
    for tag in tags:
        buttons.append(TagRefreshRandomButton(hass, tag))
    
    async_add_entities(buttons, update_before_add=True)

    async def sync_buttons(now):
        people_now, tags_now = await fetch_people_and_tags(hass, api_url)
        new_buttons = []
        for person in people_now:
            pid = str(person.get("id"))
            if pid not in known_people:
                known_people.add(pid)
                new_buttons.append(PersonRefreshRandomButton(hass, person))
        for tag in tags_now:
            tid = str(tag.get("id"))
            if tid not in known_tags:
                known_tags.add(tid)
                new_buttons.append(TagRefreshRandomButton(hass, tag))
        if new_buttons:
            _LOGGER.info("[button] Adding %d new refresh buttons", len(new_buttons))
            async_add_entities(new_buttons, update_before_add=True)

    remover = async_track_time_interval(hass, sync_buttons, timedelta(minutes=10))
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})["button_entity_sync"] = remover

class RefreshRandomRemindersButton(ButtonEntity):
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self._attr_name = "Refresh Random Reminders"
        self._attr_unique_id = "keepup_refresh_random_reminders_button"
        self._attr_has_entity_name = True
        self._attr_should_poll = False
        self._attr_icon = "mdi:refresh"
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "system")},
            "name": "KeepUp System",
            "manufacturer": "KeepUp Reminder",
            "model": "System"
        }
    async def async_press(self):
        await self.hass.services.async_call(
            DOMAIN,
            "update_random_reminders",
            {},
            blocking=True,
            context=self._context,
        ) 

class PersonRefreshRandomButton(ButtonEntity):
    def __init__(self, hass, person):
        self.hass = hass
        self.person = person
        self._attr_name = f"Refresh Random Reminders for {person['name']}"
        self._attr_unique_id = f"keepup_refresh_person_random_reminders_button_{person['id']}"
        self._attr_has_entity_name = True
        self._attr_should_poll = False
        self._attr_icon = "mdi:refresh"
        self._attr_entity_registry_enabled_default = False
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"person_{self.person['id']}")},
            "name": f"KeepUp {self.person['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Person"
        }
    async def async_press(self):
        await self.hass.services.async_call(
            DOMAIN,
            "update_random_reminders",
            {"person_id": self.person['id']},
            blocking=True,
            context=self._context,
        )

class TagRefreshRandomButton(ButtonEntity):
    def __init__(self, hass, tag):
        self.hass = hass
        self.tag = tag
        self._attr_name = f"Refresh Random Reminders for {self.tag['name']}"
        self._attr_unique_id = f"keepup_refresh_tag_random_reminders_button_{self.tag['id']}"
        self._attr_has_entity_name = True
        self._attr_should_poll = False
        self._attr_icon = "mdi:refresh"
        self._attr_entity_registry_enabled_default = False
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, f"tag_{self.tag['id']}")},
            "name": f"KeepUp {self.tag['name']}",
            "manufacturer": "KeepUp Reminder",
            "model": "Tag"
        }
    async def async_press(self):
        await self.hass.services.async_call(
            DOMAIN,
            "update_random_reminders",
            {"tag_id": self.tag['id']},
            blocking=True,
            context=self._context,
        ) 
