"""Voice chat handler — pytgcalls integration for audio capture.

Uses pytgcalls' RecordStream to capture incoming audio from Telegram
group voice chats. Audio is recorded to a temp MP3 file during the
call, then transcribed via Whisper when the call ends.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from telethon import TelegramClient as TelethonClient
from pytgcalls import PyTgCalls, filters as ptg_filters
from pytgcalls.exceptions import NotInCallError
from pytgcalls.types import (
    AudioQuality,
    ChatUpdate,
    GroupCallConfig,
    RecordStream,
)

from .config import Config
from .transcriber import Transcriber

logger = logging.getLogger(__name__)


@dataclass
class VoiceChatSession:
    """Tracks state for an active voice chat."""

    chat_id: int
    chat_title: str
    start_time: float = field(default_factory=time.time)
    recording_path: Path | None = None
    is_active: bool = True

    @property
    def duration_s(self) -> float:
        return time.time() - self.start_time


class VoiceChatHandler:
    """Manages voice chat joining, audio capture, and transcription.

    Uses pytgcalls' RecordStream to join voice chats in record-only mode
    (no outgoing audio). Audio is recorded to a temporary MP3 file,
    then transcribed via Whisper when the call ends.
    """

    def __init__(
        self,
        app: TelethonClient,
        config: Config,
        transcriber: Transcriber,
    ) -> None:
        self.config = config
        self.transcriber = transcriber
        self._app = app
        self._pytgcalls = PyTgCalls(app)
        self._sessions: dict[int, VoiceChatSession] = {}
        self._on_session_ended: list = []

    @property
    def active_sessions(self) -> dict[int, VoiceChatSession]:
        return {k: v for k, v in self._sessions.items() if v.is_active}

    def on_session_ended(self, callback) -> None:
        """Register a callback for when a voice chat session ends."""
        self._on_session_ended.append(callback)

    async def start(self) -> None:
        """Start the pytgcalls client and register handlers."""
        # Detect when we leave the call (e.g. call ended externally)
        @self._pytgcalls.on_update(
            ptg_filters.chat_update(ChatUpdate.Status.LEFT_CALL)
        )
        async def _on_left_call(_: PyTgCalls, update: ChatUpdate) -> None:
            chat_id = update.chat_id
            if chat_id in self._sessions:
                logger.info(f"Left call in {chat_id} (external)")
                await self.leave(chat_id)

        await self._pytgcalls.start()
        logger.info("PyTgCalls client started")

    async def stop(self) -> None:
        """Stop all sessions and the pytgcalls client."""
        for chat_id in list(self._sessions.keys()):
            await self.leave(chat_id)

    async def join(self, chat_id: int, chat_title: str = "") -> VoiceChatSession:
        """Join a voice chat and start recording to a temp file."""
        if chat_id in self._sessions and self._sessions[chat_id].is_active:
            logger.warning(f"Already in voice chat for {chat_id}")
            return self._sessions[chat_id]

        # Create temp file for recording
        tmp = tempfile.NamedTemporaryFile(
            suffix=".mp3", prefix="vc_recording_", delete=False
        )
        recording_path = Path(tmp.name)
        tmp.close()

        session = VoiceChatSession(
            chat_id=chat_id,
            chat_title=chat_title or str(chat_id),
            recording_path=recording_path,
        )
        self._sessions[chat_id] = session

        try:
            record_stream = RecordStream(
                audio=str(recording_path),
                audio_parameters=AudioQuality.HIGH,
            )
            config = GroupCallConfig(auto_start=False)

            await self._pytgcalls.record(
                chat_id,
                record_stream,
                config=config,
            )
            logger.info(
                f"Joined voice chat in {chat_title} ({chat_id}) — "
                f"recording to {recording_path}"
            )

        except Exception as e:
            logger.error(f"Failed to join voice chat {chat_id}: {e}")
            session.is_active = False
            recording_path.unlink(missing_ok=True)
            raise

        return session

    async def leave(self, chat_id: int) -> None:
        """Leave a voice chat and trigger transcription."""
        session = self._sessions.get(chat_id)
        if not session or not session.is_active:
            return

        session.is_active = False

        # Leave the call first so the recording file is finalized
        try:
            await self._pytgcalls.leave_call(chat_id)
        except (NotInCallError, Exception) as e:
            logger.debug(f"leave_call {chat_id}: {e}")

        # Small delay for file finalization
        await asyncio.sleep(0.5)

        logger.info(
            f"Left voice chat in {session.chat_title} "
            f"(duration: {session.duration_s:.0f}s)"
        )

        # Transcribe the recording
        transcript = ""
        if session.recording_path and session.recording_path.exists():
            file_size = session.recording_path.stat().st_size
            if file_size > 1000:  # Skip tiny/empty files
                logger.info(
                    f"Transcribing {session.recording_path.name} "
                    f"({file_size / 1024:.0f} KiB)"
                )
                transcript = await self.transcriber.transcribe_file(
                    session.recording_path
                )
            else:
                logger.warning(
                    f"Recording too small ({file_size} bytes), skipping"
                )
                transcript = "(No speech detected)"
        else:
            transcript = "(No recording file)"

        # Notify listeners
        for cb in self._on_session_ended:
            try:
                await cb(chat_id, session, transcript)
            except Exception as e:
                logger.error(f"Session end callback error: {e}")

        # Clean up temp file
        if session.recording_path:
            session.recording_path.unlink(missing_ok=True)

    async def handle_voice_chat_ended(self, chat_id: int, duration: int) -> None:
        """Handle a voice chat end event from Telegram."""
        if chat_id in self._sessions:
            await self.leave(chat_id)
