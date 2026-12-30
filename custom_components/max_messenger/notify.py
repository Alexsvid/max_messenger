"""Notify entities: one per chat selected in the integration options."""

from __future__ import annotations

import logging

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .client import MaxBridge, MaxSendError, SendJob
from .const import CONF_NOTIFY_CHATS, DOMAIN, MESSAGE_MAX_LEN
from .images import async_resolve_photo

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Create one notify entity per selected chat."""
    bridge: MaxBridge = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        MaxNotifyEntity(
            bridge,
            int(chat_id),
            bridge.chats.get(int(chat_id), f"MAX {chat_id}"),
        )
        for chat_id in entry.options.get(CONF_NOTIFY_CHATS, [])
    )


def _compose_text(title: str | None, message: str) -> str | None:
    """Title + message as one text; None when there is nothing to send."""
    text = f"{title}\n{message}" if title else message
    text = text.strip()
    if not text:
        return None
    if len(text) > MESSAGE_MAX_LEN:
        text = text[:MESSAGE_MAX_LEN] + "…"
    return text or None


class MaxNotifyEntity(NotifyEntity):
    """Deliver notify messages to one MAX chat."""

    _attr_supported_features = NotifyEntityFeature.TITLE
    _attr_has_entity_name = True

    def __init__(self, bridge: MaxBridge, chat_id: int, title: str) -> None:
        self._bridge = bridge
        self._chat_id = chat_id
        self._attr_unique_id = f"{bridge.entry.entry_id}_notify_{chat_id}"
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

    async def async_added_to_hass(self) -> None:
        self._remove_listener = self._bridge.async_register_availability_listener(
            self.async_write_ha_state
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None

    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs
    ) -> None:
        """Send the message (and optional photo) through the bridge queue."""
        data = kwargs.get("data") or {}
        photo = await async_resolve_photo(self.hass, data)
        try:
            await self._bridge.async_send(
                SendJob(
                    chat_id=self._chat_id,
                    text=_compose_text(title, message),
                    photo=photo,
                )
            )
        except MaxSendError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_send_max_message(
        self,
        message: str,
        title: str | None = None,
        image: str | None = None,
        image_url: str | None = None,
        reply_to: int | None = None,
        **kwargs,
    ) -> None:
        """Entry point for the max_messenger.send_message entity service."""
        data: dict = {}
        if image:
            data["image"] = image
        if image_url:
            data["image_url"] = image_url
        if reply_to:
            data["reply_to"] = reply_to
        await self.async_send_message(message, title=title, data=data)
