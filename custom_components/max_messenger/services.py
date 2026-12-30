"""Platform entity service for MAX Messenger notifications.

The generic `notify.send_message` entity service only accepts `message` and
`title` (extra keys are rejected since HA 2026). Platform-specific payload -
like photos - is delivered through our own `max_messenger.send_message`
service, following the nfandroidtv pattern:

    action: max_messenger.send_message
    target:
      entity_id: notify.family_chat
    data:
      title: "Движение во дворе"
      message: "Кто-то у ворот"
      image: camera.yard          # camera entity_id, URL or local path
      # image_url: https://...    # alternative to image
"""

from __future__ import annotations

import logging

import probatio
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_SEND_MESSAGE = "send_message"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the max_messenger.send_message entity service."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SEND_MESSAGE,
        entity_domain=NOTIFY_DOMAIN,
        schema={
            probatio.Required("message"): cv.string,
            probatio.Optional("title"): cv.string,
            # camera entity_id, http(s) URL or an allowed local path
            probatio.Optional("image"): cv.string,
            probatio.Optional("image_url"): cv.string,
            probatio.Optional("reply_to"): cv.positive_int,
        },
        func="async_send_max_message",
    )
    _LOGGER.debug("registered %s.%s service", DOMAIN, SERVICE_SEND_MESSAGE)
