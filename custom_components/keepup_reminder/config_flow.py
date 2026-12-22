# =============================================================================
# KEEPUP REMINDER - HOME ASSISTANT CONFIG FLOW
# =============================================================================
# 
# WHAT THIS FILE DOES:
# - Manages the setup wizard for configuring the KeepUp Reminder integration
# - Validates the backend URL (add-on or standalone Docker instance)
# - Tests connection to the KeepUp backend before saving configuration
# - Stores configuration in Home Assistant config entries
#
# KEY CONCEPTS:
# - Config Flow: Wizard-like interface for adding integrations to Home Assistant
# - URL Configuration: User enters the backend URL (ingress path or http(s) URL)
# - Poll Interval: How often to check for new events from the backend (in seconds)
# - Connection Test: Verifies the backend is reachable before saving config
#
# =============================================================================

import voluptuous as vol
import asyncio
from homeassistant import config_entries
from homeassistant.const import CONF_URL
from homeassistant.helpers import config_validation as cv
import aiohttp  # type: ignore
from .helpers import (
    async_prepare_ingress_session,
    get_entry_poll_interval,
    get_entry_url,
    get_api_session as async_get_clientsession,
    normalize_api_url,
)
from . import DOMAIN

class KeepUpReminderConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """
    Config flow for KeepUp Reminder integration.
    
    This class handles the setup wizard when users add the KeepUp Reminder integration
    to Home Assistant. It collects the backend URL, validates it, and stores the configuration.
    """

    VERSION = 1
    CONNECTION_CLASS = config_entries.CONN_CLASS_LOCAL_POLL

    def _default_backend_url(self) -> str:
        """Pick the best default backend URL we can infer."""
        try:
            for entry in self.hass.config_entries.async_entries(DOMAIN):
                saved_url = get_entry_url(entry)
                if saved_url:
                    return saved_url
            if 'hassio' in self.hass.config.components or 'supervisor' in self.hass.config.components:
                return '/api/hassio_ingress/<token>'
        except (AttributeError, RuntimeError, KeyError):
            pass
        return 'http://localhost:11446'

    async def async_step_user(self, user_input=None):
        """
        Handle the user configuration step.
        
        Prompts the user to enter the backend URL and tests connection.
        The URL can be:
        - An ingress path: /api/hassio_ingress/<token>
        - An http(s) URL: http://hostname:11446 or http://192.168.1.100:11446
        
        Args:
            user_input: User's form input if provided
            
        Returns:
            Configuration entry or error form
        """
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors = {}
        help_text = (
            "For the Home Assistant add-on with expose_lan disabled (the default), use the full Ingress path from the browser address bar, "
            "for example /api/hassio_ingress/<token>; direct URLs such as http://homeassistant:11446 are blocked. "
            "For direct access, enable expose_lan and map port 11446/tcp in the add-on Network settings; this allows unauthenticated access from devices that can reach that port. "
            "For standalone deployments, set KEEPUP_EXPOSE_LAN=true in the server environment to allow remote access."
        )
        default_url = self._default_backend_url()
        if user_input is not None:
            # Validate the URL (basic check)
            url = user_input[CONF_URL]
            try:
                poll = int(user_input.get('poll_interval', 2))
            except (TypeError, ValueError):
                errors['poll_interval'] = 'invalid_poll'
                poll = 0
            if not (url.startswith('/') or url.startswith('http://') or url.startswith('https://')):
                errors[CONF_URL] = 'invalid_url'
            elif poll < 1:
                errors['poll_interval'] = 'invalid_poll'
            # Invalid ingress paths fail validation; valid paths continue to the
            # same read-only backend check as absolute URLs.
            elif url.startswith('/api/hassio_ingress') and len(url.strip('/').split('/')) < 3:
                errors[CONF_URL] = 'invalid_ingress'
            else:
                # GET /events drains the notification queue, so configuration
                # validation must use a read-only endpoint.
                try:
                    await async_prepare_ingress_session(self.hass, url)
                    test_url = await normalize_api_url(url, '/server_time', self.hass)
                    session = async_get_clientsession(self.hass)
                    timeout = aiohttp.ClientTimeout(total=10)
                    async with session.get(test_url, timeout=timeout) as resp:
                        if resp.status == 200:
                            return self.async_create_entry(title="KeepUp Reminder", data={CONF_URL: url, 'poll_interval': poll})
                        elif resp.status == 401:
                            errors[CONF_URL] = 'unauthorized'
                        else:
                            errors[CONF_URL] = 'cannot_connect'
                except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
                    errors[CONF_URL] = 'cannot_connect'
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_URL, default=default_url): str,
                vol.Required('poll_interval', default=2): vol.All(cv.positive_int, vol.Range(min=1)),
            }),
            errors=errors,
            description_placeholders={"help_text": help_text},
        )

    async def async_step_reauth(self, user_input=None):
        # For future: support re-authentication if needed
        return await self.async_step_user(user_input)

    @staticmethod
    def async_get_options_flow(config_entry):
        return KeepUpReminderOptionsFlowHandler(config_entry)

class KeepUpReminderOptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self, config_entry):
        self._config_entry = config_entry

    def _default_backend_url(self) -> str:
        """Pick the best default backend URL we can infer."""
        saved_url = get_entry_url(self._config_entry)
        if saved_url:
            return saved_url
        try:
            if 'hassio' in self.hass.config.components or 'supervisor' in self.hass.config.components:
                return '/api/hassio_ingress/<token>'
        except (AttributeError, RuntimeError, KeyError):
            pass
        return 'http://localhost:11446'

    async def async_step_init(self, user_input=None):
        errors = {}
        help_text = (
            "For the Home Assistant add-on with expose_lan disabled (the default), use the full Ingress path, "
            "for example /api/hassio_ingress/abcd1234; direct backend URLs are blocked. Enable expose_lan and map port 11446/tcp in the add-on Network settings before using a direct URL; it allows unauthenticated access from devices that can reach that port. "
            "For standalone deployments, set KEEPUP_EXPOSE_LAN=true in the server environment to allow remote access."
        )
        detected_default = self._default_backend_url()
        if user_input is not None:
            url = user_input[CONF_URL]
            try:
                poll = int(
                    user_input.get(
                        'poll_interval',
                        get_entry_poll_interval(self._config_entry),
                    )
                )
            except (TypeError, ValueError):
                errors['poll_interval'] = 'invalid_poll'
                poll = 0
            if not (url.startswith('/') or url.startswith('http://') or url.startswith('https://')):
                errors[CONF_URL] = 'invalid_url'
            elif poll < 1:
                errors['poll_interval'] = 'invalid_poll'
            # Invalid ingress paths fail validation; valid paths continue to the
            # same read-only backend check as absolute URLs.
            elif url.startswith('/api/hassio_ingress') and len(url.strip('/').split('/')) < 3:
                errors[CONF_URL] = 'invalid_ingress'
            else:
                # Keep option validation read-only so it cannot consume events.
                try:
                    await async_prepare_ingress_session(self.hass, url)
                    test_url = await normalize_api_url(url, '/server_time', self.hass)
                    session = async_get_clientsession(self.hass)
                    timeout = aiohttp.ClientTimeout(total=10)
                    async with session.get(test_url, timeout=timeout) as resp:
                        if resp.status == 200:
                            return self.async_create_entry(title="", data={CONF_URL: url, 'poll_interval': poll})
                        elif resp.status == 401:
                            errors[CONF_URL] = 'unauthorized'
                        else:
                            errors[CONF_URL] = 'cannot_connect'
                except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
                    errors[CONF_URL] = 'cannot_connect'
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(CONF_URL, default=detected_default): str,
                vol.Required(
                    'poll_interval',
                    default=get_entry_poll_interval(self._config_entry),
                ): vol.All(cv.positive_int, vol.Range(min=1)),
            }),
            errors=errors,
            description_placeholders={"help_text": help_text},
        )
