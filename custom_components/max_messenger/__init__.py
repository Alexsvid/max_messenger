"""The MAX Messenger integration: direct MAX notifications from Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv

from .client import MaxAuthError, MaxBridge, MaxConnectionError
from .const import DOMAIN, PLATFORMS
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Connect the MAX client and create notify entities."""
    bridge = MaxBridge(hass, entry)
    try:
        await bridge.async_connect()
    except MaxAuthError as exc:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from exc
    except MaxConnectionError as exc:
        # Unreachable at startup is not fatal: entities are created right away
        # (unavailable) and the bridge keeps retrying in the background.
        _LOGGER.warning(
            "MAX not reachable (%s); background reconnect started", exc
        )
        bridge.schedule_reconnect()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = bridge
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    async_setup_services(hass)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options (chat selection) change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload platforms and stop the client."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        bridge: MaxBridge = hass.data[DOMAIN].pop(entry.entry_id)
        await bridge.async_shutdown()
    return unload_ok
