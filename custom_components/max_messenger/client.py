"""pymax client lifecycle for the MAX Messenger integration.

`MaxBridge` owns the long-lived `WebClient` for one config entry. pymax does
one-off blocking work inside its own event loop (SSL context setup, lazy
imports, root-CA loading), so the client runs in a **dedicated thread with a
private asyncio loop**; HA's loop only ever sees cross-loop scheduling.

The bridge caches the chat list from the login handshake, serialises outgoing
messages through a small queue (photo uploads must not race each other) and
fires the `max_messenger_message` event for watched channels.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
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
    SEND_TIMEOUT,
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


def _build_client(
    token: str, session_name: str, work_dir: Path, *, persist: bool
) -> WebClient:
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


class _PyLoopThread:
    """A dedicated daemon thread running a private asyncio loop for pymax."""

    def __init__(self, name: str) -> None:
        self._name = name
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        """Start the thread and wait until its loop is running."""
        if self._thread and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, name=self._name, daemon=True
        )
        self._thread.start()
        if not self._ready.wait(10):
            raise MaxConnectionError("pymax event loop thread failed to start")

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                loop.close()
            finally:
                asyncio.set_event_loop(None)

    def stop(self) -> None:
        """Stop the loop and join the thread."""
        if self.loop is not None and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=10)
        self.loop = None
        self._thread = None

    async def run(self, coro, timeout: float | None = None):
        """Schedule a coroutine on the pymax loop and await the result here."""
        if self.loop is None:
            raise MaxConnectionError("pymax event loop thread is not running")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except TimeoutError:
            fut.cancel()
            raise


async def _bootstrap_client(
    client: WebClient,
    timeout: float,
    *,
    chats_out: dict | None = None,
    on_finished: Callable[[Exception | None], None] | None = None,
) -> dict:
    """Start the client in the pymax loop and wait for the login handshake.

    Must be called from the pymax loop (via _PyLoopThread.run). The returned
    state dict carries "error" (None on success) and "chats". The long-lived
    connection task keeps running after this coroutine returns.
    """
    handshake = asyncio.Event()
    state: dict = {"error": None, "chats": {}}

    @client.on_start()
    async def _on_started(started_client: WebClient) -> None:
        """Fires after every successful login; carries the chat list."""
        state["chats"] = {
            chat.id: (chat.title or f"MAX {chat.id}")
            for chat in (started_client.chats or [])
        }
        if chats_out is not None:
            chats_out.update(state["chats"])
        handshake.set()

    async def _run() -> None:
        """The long-lived connection task; survives bootstrap return."""
        exc: Exception | None = None
        try:
            await client.start()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - classified by the caller
            exc = e
            state["error"] = e
        if on_finished is not None:
            on_finished(exc)
        handshake.set()

    task = asyncio.ensure_future(_run())
    state["task"] = task
    try:
        await asyncio.wait_for(handshake.wait(), timeout)
    except TimeoutError:
        state["error"] = MaxConnectionError(
            f"No handshake from MAX within {timeout:g} s"
        )
        try:
            await asyncio.wait_for(client.stop(), 10)
        except Exception:  # noqa: BLE001 - stop must not mask the real error
            pass
    return state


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
        self._pyloop = _PyLoopThread(f"{DOMAIN}-pymax-{entry.entry_id}")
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
        """Start the client in the pymax thread and wait for the handshake.

        Raises MaxAuthError / MaxConnectionError so `__init__.py` can map them
        to HA exceptions.
        """
        session_path = session_path_for(self.hass, self.entry.entry_id)
        await self.hass.async_add_executor_job(
            lambda: session_path.parent.mkdir(parents=True, exist_ok=True)
        )
        client = _build_client(
            self.entry.data[CONF_TOKEN], session_path.name, session_path.parent,
            persist=True,
        )
        self._client = client
        self._register_message_handler(client)
        self._pyloop.start()

        def on_finished(exc: Exception | None) -> None:
            """pymax thread -> HA loop notification that start() finished."""
            self.hass.add_job(self._async_on_client_died(exc))

        chats_out: dict = {}
        try:
            state = await self._pyloop.run(
                _bootstrap_client(
                    client,
                    CONNECT_TIMEOUT,
                    chats_out=chats_out,
                    on_finished=on_finished,
                ),
                timeout=CONNECT_TIMEOUT + 15,
            )
        except TimeoutError:
            raise MaxConnectionError(
                "pymax thread did not finish the bootstrap in time"
            ) from None

        self.chats = dict(chats_out)
        error = state["error"]
        if error is not None:
            if isinstance(error, MaxConnectionError):
                raise error
            if is_auth_error(error):
                raise MaxAuthError(str(error)) from error
            raise MaxConnectionError(str(error)) from error

        self.connected.set()
        self._notify_state_listeners()
        if self._worker_task is None:
            self._worker_task = self.hass.async_create_background_task(
                self._worker(), f"{DOMAIN}-worker-{self.entry.entry_id}"
            )
        _LOGGER.info("connected to MAX, chats known: %d", len(self.chats))

    async def _async_on_client_died(self, exc: Exception | None) -> None:
        """(HA loop) client.start() finished while we thought it was running."""
        if self._closing or not self.connected.is_set():
            # Shutdown in progress, or a (re)connect attempt that the awaiting
            # caller handles itself.
            return
        self.connected.clear()
        self._notify_state_listeners()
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
        finally:
            self._reconnect_task = None

    # ------------------------------------------------------------------
    # Incoming messages (handlers run in the pymax loop, marshalled via add_job)
    # ------------------------------------------------------------------

    def _handle_incoming_message_threadsafe(self, message) -> None:
        """(pymax loop) hand the raw message over to the HA loop."""
        self.hass.add_job(self._async_handle_incoming(message))

    async def _async_handle_incoming(self, message) -> None:
        """(HA loop) filter an incoming message and publish it to HA.

        Mirrors the old MQTT bridge: own/service/textless messages are skipped,
        URLs are stripped, cross-channel dedup over a small window.
        """
        if self._closing:
            return
        try:
            if message.chat_id not in self.watch_channels:
                _LOGGER.debug("skip message from unwatched chat=%s", message.chat_id)
                return
            if self._is_own_message(message):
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

    def _is_own_message(self, message) -> bool:
        """True if the message was sent by the bot account itself."""
        me = self._client.me if self._client is not None else None
        return me is not None and message.sender == me.contact.id

    def _is_service_message(self, message) -> bool:
        """True for service events (pins, joins, calls, etc.)."""
        if (getattr(message, "type", None) or "").upper() in SERVICE_MESSAGE_TYPES:
            return True
        return any(
            getattr(attachment, "type", None) == "CONTROL"
            for attachment in (getattr(message, "attaches", None) or [])
        )

    def _register_message_handler(self, client: WebClient) -> None:
        """Attach the on_message dispatcher (runs inside the pymax loop)."""

        @client.on_message()
        async def _on_message(message, started_client: WebClient) -> None:
            self._handle_incoming_message_threadsafe(message)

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
                await self._pyloop.run(
                    self._client.send_message(
                        chat_id=job.chat_id,
                        text=job.text,
                        attachments=[job.photo] if job.photo else None,
                    ),
                    timeout=SEND_TIMEOUT,
                )
                return
            except asyncio.CancelledError:
                raise
            except TimeoutError as exc:
                last_exc = exc
                _LOGGER.warning(
                    "send to chat %s timed out (attempt %d/%d)",
                    job.chat_id,
                    attempt,
                    attempts,
                )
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
    # State listeners for entities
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
        if self._client is not None and self._pyloop.loop is not None:
            try:
                await self._pyloop.run(self._client.stop(), timeout=15)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                _LOGGER.exception("error while stopping pymax client")
        if self._worker_task is not None:
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                _LOGGER.debug("worker task ended with error during shutdown")
        self._worker_task = None
        self._client = None
        self._pyloop.stop()


async def async_fetch_chats_with_token(
    hass: HomeAssistant, token: str
) -> dict[int, str]:
    """One-shot connect used by the config/reauth flows: log in, read chats, leave.

    Raises MaxAuthError / MaxConnectionError. Uses persist_session=False so
    validation never touches the real session files. Runs in its own pymax
    thread so HA's loop stays free of pymax's blocking initialization.
    """
    work_dir = Path(hass.config.path(SESSION_DIR_NAME))
    await hass.async_add_executor_job(lambda: work_dir.mkdir(parents=True, exist_ok=True))
    client = _build_client(token, f"flow-{uuid4().hex}.db", work_dir, persist=False)
    chats: dict = {}
    pyloop = _PyLoopThread(f"{DOMAIN}-flow-probe")
    try:
        pyloop.start()
        state = await pyloop.run(
            _bootstrap_client(client, CONNECT_TIMEOUT, chats_out=chats),
            timeout=CONNECT_TIMEOUT + 15,
        )
        try:
            await pyloop.run(client.stop(), timeout=15)
        except Exception:  # noqa: BLE001
            pass
        error = state["error"]
        if isinstance(error, MaxConnectionError):
            raise error
        if error is not None:
            if is_auth_error(error):
                raise MaxAuthError(str(error)) from error
            raise MaxConnectionError(str(error)) from error
        if not chats:
            raise MaxConnectionError("handshake succeeded but returned no chats")
        return chats
    finally:
        pyloop.stop()
