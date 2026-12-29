"""Config flow: token login, chat selection and reauth."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .client import (
    MaxAuthError,
    MaxConnectionError,
    async_fetch_chats_with_token,
    remove_session_files,
)
from .const import CONF_NOTIFY_CHATS, DOMAIN

_LOGGER = logging.getLogger(__name__)

_TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)


def _chat_selector(chats: dict[int, str], defaults: set[str] | None = None):
    """Multiselect schema over known chats (string ids, so JSON stays clean)."""
    known = {str(chat_id): title for chat_id, title in sorted(chats.items())}
    for chat_id in defaults or set():
        known.setdefault(chat_id, f"MAX {chat_id}")
    options = [SelectOptionDict(value=value, label=label) for value, label in known.items()]
    return vol.Schema(
        {
            vol.Required(
                CONF_NOTIFY_CHATS,
                default=sorted(defaults or set()),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=options, multiple=True, mode=SelectSelectorMode.DROPDOWN
                )
            )
        }
    )


async def _validate_token(hass: HomeAssistant, token: str) -> dict[int, str]:
    """Fetch chats with the given token, mapping errors for the flow."""
    return await async_fetch_chats_with_token(hass, token.strip())


class MaxMessengerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup and reauth of a MAX account."""

    VERSION = 1

    def __init__(self) -> None:
        self._token: str | None = None
        self._chats: dict[int, str] = {}
        self._reauth_entry_id: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Step 1: paste a login token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            try:
                self._chats = await _validate_token(self.hass, token)
            except MaxAuthError:
                errors["base"] = "auth_failed"
            except MaxConnectionError:
                errors["base"] = "cannot_connect"
            else:
                self._token = token
                return await self.async_step_notify_chats()
        return self.async_show_form(
            step_id="user",
            data_schema=_TOKEN_SCHEMA,
            errors=errors,
        )

    async def async_step_notify_chats(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: pick chats that get a notify entity."""
        if user_input is not None:
            return self.async_create_entry(
                title="MAX Messenger",
                data={CONF_TOKEN: self._token},
                options={CONF_NOTIFY_CHATS: user_input[CONF_NOTIFY_CHATS]},
            )
        return self.async_show_form(
            step_id="notify_chats",
            data_schema=_chat_selector(self._chats),
            description_placeholders={"chats_count": str(len(self._chats))},
        )

    # ------------------------------------------------------------------
    # Reauth
    # ------------------------------------------------------------------

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Entry started reauth (token revoked or setup failed on auth)."""
        self._reauth_entry_id = self.context["entry_id"]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a fresh token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            try:
                self._chats = await _validate_token(self.hass, token)
            except MaxAuthError:
                errors["base"] = "auth_failed"
            except MaxConnectionError:
                errors["base"] = "cannot_connect"
            else:
                entry = self.hass.config_entries.async_get_entry(self._reauth_entry_id)
                if entry is None:
                    return self.async_abort(reason="reauth_successful")
                # pymax prefers the saved session over the config token, so
                # the old session file must go before the entry reloads.
                await self.hass.async_add_executor_job(
                    remove_session_files, self.hass, entry.entry_id
                )
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_TOKEN: token}
                )
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_TOKEN_SCHEMA,
            errors=errors,
        )
