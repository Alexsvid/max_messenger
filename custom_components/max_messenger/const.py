"""Constants for the MAX Messenger integration."""

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "max_messenger"

PLATFORMS: Final = [Platform.NOTIFY, Platform.SENSOR]

CONF_TOKEN: Final = "token"
CONF_NOTIFY_CHATS: Final = "notify_chats"
CONF_WATCH_CHANNELS: Final = "watch_channels"

# Event fired on the HA event bus for every incoming watched-channel message.
EVENT_MAX_MESSAGE: Final = "max_messenger_message"

# Session files live in <config>/max_messenger/ so they end up in HA backups.
SESSION_DIR_NAME: Final = "max_messenger"

# How long to wait for the pymax handshake (login + chat list) before giving up.
CONNECT_TIMEOUT: Final = 30.0

# Space between outgoing messages so photo uploads don't race each other and
# MAX rate limits stay quiet.
SEND_THROTTLE: Final = 1.0

# Hard cap for one send attempt (photo upload included).
SEND_TIMEOUT: Final = 120.0

# Drop oldest... no: reject new jobs when the queue is full (HA shows an error).
QUEUE_MAX_SIZE: Final = 200

# Conservative text limit for a MAX message.
MESSAGE_MAX_LEN: Final = 4000

# Cross-channel deduplication window for incoming messages.
MESSAGE_DEDUP_WINDOW: Final = 10
