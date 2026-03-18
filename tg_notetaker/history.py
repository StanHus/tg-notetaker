"""Meeting history — persistent storage for transcripts and summaries.

Stores all meeting notes as a JSON-lines file per group. Provides
context retrieval for the summarizer so Claude can reference past
discussions, track evolving decisions, and maintain continuity.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_HISTORY_DIR = Path("history")


@dataclass
class MeetingRecord:
    """A single meeting's data."""

    chat_id: int
    chat_title: str
    timestamp: float
    duration_s: float
    transcript: str
    summary: str
    participant_count: int = 0

    @property
    def date_str(self) -> str:
        """Human-readable date."""
        from datetime import datetime, timezone
        dt = datetime.fromtimestamp(self.timestamp, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M UTC")

    def to_context_block(self, index: int) -> str:
        """Format this meeting as a context block for the summarizer."""
        duration_min = int(self.duration_s) // 60
        duration_sec = int(self.duration_s) % 60
        return (
            f"--- Meeting #{index} ({self.date_str}, "
            f"{duration_min}m{duration_sec}s) ---\n"
            f"Summary:\n{self.summary}\n"
        )


class MeetingHistory:
    """Manages persistent meeting history per group.

    Stores records as JSON-lines files in a directory, one file per
    chat_id. Provides methods to add records and retrieve recent
    context for the summarizer.
    """

    def __init__(self, history_dir: Path | str | None = None) -> None:
        self.history_dir = Path(history_dir or DEFAULT_HISTORY_DIR)
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def _path_for_chat(self, chat_id: int) -> Path:
        """Get the history file path for a chat."""
        # Use abs value for filename since chat_ids are negative
        return self.history_dir / f"chat_{abs(chat_id)}.jsonl"

    def add(self, record: MeetingRecord) -> None:
        """Append a meeting record to the history file."""
        path = self._path_for_chat(record.chat_id)
        with open(path, "a") as f:
            f.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
        logger.info(
            f"Saved meeting record for {record.chat_title} "
            f"({record.date_str}, {record.duration_s:.0f}s)"
        )

    def get_recent(self, chat_id: int, limit: int = 10) -> list[MeetingRecord]:
        """Get the most recent meetings for a chat."""
        path = self._path_for_chat(chat_id)
        if not path.exists():
            return []

        records = []
        for line in path.read_text().strip().split("\n"):
            if not line:
                continue
            try:
                data = json.loads(line)
                records.append(MeetingRecord(**data))
            except (json.JSONDecodeError, TypeError) as e:
                logger.warning(f"Skipping malformed history line: {e}")

        return records[-limit:]

    def get_context(self, chat_id: int, limit: int = 5) -> str:
        """Build a context string from recent meetings for the summarizer.

        Returns a formatted block of previous meeting summaries that can
        be injected into the summarization prompt.
        """
        records = self.get_recent(chat_id, limit=limit)
        if not records:
            return ""

        blocks = []
        for i, record in enumerate(records, 1):
            if record.summary and record.summary.strip():
                blocks.append(record.to_context_block(i))

        if not blocks:
            return ""

        return (
            "## Previous Meetings\n"
            "The following are summaries from previous voice chats in this group. "
            "Use them to maintain continuity — reference prior decisions, track "
            "how topics evolved, and note if the group changed its mind on anything.\n\n"
            + "\n".join(blocks)
        )

    def get_all_chats(self) -> list[int]:
        """List all chat_ids that have history."""
        chats = []
        for path in self.history_dir.glob("chat_*.jsonl"):
            try:
                chat_id = -int(path.stem.replace("chat_", ""))
                chats.append(chat_id)
            except ValueError:
                pass
        return chats

    def count(self, chat_id: int) -> int:
        """Count total meetings for a chat."""
        path = self._path_for_chat(chat_id)
        if not path.exists():
            return 0
        return sum(1 for line in path.read_text().strip().split("\n") if line)
