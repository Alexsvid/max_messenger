#!/usr/bin/env python3
"""Offline smoke check for the integration against an installed Home Assistant.

Run from the repo root with a venv that has homeassistant installed:

    .venv/bin/python tools/smoke_check.py

Catches the class of bugs that only show up at runtime in HA: module imports,
selector/schema construction and - importantly - flow class instantiation
(HA 2026 added read-only properties on ConfigFlow that collide with naive
instance attributes).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def main() -> None:
    from homeassistant.const import __version__  # noqa: PLC0415

    print(f"Home Assistant {__version__}")

    from custom_components.max_messenger import (  # noqa: PLC0415
        client,
        config_flow,
        const,  # noqa: F401
        images,  # noqa: F401
        notify,
        options_flow,
    )
    print("modules import OK")

    from custom_components.max_messenger.config_flow import (  # noqa: PLC0415
        _TOKEN_SCHEMA,
        _chat_selector,
    )

    _TOKEN_SCHEMA.schema  # force schema validation
    import voluptuous as vol  # noqa: PLC0415

    schema = vol.Schema(_chat_selector({111: "Семейный чат", 222: "Избранное"}, {"222"}))
    assert any(
        getattr(k, "schema", None) == "notify_chats" or str(k) == "notify_chats"
        for k in schema.schema
    )
    print("config flow schemas OK")

    # Instantiation is where attribute collisions with HA base classes blow up.
    flow = config_flow.MaxMessengerConfigFlow()
    asyncio.run(flow.async_step_user(None))
    options_flow.MaxMessengerOptionsFlow()
    print("flow instantiation OK")

    from homeassistant.components.notify import NotifyEntity  # noqa: PLC0415
    from pymax import Photo  # noqa: PLC0415

    assert issubclass(notify.MaxNotifyEntity, NotifyEntity)
    photo = Photo(raw=b"x", name="snapshot.jpg")
    assert photo.file_name == "snapshot.jpg"
    print("notify entity + Photo OK")

    # Incoming-message pipeline: filters, dedup, event firing.
    from types import SimpleNamespace  # noqa: PLC0415
    from unittest.mock import MagicMock  # noqa: PLC0415

    from custom_components.max_messenger.const import (  # noqa: PLC0415
        CONF_TOKEN,
        CONF_WATCH_CHANNELS,
        EVENT_MAX_MESSAGE,
    )

    hass = MagicMock()
    entry = SimpleNamespace(
        hass=hass,
        entry_id="test",
        data={CONF_TOKEN: "t"},
        options={CONF_WATCH_CHANNELS: ["-100123"]},
    )
    bridge = client.MaxBridge(hass, entry)
    bridge.chats = {-100123: "Тестовый канал"}
    fake_client = SimpleNamespace(me=SimpleNamespace(contact=SimpleNamespace(id=42)))
    bridge._client = fake_client
    msg = SimpleNamespace(
        chat_id=-100123, id=1, text="Привет https://example.com", sender=777,
        type=None, attaches=[],
    )
    asyncio.run(bridge._async_handle_incoming(msg))
    assert hass.bus.async_fire.called, "event was not fired"
    assert hass.bus.async_fire.call_args[0][0] == EVENT_MAX_MESSAGE
    payload = hass.bus.async_fire.call_args[0][1]
    assert payload["text"] == "Привет" and payload["chat_title"] == "Тестовый канал"
    asyncio.run(bridge._async_handle_incoming(msg))  # same text -> dedup, no second fire
    assert hass.bus.async_fire.call_count == 1
    own = SimpleNamespace(chat_id=-100123, id=2, text="моё", sender=42, type=None, attaches=[])
    asyncio.run(bridge._async_handle_incoming(own))  # own message -> skipped
    assert hass.bus.async_fire.call_count == 1
    print("incoming pipeline OK (event fired once, dedup + own-filter work)")

    print("SMOKE CHECK PASSED")


if __name__ == "__main__":
    main()
