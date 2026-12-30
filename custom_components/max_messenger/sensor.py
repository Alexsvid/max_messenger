"""Per-channel sensors showing the last incoming MAX message."""

from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo

from .client import MaxBridge
from .const import CONF_WATCH_CHANNELS, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Create one sensor per watched channel."""
    bridge: MaxBridge = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        MaxChannelSensor(
            bridge,
            int(chat_id),
            bridge.chats.get(int(chat_id), f"MAX {chat_id}"),
        )
        for chat_id in entry.options.get(CONF_WATCH_CHANNELS, [])
    )


class MaxChannelSensor(SensorEntity):
    """State = text of the last message received from the channel."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:bulletin-board"

    def __init__(self, bridge: MaxBridge, chat_id: int, title: str) -> None:
        self._bridge = bridge
        self._chat_id = chat_id
        self._attr_unique_id = f"{bridge.entry.entry_id}_channel_{chat_id}"
        self._attr_name = title
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, bridge.entry.entry_id)},
            name="MAX Messenger",
            manufacturer="pymax",
            model="MAX account",
        )
        self._remove_listener = None

    @property
    def available(self) -> bool:
        """Unavailable while the MAX client has no connection."""
        return self._bridge.connected.is_set()

    @property
    def native_value(self) -> str | None:
        data = self._bridge.last_messages.get(self._chat_id)
        if not data:
            return None
        return data["text"][:255]

    @property
    def extra_state_attributes(self) -> dict:
        data = self._bridge.last_messages.get(self._chat_id)
        if not data:
            return {}
        return {
            "chat_id": data["chat_id"],
            "message_id": data["message_id"],
            "sender": data["sender"],
            "received": data["time"],
            "text": data["text"],
        }

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._bridge.async_register_message_listener(
            self.async_write_ha_state
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
