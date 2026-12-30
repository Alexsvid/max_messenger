"""Options flow: manage notification chats and watched channels."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult, OptionsFlow

from .client import MaxBridge
from .config_flow import _chat_selector
from .const import CONF_NOTIFY_CHATS, CONF_WATCH_CHANNELS, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
    return MaxMessengerOptionsFlow()


class MaxMessengerOptionsFlow(OptionsFlow):
    """Let the user pick notification target chats and watched channels."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        entry = self.config_entry
        bridge: MaxBridge | None = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
        known: dict[int, str] = dict(bridge.chats) if bridge else {}
        defaults_notify = set(entry.options.get(CONF_NOTIFY_CHATS, []))
        defaults_watch = set(entry.options.get(CONF_WATCH_CHANNELS, []))
        # Keep currently selected chats selectable even if the bridge is
        # offline right now and the chat cache is empty.
        if not known:
            known = {
                int(chat_id): f"MAX {chat_id}"
                for chat_id in defaults_notify | defaults_watch
            }

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    **_chat_selector(known, defaults_notify, CONF_NOTIFY_CHATS),
                    **_chat_selector(known, defaults_watch, CONF_WATCH_CHANNELS),
                }
            ),
            description_placeholders={"chats_count": str(len(known))},
        )
