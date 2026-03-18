"""Telegram MTProto client — Telethon user account for voice chat access."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from telethon import TelegramClient as TelethonClient
from telethon import events
from telethon.tl.types import (
    MessageActionGroupCall,
    MessageActionGroupCallScheduled,
)

from .config import Config

logger = logging.getLogger(__name__)


class TelegramClient:
    """Manages the Telethon user client for voice chat operations."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._app: TelethonClient | None = None
        self._on_voice_chat_started: list = []
        self._on_voice_chat_ended: list = []

    @property
    def app(self) -> TelethonClient:
        if self._app is None:
            raise RuntimeError("Client not initialized. Call create() first.")
        return self._app

    def create(self, loop: asyncio.AbstractEventLoop | None = None) -> TelethonClient:
        """Create the Telethon client (does not start it)."""
        session_dir = Path(self.config.session_dir)
        session_dir.mkdir(parents=True, exist_ok=True)

        session_path = str(session_dir / "tg_notetaker_telethon")

        kwargs = {}
        if loop is not None:
            kwargs["loop"] = loop

        self._app = TelethonClient(
            session_path,
            self.config.tg_api_id,
            self.config.tg_api_hash,
            **kwargs,
        )
        return self._app

    def on_voice_chat_started(self, callback) -> None:
        """Register a callback for voice chat start events."""
        self._on_voice_chat_started.append(callback)

    def on_voice_chat_ended(self, callback) -> None:
        """Register a callback for voice chat end events."""
        self._on_voice_chat_ended.append(callback)

    def _register_handlers(self) -> None:
        """Register Telethon event handlers for voice chat events."""
        watch_groups = self.config.watch_groups

        @self.app.on(events.Raw)
        async def handle_raw(event):
            """Detect voice chat start/end from service messages.

            Telethon doesn't have built-in voice chat event filters,
            so we watch for MessageActionGroupCall in raw updates.
            """
            from telethon.tl.types import UpdateNewChannelMessage, MessageService

            if not isinstance(event, UpdateNewChannelMessage):
                return
            msg = event.message
            if not isinstance(msg, MessageService):
                return

            action = msg.action
            peer = msg.peer_id

            # Get chat_id from peer
            from telethon.tl.types import PeerChannel
            if not isinstance(peer, PeerChannel):
                return

            # Convert to the signed ID format pytgcalls expects
            chat_id = -1000000000000 - peer.channel_id

            # Filter to watched groups
            if watch_groups and chat_id not in watch_groups:
                return

            if isinstance(action, MessageActionGroupCall):
                if action.duration is not None:
                    # Voice chat ended
                    logger.info(
                        f"Voice chat ended in {chat_id}, "
                        f"duration: {action.duration}s"
                    )
                    for cb in self._on_voice_chat_ended:
                        try:
                            await cb(chat_id, action.duration)
                        except Exception as e:
                            logger.error(f"VC ended callback error: {e}")
                else:
                    # Voice chat started
                    try:
                        chat = await self.app.get_entity(peer)
                        title = getattr(chat, "title", str(chat_id))
                    except Exception:
                        title = str(chat_id)

                    logger.info(f"Voice chat started in {title} ({chat_id})")
                    for cb in self._on_voice_chat_started:
                        try:
                            await cb(chat_id, title)
                        except Exception as e:
                            logger.error(f"VC started callback error: {e}")

    async def start(self) -> None:
        """Start the client and register handlers."""
        if self._app is None:
            self.create()
        await self.app.connect()

        if not await self.app.is_user_authorized():
            raise RuntimeError(
                "Not authorized. Run 'tg-notetaker auth' first."
            )

        self._register_handlers()
        me = await self.app.get_me()
        logger.info(f"Logged in as {me.first_name} (id={me.id})")

    async def stop(self) -> None:
        """Stop the client."""
        if self._app:
            await self._app.disconnect()
            logger.info("Client stopped")

    async def send_message(self, chat_id: int, text: str) -> None:
        """Send a text message to a chat, splitting if needed."""
        max_len = 4096
        if len(text) <= max_len:
            await self.app.send_message(chat_id, text)
            return

        # Split into chunks at newline boundaries
        chunks: list[str] = []
        current = ""
        for line in text.split("\n"):
            if len(current) + len(line) + 1 > max_len:
                chunks.append(current)
                current = line
            else:
                current = f"{current}\n{line}" if current else line
        if current:
            chunks.append(current)

        for chunk in chunks:
            await self.app.send_message(chat_id, chunk)

    async def send_document(self, chat_id: int, file_path: Path, caption: str = "") -> None:
        """Send a file as a document."""
        await self.app.send_file(chat_id, str(file_path), caption=caption)

    async def get_user_name(self, user_id: int) -> str:
        """Resolve a user ID to a display name."""
        try:
            user = await self.app.get_entity(user_id)
            name = getattr(user, "first_name", "") or ""
            last = getattr(user, "last_name", "") or ""
            if last:
                name = f"{name} {last}"
            return name.strip() or f"User {user_id}"
        except Exception:
            return f"User {user_id}"
