"""The TION integration."""
from __future__ import annotations

import logging
import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import TionApi, Tokens
from .const import CONF_REFRESH_TOKEN, DEFAULT_SCAN_INTERVAL, DOMAIN
from .coordinator import TionCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

LEGACY_UNIQUE_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)

DATA_API = "api"
DATA_COORDINATOR = "coordinator"
DATA_OPTIONS = "options"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up TION from a config entry."""
    session = async_get_clientsession(hass)
    tokens = Tokens(
        access_token=entry.data["access_token"],
        refresh_token=entry.data[CONF_REFRESH_TOKEN],
        renew_session_token=entry.data.get("renew_session_token", ""),
    )

    def _store_tokens(new_tokens: Tokens) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, **new_tokens.as_dict()}
        )

    api = TionApi(session, tokens, on_tokens=_store_tokens)
    coordinator = TionCoordinator(
        hass, api, entry.options.get("scan_interval", DEFAULT_SCAN_INTERVAL)
    )
    await coordinator.async_config_entry_first_refresh()

    _async_remove_legacy_entities(hass)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        DATA_API: api,
        DATA_COORDINATOR: coordinator,
        DATA_OPTIONS: dict(entry.options),
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data[DATA_API].close()
    return unload_ok


def _async_remove_legacy_entities(hass: HomeAssistant) -> None:
    """Drop entities and devices left over from the 1.x integration.

    The old version derived unique ids from cloud UUIDs, the new one uses the
    short device id. Legacy entries can never become available again, but they
    stay in the registry and confuse users, so remove them once.
    """
    registry = er.async_get(hass)
    removed = 0
    for entity in list(registry.entities.values()):
        if entity.platform != DOMAIN:
            continue
        if LEGACY_UNIQUE_ID.match(entity.unique_id or ""):
            registry.async_remove(entity.entity_id)
            removed += 1
    if removed:
        registry.async_schedule_save()
        _LOGGER.info("TION: removed %s entities left over from version 1.x", removed)

    devices = dr.async_get(hass)
    for device in list(devices.devices.values()):
        identifiers = [value for domain, value in device.identifiers if domain == DOMAIN]
        if identifiers and all(LEGACY_UNIQUE_ID.match(value or "") for value in identifiers):
            devices.async_remove_device(device.id)
            devices.async_schedule_save()


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry only when options change, not when tokens rotate."""
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    if stored.get(DATA_OPTIONS) == dict(entry.options):
        return
    await hass.config_entries.async_reload(entry.entry_id)
