"""Audio transcription — chunking, VAD, and Whisper API."""

from __future__ import annotations

import io
import logging
import struct
import wave
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx
import webrtcvad

from .config import Config

logger = logging.getLogger(__name__)


@dataclass
class TranscriptSegment:
    """A single transcribed segment with speaker and timing info."""

    speaker_id: int
    speaker_name: str
    text: str
    start_time_s: float
    end_time_s: float

    @property
    def timestamp(self) -> str:
        """Format start time as [MM:SS]."""
        minutes = int(self.start_time_s) // 60
        seconds = int(self.start_time_s) % 60
        return f"[{minutes:02d}:{seconds:02d}]"

    def __str__(self) -> str:
        return f"{self.timestamp} {self.speaker_name}: {self.text}"


@dataclass
class SpeakerBuffer:
    """Accumulates audio data for one speaker."""

    speaker_id: int
    speaker_name: str
    frames: bytearray = field(default_factory=bytearray)
    start_time_s: float = 0.0
    silence_frames: int = 0

    @property
    def duration_s(self) -> float:
        """Duration of buffered audio in seconds (16-bit mono)."""
        # 2 bytes per sample at the target sample rate
        return len(self.frames) / (16_000 * 2)

    def reset(self, new_start: float = 0.0) -> None:
        self.frames = bytearray()
        self.start_time_s = new_start
        self.silence_frames = 0


class AudioChunker:
    """Chunks raw PCM audio by silence detection or max duration."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.vad = webrtcvad.Vad(2)  # aggressiveness 0-3, 2 = balanced
        # VAD needs 16kHz, 16-bit mono, frames of 10/20/30ms
        self.frame_duration_ms = 30
        self.frame_size = int(16_000 * self.frame_duration_ms / 1000) * 2  # bytes
        self.silence_frames_threshold = int(
            config.silence_threshold_ms / self.frame_duration_ms
        )

    def is_speech(self, frame: bytes) -> bool:
        """Check if a 30ms frame contains speech."""
        try:
            return self.vad.is_speech(frame, 16_000)
        except Exception:
            return True  # assume speech on VAD error

    def should_chunk(self, buffer: SpeakerBuffer) -> bool:
        """Check if buffer should be chunked (silence or max duration)."""
        if buffer.duration_s >= self.config.max_chunk_duration_s:
            return True
        if buffer.silence_frames >= self.silence_frames_threshold and len(buffer.frames) > 0:
            return True
        return False


class Transcriber:
    """Handles audio transcription via OpenAI Whisper API."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.chunker = AudioChunker(config)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=5),
        )
        self._segments: list[TranscriptSegment] = []

    @property
    def segments(self) -> list[TranscriptSegment]:
        return list(self._segments)

    def pcm_to_wav(self, pcm_data: bytes, sample_rate: int = 16_000) -> bytes:
        """Convert raw PCM (16-bit mono) to WAV format."""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # 16-bit
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_data)
        return buf.getvalue()

    def resample_48k_to_16k(self, pcm_48k: bytes, channels: int = 2) -> bytes:
        """Downsample from 48kHz to 16kHz mono.

        Handles both mono and stereo input. For stereo, averages L+R
        channels first. Then does 3:1 decimation (48000/16000 = 3).
        """
        # 16-bit samples = 2 bytes each
        samples = struct.unpack(f"<{len(pcm_48k) // 2}h", pcm_48k)

        if channels == 2:
            # Stereo → mono: average left and right channels
            mono = []
            for i in range(0, len(samples) - 1, 2):
                mono.append((samples[i] + samples[i + 1]) // 2)
            samples = mono

        # Take every 3rd sample (48000/16000 = 3)
        downsampled = samples[::3]
        return struct.pack(f"<{len(downsampled)}h", *downsampled)

    async def transcribe_chunk(
        self,
        pcm_data: bytes,
        speaker_id: int,
        speaker_name: str,
        start_time_s: float,
    ) -> TranscriptSegment | None:
        """Send an audio chunk to Whisper API for transcription."""
        if len(pcm_data) < 1600:  # too short, skip
            return None

        wav_data = self.pcm_to_wav(pcm_data, sample_rate=16_000)
        duration_s = len(pcm_data) / (16_000 * 2)

        try:
            response = await self._client.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.config.openai_api_key}"},
                files={"file": ("audio.wav", wav_data, "audio/wav")},
                data={
                    "model": "whisper-1",
                    "response_format": "text",
                    "language": "en",
                },
            )
            response.raise_for_status()
            text = response.text.strip()

            if not text:
                return None

            segment = TranscriptSegment(
                speaker_id=speaker_id,
                speaker_name=speaker_name,
                text=text,
                start_time_s=start_time_s,
                end_time_s=start_time_s + duration_s,
            )
            self._segments.append(segment)
            logger.info(f"Transcribed: {segment}")
            return segment

        except httpx.HTTPStatusError as e:
            logger.error(f"Whisper API error: {e.response.status_code} {e.response.text}")
            return None
        except Exception as e:
            logger.error(f"Transcription failed: {e}")
            return None

    async def transcribe_file(self, audio_path: "Path") -> str:
        """Transcribe an audio file via Whisper API.

        Sends the file directly — Whisper handles MP3, WAV, etc.
        Returns formatted transcript with timestamps.
        """
        from pathlib import Path

        audio_path = Path(audio_path)
        logger.info(f"Transcribing file: {audio_path.name}")

        try:
            with open(audio_path, "rb") as f:
                response = await self._client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={
                        "Authorization": f"Bearer {self.config.openai_api_key}",
                    },
                    files={"file": (audio_path.name, f, "audio/mpeg")},
                    data={
                        "model": "whisper-1",
                        "response_format": "verbose_json",
                    },
                    timeout=300.0,
                )
            response.raise_for_status()
            result = response.json()

            # Build transcript with timestamps
            segments = result.get("segments", [])
            if segments:
                for seg in segments:
                    start = seg.get("start", 0.0)
                    end = seg.get("end", start)
                    text = seg.get("text", "").strip()
                    if text:
                        self._segments.append(
                            TranscriptSegment(
                                speaker_id=0,
                                speaker_name="Speaker",
                                text=text,
                                start_time_s=start,
                                end_time_s=end,
                            )
                        )
            else:
                text = result.get("text", "").strip()
                if text:
                    self._segments.append(
                        TranscriptSegment(
                            speaker_id=0,
                            speaker_name="Speaker",
                            text=text,
                            start_time_s=0.0,
                            end_time_s=result.get("duration", 0.0),
                        )
                    )

            transcript = self.get_full_transcript()
            logger.info(
                f"Transcribed {result.get('duration', 0):.0f}s, "
                f"{len(self._segments)} segments"
            )
            return transcript

        except Exception as e:
            logger.error(f"File transcription failed: {e}")
            return f"(Transcription failed: {e})"

    def get_full_transcript(self) -> str:
        """Get the full transcript as formatted text."""
        if not self._segments:
            return "(No speech detected)"

        sorted_segments = sorted(self._segments, key=lambda s: s.start_time_s)
        return "\n".join(str(s) for s in sorted_segments)

    def reset(self) -> None:
        """Clear all accumulated segments."""
        self._segments.clear()

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()
