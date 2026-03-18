"""Meeting summarizer — generates notes from transcripts via Claude or OpenClaw."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from .config import Config

logger = logging.getLogger(__name__)

SUMMARY_PROMPT = """You are a meeting notetaker for an ongoing group. You maintain continuity across meetings — tracking decisions, evolving priorities, and how the group's thinking changes over time.

{previous_context}

Given the following voice chat transcript, produce:

1. A brief 2-3 sentence **Summary** at the top
2. **Key Points** — the main topics discussed
3. **Decisions** — any decisions that were made (note if they change/override prior decisions)
4. **Action Items** — tasks assigned to specific people (if identifiable)
5. **Updated Priorities** — if the discussion shifted priorities from previous meetings, note what changed and why

Format the output as clean markdown. Be concise. If the transcript is short or trivial, keep the summary proportionally brief. If there are no previous meetings, skip the "Updated Priorities" section.

Transcript:
{transcript}"""


@dataclass
class MeetingNotes:
    """Structured meeting notes with summary and transcript."""

    chat_id: int
    chat_title: str
    duration_s: float
    summary: str
    transcript: str

    @property
    def summary_message(self) -> str:
        """Formatted summary for posting to chat."""
        duration_min = int(self.duration_s) // 60
        duration_sec = int(self.duration_s) % 60
        header = f"📝 **Meeting Notes** — {self.chat_title} ({duration_min}m {duration_sec}s)"
        return f"{header}\n\n{self.summary}"

    @property
    def transcript_message(self) -> str:
        """Formatted transcript for posting to chat."""
        return f"📜 **Full Transcript**\n\n{self.transcript}"


class Summarizer:
    """Generates meeting summaries from transcripts."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
        )

    async def summarize(
        self,
        transcript: str,
        chat_id: int,
        chat_title: str,
        duration_s: float,
        previous_context: str = "",
    ) -> MeetingNotes:
        """Generate meeting notes from a transcript."""
        if not transcript or transcript == "(No speech detected)":
            return MeetingNotes(
                chat_id=chat_id,
                chat_title=chat_title,
                duration_s=duration_s,
                summary="No speech was detected during this voice chat.",
                transcript=transcript,
            )

        summary = await self._generate_summary(transcript, previous_context)

        return MeetingNotes(
            chat_id=chat_id,
            chat_title=chat_title,
            duration_s=duration_s,
            summary=summary,
            transcript=transcript,
        )

    async def _generate_summary(
        self, transcript: str, previous_context: str = ""
    ) -> str:
        """Generate a summary using OpenClaw or Anthropic API."""
        prompt = SUMMARY_PROMPT.format(
            transcript=transcript,
            previous_context=previous_context or "(No previous meetings)",
        )

        if self.config.has_openclaw:
            return await self._summarize_via_openclaw(prompt)
        elif self.config.has_anthropic:
            return await self._summarize_via_anthropic(prompt)
        else:
            logger.warning("No summarization backend configured, returning raw transcript")
            return "⚠️ No AI summarization configured. Set OPENCLAW_GATEWAY_URL or ANTHROPIC_API_KEY.\n\nRaw transcript above."

    async def _summarize_via_openclaw(self, prompt: str) -> str:
        """Send summary request through OpenClaw gateway."""
        try:
            response = await self._client.post(
                f"{self.config.openclaw_gateway_url}/api/chat",
                headers={
                    "Authorization": f"Bearer {self.config.openclaw_gateway_token}",
                    "Content-Type": "application/json",
                },
                json={"message": prompt},
            )
            response.raise_for_status()
            data = response.json()
            return data.get("reply", data.get("message", str(data)))
        except Exception as e:
            logger.error(f"OpenClaw summarization failed: {e}")
            if self.config.has_anthropic:
                logger.info("Falling back to Anthropic API")
                return await self._summarize_via_anthropic(prompt)
            return f"⚠️ Summarization failed: {e}"

    async def _summarize_via_anthropic(self, prompt: str) -> str:
        """Send summary request directly to Anthropic API."""
        try:
            response = await self._client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.config.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "claude-sonnet-4-20250514",
                    "max_tokens": 2048,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            response.raise_for_status()
            data = response.json()
            return data["content"][0]["text"]
        except Exception as e:
            logger.error(f"Anthropic summarization failed: {e}")
            return f"⚠️ Summarization failed: {e}"

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()
