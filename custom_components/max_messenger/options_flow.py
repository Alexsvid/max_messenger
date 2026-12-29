"""Options flow: manage which chats have notify entities."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlowResult, OptionsFlow

from .client import MaxBridge
from .config_flow import _chat_selector
from .const import CONF_NOTIFY_CHATS, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
    return MaxMessengerOptionsFlow()


class MaxMessengerOptionsFlow(OptionsFlow):
    """Let the user add or remove notification target chats."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        entry = self.config_entry
        bridge: MaxBridge | None = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
        known: dict[int, str] = dict(bridge.chats) if bridge else {}
        defaults = set(entry.options.get(CONF_NOTIFY_CHATS, []))
        # Keep currently selected chats selectable even if the bridge is
        # offline right now and the chat cache is empty.
        if not known:
            known = {int(chat_id): f"MAX {chat_id}" for chat_id in defaults}

        return self.async_show_form(
            step_id="init",
            data_schema=_chat_selector(known, defaults),
            description_placeholders={"chats_count": str(len(known))},
        )
