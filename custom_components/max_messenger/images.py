"""Resolve notify `data` payloads into pymax Photo objects.

Three sources are supported (checked in this order):

- `image: camera.yard`     — entity_id of a camera in HA states → snapshot
                             via camera.async_get_image, bytes stay in memory;
- `image: /config/...`     — absolute path (must be allowed by
                             `allowlist_external_dirs`/`is_allowed_path`);
- `image_url:` / `url:`    — HTTP(S) download via the shared aiohttp session;
- `image: https://...`     — same as image_url.

If nothing matches, None is returned and the message goes out text-only.
Any failure to *fetch* raises HomeAssistantError so the service call shows it
in the UI; delivery failures later are handled by the bridge worker.
"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pymax import Photo

_LOGGER = logging.getLogger(__name__)

_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=30)

_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


def _ext_for_mime(content_type: str | None) -> str:
    base = (content_type or "").split(";")[0].strip().lower()
    return _EXT_BY_MIME.get(base, ".jpg")


def _is_http(value: str) -> bool:
    return urlparse(value).scheme in ("http", "https")


async def _photo_from_camera(hass: HomeAssistant, entity_id: str) -> Photo:
    """Snapshot a camera entity; bytes stay in memory (no temp files).

    The camera module is imported lazily: some minimal HA installs lack the
    `stream`/`ha-av` dependencies that `homeassistant.components.camera`
    pulls in at import time.
    """
    try:
        from homeassistant.components.camera import async_get_image
    except ImportError as exc:
        raise HomeAssistantError(
            "The camera integration is not available in this HA installation"
        ) from exc
    image = await async_get_image(hass, entity_id)
    return Photo(raw=image.content, name=f"snapshot{_ext_for_mime(image.content_type)}")


async def _photo_from_url(hass: HomeAssistant, url: str) -> Photo:
    """Download an image over HTTP(S) using HA's shared session."""
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    response = await session.get(url, timeout=_DOWNLOAD_TIMEOUT)
    try:
        if response.status != 200:
            raise HomeAssistantError(
                f"Image download failed: HTTP {response.status} for {url}"
            )
        content = await response.read()
        content_type = response.headers.get("Content-Type")
    finally:
        response.release()
    return Photo(raw=content, name=f"snapshot{_ext_for_mime(content_type)}")


async def _photo_from_path(hass: HomeAssistant, raw_path: str) -> Photo:
    """Read a local file (must be in an HA-allowed directory)."""
    path = Path(raw_path).expanduser()
    if not hass.config.is_allowed_path(str(path)):
        raise HomeAssistantError(
            f"Path {path} is not allowed; add its directory to "
            "allowlist_external_dirs in configuration.yaml"
        )
    if not path.is_file():
        raise HomeAssistantError(f"Image file not found: {path}")
    content = await hass.async_add_executor_job(path.read_bytes)
    ext = path.suffix.lower() if path.suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"} else ".jpg"
    return Photo(raw=content, name=f"snapshot{ext}")


async def async_resolve_photo(hass: HomeAssistant, data: dict) -> Photo | None:
    """Turn notify `data` into a Photo, or None if no image was requested."""
    if not isinstance(data, dict):
        return None

    image = data.get("image")
    image_url = data.get("image_url") or data.get("url")

    try:
        if isinstance(image, str) and image:
            if "." in image and hass.states.get(image) is not None:
                # Looks like and resolves as an entity_id → treat as camera.
                return await _photo_from_camera(hass, image)
            if _is_http(image):
                return await _photo_from_url(hass, image)
            if "/" in image or "\\" in image:
                return await _photo_from_path(hass, image)
        if isinstance(image_url, str) and image_url:
            return await _photo_from_url(hass, image_url)
    except HomeAssistantError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface any fetch problem in the UI
        raise HomeAssistantError(f"Could not fetch image: {exc}") from exc

    return None
