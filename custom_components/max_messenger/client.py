"""pymax client lifecycle for the MAX Messenger integration.

`MaxBridge` owns the long-lived `WebClient` for one config entry: it connects in
a background task (pymax `start()` blocks until the connection closes), caches
the chat list from the login handshake and serialises outgoing messages through
a small queue so photo uploads never race each other.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pymax import ExtraConfig, Photo, WebClient
from pymax.exceptions import ApiError
from pymax.protocol.enums import Opcode

from .const import (
    CONF_TOKEN,
    CONF_WATCH_CHANNELS,
    CONNECT_TIMEOUT,
    DOMAIN,
    EVENT_MAX_MESSAGE,
    MESSAGE_DEDUP_WINDOW,
    QUEUE_MAX_SIZE,
    SEND_THROTTLE,
    SESSION_DIR_NAME,
)

_LOGGER = logging.getLogger(__name__)

# Same markers pymax itself uses to detect a revoked login token
# (App._is_invalid_login_token_error).
_AUTH_TOKEN_ERRORS = ("FAIL_LOGIN_TOKEN", "FAIL_LOGOUT_ALL")

URL_RE = re.compile(r"https?://\S+")

# Messages of these types are service events (pins, joins, calls), not content.
SERVICE_MESSAGE_TYPES = {"SERVICE", "SYSTEM", "CONTROL"}


class MaxAuthError(Exception):
    """The MAX login token is invalid or has been revoked."""


class MaxConnectionError(Exception):
    """Could not reach the MAX API."""


class MaxSendError(Exception):
    """A message could not be queued for delivery."""


def is_auth_error(exc: Exception) -> bool:
    """True if the exception means the login token is no longer accepted."""
    return (
        isinstance(exc, ApiError)
        and exc.opcode == Opcode.LOGIN
        and any(err in (exc.error, exc.message) for err in _AUTH_TOKEN_ERRORS)
    )


def dedup_key(text: str) -> str:
    """Key used to detect repeated messages: no URLs, collapsed, casefolded."""
    return re.sub(r"\s+", " ", text).strip().casefold()


def session_path_for(hass: HomeAssistant, entry_id: str) -> Path:
    """SQLite session file for an entry inside <config>/max_messenger/."""
    return Path(hass.config.path(SESSION_DIR_NAME)) / f"{entry_id}.db"


def remove_session_files(hass: HomeAssistant, entry_id: str) -> None:
    """Delete stale session files (used after reauth with a fresh token)."""
    base = session_path_for(hass, entry_id)
    for stale in base.parent.glob(f"{base.name}*"):
        try:
            stale.unlink()
            _LOGGER.debug("removed stale session file %s", stale)
        except OSError as exc:
            _LOGGER.warning("could not remove %s: %s", stale, exc)


def _build_client(token: str, session_name: str, work_dir: Path, *, persist: bool) -> WebClient:
    """Create a WebClient from a token.

    persist=False is used for one-shot validation (config/reauth flows); it
    keeps everything in memory so no session files are left behind.
    """
    return WebClient(
        session_name=session_name,
        work_dir=str(work_dir),
        extra_config=ExtraConfig(
            token=token,
            log_level="WARNING",
            reconnect=persist,
            relogin=False,  # revoked tokens go through HA reauth instead
            persist_session=persist,
        ),
    )


@dataclass(slots=True)
class SendJob:
    """One outgoing message."""

    chat_id: int
    text: str | None
    photo: Photo | None = None


class MaxBridge:
    """Manage the pymax client for a single config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.chats: dict[int, str] = {}
        # Last incoming message per watched channel (sensor state source).
        self.last_messages: dict[int, dict] = {}
        # Set while the login handshake is done; cleared if the client dies.
        self.connected = asyncio.Event()
        self._client: WebClient | None = None
        self._start_task: asyncio.Task | None = None
        self._worker_task: asyncio.Task | None = None
        self._queue: asyncio.Queue[SendJob] = asyncio.Queue(maxsize=QUEUE_MAX_SIZE)
        self._closing = False
        self._availability_listeners: list[Callable[[], None]] = []
        self._message_listeners: list[Callable[[], None]] = []
        self._dedup: deque[str] = deque(maxlen=MESSAGE_DEDUP_WINDOW)
        self._reconnect_task: asyncio.Task | None = None

    @property
    def watch_channels(self) -> set[int]:
        """Chat ids selected for incoming events/sensors (live from options)."""
        try:
            return {int(c) for c in self.entry.options.get(CONF_WATCH_CHANNELS, [])}
        except (TypeError, ValueError):
            return set()

    async def async_connect(self) -> None:
        """Start the client and wait for the login handshake.

        Raises MaxAuthError / MaxConnectionError so `__init__.py` can map them
        to HA exceptions.
        """
        session_path = session_path_for(self.hass, self.entry.entry_id)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        client = _build_client(
            self.entry.data[CONF_TOKEN], session_path.name, session_path.parent,
            persist=True,
        )

        handshake_done = asyncio.Event()
        run_error: list[Exception] = []

        @client.on_start()
        async def _on_started(started_client: WebClient) -> None:
            """Fires after every successful login; carries the chat list."""
            self.chats = {
                chat.id: (chat.title or f"MAX {chat.id}")
                for chat in (started_client.chats or [])
            }
            _LOGGER.debug("handshake done: chats=%d", len(self.chats))
            if not self._closing:
                was_connected = self.connected.is_set()
                self.connected.set()
                if not was_connected:
                    self._notify_state_listeners()
            handshake_done.set()

        @client.on_message()
        async def _on_message(message, started_client: WebClient) -> None:
            """New message from any chat; filtered to watched channels."""
            self._handle_incoming(message, started_client)

        async def _run() -> None:
            """Wrapper around blocking client.start() that transports errors."""
            try:
                await client.start()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                run_error.append(exc)
                _LOGGER.debug("client task finished with error: %s", exc)
            if self._closing:
                return
            if self.connected.is_set():
                # We were up before: the client died while running.
                self.connected.clear()
                self._notify_state_listeners()
                self._handle_runtime_error(run_error[0] if run_error else None)
            handshake_done.set()  # also wakes up a still-connecting caller

        self._start_task = self.hass.async_create_background_task(
            _run(), f"{DOMAIN}-client-{self.entry.entry_id}"
        )
        try:
            await asyncio.wait_for(handshake_done.wait(), CONNECT_TIMEOUT)
        except TimeoutError:
            # Do NOT set _closing: the bridge stays alive and callers may
            # retry via schedule_reconnect(); only shutdown sets _closing.
            try:
                await asyncio.wait_for(client.stop(), 10)
            except Exception:  # noqa: BLE001 - stop must not mask the real error
                pass
            raise MaxConnectionError(
                f"No handshake from MAX within {CONNECT_TIMEOUT:g} s"
            ) from None

        if run_error:
            exc = run_error[0]
            if is_auth_error(exc):
                raise MaxAuthError(str(exc)) from exc
            raise MaxConnectionError(str(exc)) from exc

        self._client = client
        self.connected.set()
        self._worker_task = self.hass.async_create_background_task(
            self._worker(), f"{DOMAIN}-worker-{self.entry.entry_id}"
        )
        _LOGGER.info("connected to MAX, chats known: %d", len(self.chats))

    def _handle_runtime_error(self, exc: Exception | None) -> None:
        """A running client died: reauth on revoked token, retry otherwise."""
        if exc is not None and is_auth_error(exc):
            _LOGGER.warning("MAX token revoked; starting reauth")
            self.entry.async_start_reauth(self.hass)
        else:
            _LOGGER.error(
                "MAX client stopped unexpectedly (%s); scheduling reconnect", exc
            )
            self.schedule_reconnect()

    def schedule_reconnect(self) -> None:
        """Keep trying to connect in the background until it succeeds."""
        if self._closing or self.connected.is_set() or self._reconnect_task:
            return
        self._reconnect_task = self.hass.async_create_background_task(
            self._reconnect_loop(), f"{DOMAIN}-reconnect-{self.entry.entry_id}"
        )

    async def _reconnect_loop(self) -> None:
        """Retry the handshake with growing backoff until MAX answers."""
        delay = 30
        try:
            while not self._closing and not self.connected.is_set():
                await asyncio.sleep(delay)
                if self._closing or self.connected.is_set():
                    return
                try:
                    await self.async_connect()
                    return
                except MaxAuthError:
                    self.entry.async_start_reauth(self.hass)
                    return
                except MaxConnectionError as exc:
                    _LOGGER.debug(
                        "reconnect failed (%s); next attempt in %s s", exc, delay
                    )
                    delay = min(delay * 2, 300)
        except asyncio.CancelledError:
            raise
        finally:
            self._reconnect_task = None

    # ------------------------------------------------------------------
    # Incoming messages
    # ------------------------------------------------------------------

    def _handle_incoming(self, message, client: WebClient) -> None:
        """Filter an incoming message and publish it to HA.

        Mirrors the old MQTT bridge: own/service/textless messages are skipped,
        URLs are stripped, cross-channel dedup over a small window.
        """
        if self._closing:
            return
        try:
            if message.chat_id not in self.watch_channels:
                _LOGGER.debug("skip message from unwatched chat=%s", message.chat_id)
                return
            if self._is_own_message(message, client):
                _LOGGER.debug(
                    "skip own message chat=%s msg=%s", message.chat_id, message.id
                )
                return
            if self._is_service_message(message):
                _LOGGER.debug(
                    "skip service message chat=%s msg=%s", message.chat_id, message.id
                )
                return

            text = URL_RE.sub("", message.text or "")
            if not text.strip():
                _LOGGER.debug(
                    "skip textless message chat=%s msg=%s", message.chat_id, message.id
                )
                return

            key = dedup_key(text)
            if key in self._dedup:
                _LOGGER.debug(
                    "skip duplicate chat=%s msg=%s", message.chat_id, message.id
                )
                return
            self._dedup.append(key)

            payload = {
                "chat_id": message.chat_id,
                "chat_title": self.chats.get(message.chat_id, f"MAX {message.chat_id}"),
                "message_id": message.id,
                "sender": message.sender,
                "text": text.strip(),
                "time": dt_util.utcnow().isoformat(),
            }
            self.last_messages[message.chat_id] = payload
            self.hass.bus.async_fire(EVENT_MAX_MESSAGE, payload)
            self._notify_state_listeners()
            _LOGGER.info(
                "incoming chat=%s msg=%s len=%d", message.chat_id, message.id, len(text)
            )
        except Exception:  # noqa: BLE001 - a handler error must not kill the client
            _LOGGER.exception("failed to handle incoming MAX message")

    def _is_own_message(self, message, client: WebClient) -> bool:
        """True if the message was sent by the bot account itself."""
        me = client.me
        return me is not None and message.sender == me.contact.id

    def _is_service_message(self, message) -> bool:
        """True for service events (pins, joins, calls, etc.)."""
        if (getattr(message, "type", None) or "").upper() in SERVICE_MESSAGE_TYPES:
            return True
        return any(
            getattr(attachment, "type", None) == "CONTROL"
            for attachment in (getattr(message, "attaches", None) or [])
        )

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    async def async_send(self, job: SendJob) -> None:
        """Queue a message; raises if the queue is full (never blocks)."""
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull as exc:
            raise MaxSendError("MAX send queue is full") from exc

    async def _worker(self) -> None:
        """Serialise outgoing messages with a small throttle between them."""
        while True:
            job = await self._queue.get()
            try:
                await self._send_with_retry(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad message must not kill the worker
                _LOGGER.exception(
                    "failed to deliver message to chat %s (dropped)", job.chat_id
                )
            finally:
                self._queue.task_done()
            await asyncio.sleep(SEND_THROTTLE)

    async def _send_with_retry(self, job: SendJob, attempts: int = 2) -> None:
        """Send once, retry once after a short pause on transient failures."""
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                await self._client.send_message(
                    chat_id=job.chat_id,
                    text=job.text,
                    attachments=[job.photo] if job.photo else None,
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if is_auth_error(exc):
                    self.connected.clear()
                    self._notify_state_listeners()
                    self.entry.async_start_reauth(self.hass)
                    raise
                last_exc = exc
                _LOGGER.warning(
                    "send to chat %s failed (attempt %d/%d): %s",
                    job.chat_id,
                    attempt,
                    attempts,
                    exc,
                )
                if attempt < attempts:
                    await asyncio.sleep(5)
        if last_exc is not None:
            raise last_exc

    # ------------------------------------------------------------------
    # Availability plumbing for entities
    # ------------------------------------------------------------------

    def async_register_state_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Call `listener` when connection state changes or a message arrives."""

        def _remove() -> None:
            if listener in self._availability_listeners:
                self._availability_listeners.remove(listener)

        self._availability_listeners.append(listener)
        return _remove

    def async_register_message_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Call `listener` when a new incoming message is stored."""

        def _remove() -> None:
            if listener in self._message_listeners:
                self._message_listeners.remove(listener)

        self._message_listeners.append(listener)
        return _remove

    def _notify_state_listeners(self) -> None:
        for listener in self._availability_listeners + self._message_listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - listeners must never break the bridge
                _LOGGER.exception("state listener failed")

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def async_shutdown(self) -> None:
        """Stop the worker and the pymax client."""
        self._closing = True
        self.connected.clear()
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
        if self._worker_task is not None:
            self._worker_task.cancel()
        dropped = self._queue.qsize()
        if dropped:
            _LOGGER.warning("dropping %d queued messages on shutdown", dropped)
        if self._client is not None:
            try:
                await self._client.stop()
            except Exception:  # noqa: BLE001 - shutdown must not raise
                _LOGGER.exception("error while stopping pymax client")
        if self._start_task is not None:
            try:
                await self._start_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                _LOGGER.debug("client task ended with error during shutdown")
        self._start_task = None
        self._worker_task = None
        self._reconnect_task = None
        self._client = None


async def async_fetch_chats_with_token(
    hass: HomeAssistant, token: str
) -> dict[int, str]:
    """One-shot connect used by the config/reauth flows: log in, read chats, leave.

    Raises MaxAuthError / MaxConnectionError. Uses persist_session=False so
    validation never touches the real session files.
    """
    work_dir = Path(hass.config.path(SESSION_DIR_NAME))
    work_dir.mkdir(parents=True, exist_ok=True)
    client = _build_client(
        token, f"flow-{uuid4().hex}.db", work_dir, persist=False
    )

    chats: dict[int, str] = {}
    handshake_done = asyncio.Event()
    run_error: list[Exception] = []

    @client.on_start()
    async def _on_started(started_client: WebClient) -> None:
        chats.update(
            {
                chat.id: (chat.title or f"MAX {chat.id}")
                for chat in (started_client.chats or [])
            }
        )
        handshake_done.set()

    async def _run() -> None:
        try:
            await client.start()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified below
            run_error.append(exc)
        handshake_done.set()

    task = hass.async_create_background_task(_run(), f"{DOMAIN}-flow-probe")
    error: Exception | None = None
    try:
        await asyncio.wait_for(handshake_done.wait(), CONNECT_TIMEOUT)
    except TimeoutError:
        error = MaxConnectionError(f"No handshake within {CONNECT_TIMEOUT:g} s")
    finally:
        # stop() makes client.start() return, which ends the probe task.
        try:
            await client.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.wait_for(task, 10)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
        except Exception:  # noqa: BLE001
            pass

    if error is not None:
        raise error
    if run_error:
        exc = run_error[0]
        if is_auth_error(exc):
            raise MaxAuthError(str(exc)) from exc
        raise MaxConnectionError(str(exc)) from exc
    if not chats:
        raise MaxConnectionError("handshake succeeded but returned no chats")
    return chats
