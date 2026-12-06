"""Infinite Campus integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import InfiniteCampusClient
from .const import (
    CONF_APP_NAME,
    CONF_BASE_URL,
    CONF_PORTAL_LOGIN_PAGE,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import InfiniteCampusDataUpdateCoordinator
from .services import async_setup_services


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Infinite Campus from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    session = async_create_clientsession(hass)
    client = InfiniteCampusClient(
        session,
        entry.data[CONF_BASE_URL],
        entry.data[CONF_APP_NAME],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_PORTAL_LOGIN_PAGE],
    )
    coordinator = InfiniteCampusDataUpdateCoordinator(hass, client, entry)
    await coordinator.history.async_load()
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    async_setup_services(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Reload only when the options change (a password update changes entry.data).
    options_at_setup = dict(entry.options)

    async def _async_options_updated(
        hass: HomeAssistant, updated_entry: ConfigEntry
    ) -> None:
        """Reload the entry if its options changed."""
        if dict(updated_entry.options) != options_at_setup:
            hass.config_entries.async_schedule_reload(updated_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, "get_history")
            hass.services.async_remove(DOMAIN, "get_message")
    return unload_ok
