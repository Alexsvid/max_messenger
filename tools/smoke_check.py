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
        client,  # noqa: F401 - smoke: verify the module imports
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
    selector = _chat_selector({111: "Семейный чат", 222: "Избранное"}, {"222"})
    selector.schema  # force schema validation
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

    print("SMOKE CHECK PASSED")


if __name__ == "__main__":
    main()
