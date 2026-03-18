"""CLI interface — auth, watch, join, transcribe, status commands."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import tempfile
from pathlib import Path

import click

from .config import Config, load_config


def setup_logging(verbose: bool = False) -> None:
    """Configure logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Quiet noisy libraries
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("pytgcalls").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


@click.group()
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging")
@click.option("--env-file", type=click.Path(exists=True), help="Path to .env file")
@click.pass_context
def main(ctx: click.Context, verbose: bool, env_file: str | None) -> None:
    """tg-notetaker — Telegram group voice chat notetaker."""
    setup_logging(verbose)
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    ctx.obj["env_file"] = env_file


@main.command()
@click.pass_context
def auth(ctx: click.Context) -> None:
    """Authenticate with Telegram (interactive login)."""
    config = load_config(ctx.obj.get("env_file"))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    from telethon import TelegramClient

    async def do_auth() -> None:
        session_dir = Path(config.session_dir)
        session_dir.mkdir(parents=True, exist_ok=True)

        client = TelegramClient(
            str(session_dir / "tg_notetaker_telethon"),
            config.tg_api_id,
            config.tg_api_hash,
            loop=loop,
        )
        click.echo("Starting Telegram authentication...")
        click.echo("You will be prompted for your phone code and optional 2FA password.")
        await client.start(phone=config.tg_phone)
        me = await client.get_me()
        click.echo(f"\n✓ Authenticated as {me.first_name} (id={me.id})")
        click.echo(f"  Session saved to {config.session_dir}/")
        await client.disconnect()

    loop.run_until_complete(do_auth())


@main.command()
@click.option(
    "--groups",
    "-g",
    multiple=True,
    type=int,
    help="Chat IDs to watch (overrides WATCH_GROUPS env var)",
)
@click.pass_context
def watch(ctx: click.Context, groups: tuple[int, ...]) -> None:
    """Watch groups for voice chats — auto-join, transcribe, and summarize."""
    config = load_config(ctx.obj.get("env_file"))

    # Override watch groups if provided via CLI
    if groups:
        config = Config(
            tg_api_id=config.tg_api_id,
            tg_api_hash=config.tg_api_hash,
            tg_phone=config.tg_phone,
            openai_api_key=config.openai_api_key,
            openclaw_gateway_url=config.openclaw_gateway_url,
            openclaw_gateway_token=config.openclaw_gateway_token,
            anthropic_api_key=config.anthropic_api_key,
            watch_groups=list(groups),
        )

    if not config.watch_groups:
        click.echo("Error: No groups to watch. Use --groups or set WATCH_GROUPS in .env")
        sys.exit(1)

    click.echo(f"Watching {len(config.watch_groups)} group(s) for voice chats...")
    click.echo(f"  Groups: {', '.join(str(g) for g in config.watch_groups)}")
    click.echo(
        f"  Summarizer: "
        f"{'OpenClaw' if config.has_openclaw else 'Anthropic' if config.has_anthropic else 'None (transcript only)'}"
    )
    click.echo("Press Ctrl+C to stop.\n")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(_run_watcher(config, loop))


@main.command()
@click.argument("chat_id", type=int)
@click.pass_context
def join(ctx: click.Context, chat_id: int) -> None:
    """Manually join an active voice chat and start transcribing."""
    config = load_config(ctx.obj.get("env_file"))
    click.echo(f"Joining voice chat in {chat_id}...")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(_run_single_join(config, loop, chat_id))


@main.command()
@click.argument("audio_file", type=click.Path(exists=True))
@click.option("--chat-id", "-c", type=int, default=0, help="Chat ID to post results to")
@click.option("--title", "-t", default="Meeting", help="Title for the meeting notes")
@click.option("--language", "-l", default="en", help="Audio language (ISO 639-1)")
@click.pass_context
def transcribe(ctx: click.Context, audio_file: str, chat_id: int, title: str, language: str) -> None:
    """Transcribe an audio file and generate meeting notes.

    This is the fallback post-call pipeline: someone records the call
    externally, then this command does Whisper transcription + Claude
    summarization from the file.
    """
    config = load_config(ctx.obj.get("env_file"), require_telegram=bool(chat_id))
    click.echo(f"Transcribing {audio_file}...")

    asyncio.run(_run_transcribe(config, audio_file, chat_id, title, language))


@main.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Show the status of active voice chat sessions."""
    config = load_config(ctx.obj.get("env_file"), require_telegram=False)
    session_dir = Path(config.session_dir)

    if session_dir.exists():
        sessions = list(session_dir.glob("*.session"))
        if sessions:
            click.echo(f"Session files: {len(sessions)}")
            for s in sessions:
                click.echo(f"  - {s.name}")
        else:
            click.echo("No session files found. Run 'tg-notetaker auth' first.")
    else:
        click.echo("Session directory not found. Run 'tg-notetaker auth' first.")

    click.echo(
        f"\nConfig: "
        f"{'OpenClaw' if config.has_openclaw else 'Anthropic' if config.has_anthropic else 'No summarizer'}"
    )
    click.echo(f"Watch groups: {config.watch_groups or '(none configured)'}")


# ---------------------------------------------------------------------------
# Internal runners
# ---------------------------------------------------------------------------


def _extract_takeaways(summary: str, max_items: int = 4) -> str:
    """Extract a few key bullet points from the full summary."""
    lines = summary.strip().split("\n")
    bullets = []
    for line in lines:
        stripped = line.strip()
        # Grab markdown bullet points
        if stripped.startswith(("- ", "* ", "• ")):
            # Skip meta-items like "No action items"
            if "no " in stripped.lower() and ("action" in stripped.lower() or "decision" in stripped.lower()):
                continue
            bullets.append(stripped)
            if len(bullets) >= max_items:
                break
    return "\n".join(bullets)


async def _run_watcher(config: Config, loop: asyncio.AbstractEventLoop) -> None:
    """Main event loop for watching groups."""
    from .client import TelegramClient
    from .history import MeetingHistory, MeetingRecord
    from .summarizer import Summarizer
    from .transcriber import Transcriber
    from .voice import VoiceChatHandler

    client = TelegramClient(config)
    transcriber = Transcriber(config)
    summarizer = Summarizer(config)
    history = MeetingHistory(Path(config.session_dir).parent / "history")

    client.create(loop=loop)

    voice = VoiceChatHandler(
        app=client.app,
        config=config,
        transcriber=transcriber,
    )

    # Shadow bot ID for forwarding notes
    shadow_bot_id = config.shadow_bot_id

    # Auto-join when a voice chat starts
    async def on_vc_started(chat_id: int, chat_title: str) -> None:
        meeting_count = history.count(chat_id)
        click.echo(
            f"🎙️  Voice chat started in {chat_title} — joining... "
            f"(meeting #{meeting_count + 1})"
        )
        await voice.join(chat_id, chat_title)

    # Handle voice chat ending
    async def on_vc_ended_event(chat_id: int, duration: int) -> None:
        await voice.handle_voice_chat_ended(chat_id, duration)

    # Post notes when session ends
    async def on_session_ended(
        chat_id: int, session, transcript: str
    ) -> None:
        click.echo(f"📝 Voice chat ended in {session.chat_title} — generating notes...")

        # Get context from previous meetings
        previous_context = history.get_context(chat_id, limit=5)
        if previous_context:
            click.echo(f"  Using context from {history.count(chat_id)} previous meeting(s)")

        notes = await summarizer.summarize(
            transcript=transcript,
            chat_id=chat_id,
            chat_title=session.chat_title,
            duration_s=session.duration_s,
            previous_context=previous_context,
        )

        # Post a minimal confirmation to the group — just key takeaways
        duration_min = int(session.duration_s) // 60
        duration_sec = int(session.duration_s) % 60

        # Extract key takeaways (first few bullet points from summary)
        takeaways = _extract_takeaways(notes.summary)
        group_msg = (
            f"📝 Notes taken ({duration_min}m {duration_sec}s)"
        )
        if takeaways:
            group_msg += f"\n\n**Key takeaways:**\n{takeaways}"

        await client.send_message(chat_id, group_msg)

        # Save to persistent history
        history.add(MeetingRecord(
            chat_id=chat_id,
            chat_title=session.chat_title,
            timestamp=session.start_time,
            duration_s=session.duration_s,
            transcript=transcript,
            summary=notes.summary,
        ))

        # Forward full notes to Shadow — both in group (so Shadow has
        # context in the group session) and in DM (for persistent access)
        if shadow_bot_id:
            try:
                shadow_summary = (
                    f"📋 Meeting notes "
                    f"({duration_min}m {duration_sec}s):\n\n"
                    f"{notes.summary}"
                )
                # Truncate if needed
                if len(shadow_summary) > 4096:
                    shadow_summary = shadow_summary[:4090] + "\n..."

                # Post in group mentioning Shadow so it enters his context
                await client.send_message(chat_id, shadow_summary)

                # Also send full transcript to Shadow DM for deep access
                dm_msg = (
                    f"📋 Meeting notes from **{session.chat_title}** "
                    f"({duration_min}m {duration_sec}s)\n\n"
                    f"{notes.summary}\n\n"
                    f"---\n📜 Transcript:\n{transcript}"
                )
                if len(dm_msg) <= 4096:
                    await client.send_message(shadow_bot_id, dm_msg)
                else:
                    await client.send_message(
                        shadow_bot_id,
                        f"📋 Meeting notes from **{session.chat_title}**\n\n{notes.summary}"
                    )
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", prefix="transcript_", delete=False
                    ) as f:
                        f.write(transcript)
                        f.flush()
                        await client.send_document(
                            shadow_bot_id,
                            Path(f.name),
                            caption=f"📜 Transcript — {session.chat_title}",
                        )
                click.echo(f"  → Forwarded to Shadow (group + DM)")
            except Exception as e:
                click.echo(f"  ⚠ Could not forward to Shadow: {e}")

        click.echo(f"✓ Notes posted to {session.chat_title}")

    client.on_voice_chat_started(on_vc_started)
    client.on_voice_chat_ended(on_vc_ended_event)
    voice.on_session_ended(on_session_ended)

    # Graceful shutdown
    stop_event = asyncio.Event()

    def signal_handler() -> None:
        click.echo("\nShutting down...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, signal_handler)

    try:
        await client.start()
        await voice.start()
        click.echo("✓ Ready — listening for voice chats\n")

        # Telethon needs catch_up to start receiving updates
        await client.app.catch_up()

        await stop_event.wait()
    finally:
        await voice.stop()
        await client.stop()
        await transcriber.close()
        await summarizer.close()


async def _run_single_join(
    config: Config, loop: asyncio.AbstractEventLoop, chat_id: int
) -> None:
    """Join a single voice chat, transcribe until it ends."""
    from .client import TelegramClient
    from .summarizer import Summarizer
    from .transcriber import Transcriber
    from .voice import VoiceChatHandler

    client = TelegramClient(config)
    transcriber = Transcriber(config)
    summarizer = Summarizer(config)

    client.create(loop=loop)

    voice = VoiceChatHandler(
        app=client.app,
        config=config,
        transcriber=transcriber,
    )

    done_event = asyncio.Event()

    async def on_session_ended(cid: int, session, transcript: str) -> None:
        click.echo(f"\n📝 Generating notes...")
        notes = await summarizer.summarize(
            transcript=transcript,
            chat_id=cid,
            chat_title=session.chat_title,
            duration_s=session.duration_s,
        )
        await client.send_message(cid, notes.summary_message)

        if len(notes.transcript_message) <= 4096:
            await client.send_message(cid, notes.transcript_message)
        else:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", prefix="transcript_", delete=False
            ) as f:
                f.write(notes.transcript)
                f.flush()
                await client.send_document(cid, Path(f.name), caption="📜 Full Transcript")

        click.echo(f"✓ Notes posted")
        done_event.set()

    voice.on_session_ended(on_session_ended)

    # Handle voice chat end events
    async def on_vc_ended(cid: int, duration: int) -> None:
        if cid == chat_id:
            await voice.handle_voice_chat_ended(cid, duration)

    client.on_voice_chat_ended(on_vc_ended)

    def signal_handler() -> None:
        click.echo("\nStopping...")
        done_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, signal_handler)

    try:
        await client.start()
        await voice.start()
        await voice.join(chat_id)
        click.echo("✓ Joined — transcribing. Press Ctrl+C to stop.\n")
        await done_event.wait()
    finally:
        await voice.stop()
        await client.stop()
        await transcriber.close()
        await summarizer.close()


async def _run_transcribe(
    config: Config, audio_file: str, chat_id: int, title: str, language: str
) -> None:
    """Transcribe an audio file and optionally post notes to a chat."""
    import httpx

    from .summarizer import Summarizer

    summarizer = Summarizer(config)

    audio_path = Path(audio_file)
    click.echo(f"  File: {audio_path.name} ({audio_path.stat().st_size / 1024 / 1024:.1f} MiB)")

    # Send audio file directly to Whisper API
    click.echo("  Sending to Whisper API...")
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0)) as http:
        with open(audio_path, "rb") as f:
            response = await http.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {config.openai_api_key}"},
                files={"file": (audio_path.name, f, "audio/mpeg")},
                data={
                    "model": "whisper-1",
                    "response_format": "verbose_json",
                    "language": language,
                },
            )
        response.raise_for_status()
        result = response.json()

    transcript_text = result.get("text", "")
    duration_s = result.get("duration", 0.0)

    # Format transcript with timestamps if available
    segments = result.get("segments", [])
    if segments:
        formatted_lines = []
        for seg in segments:
            start = int(seg.get("start", 0))
            minutes, seconds = divmod(start, 60)
            text = seg.get("text", "").strip()
            if text:
                formatted_lines.append(f"[{minutes:02d}:{seconds:02d}] {text}")
        transcript = "\n".join(formatted_lines)
    else:
        transcript = transcript_text

    click.echo(f"  Transcribed {duration_s:.0f}s of audio")
    click.echo(f"  Transcript length: {len(transcript)} chars\n")

    # Generate summary
    click.echo("Generating summary...")
    notes = await summarizer.summarize(
        transcript=transcript,
        chat_id=chat_id,
        chat_title=title,
        duration_s=duration_s,
    )

    click.echo(f"\n{'='*60}")
    click.echo(notes.summary_message)
    click.echo(f"\n{'='*60}")
    click.echo(notes.transcript_message)
    click.echo(f"{'='*60}\n")

    # Post to chat if requested
    if chat_id:
        from .client import TelegramClient

        tg_client = TelegramClient(config)
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        tg_client.create(loop=loop)
        try:
            await tg_client.start()
            await tg_client.send_message(chat_id, notes.summary_message)

            if len(notes.transcript_message) <= 4096:
                await tg_client.send_message(chat_id, notes.transcript_message)
            else:
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", prefix="transcript_", delete=False
                ) as f:
                    f.write(notes.transcript)
                    f.flush()
                    await tg_client.send_document(
                        chat_id, Path(f.name), caption="📜 Full Transcript"
                    )
            click.echo(f"✓ Notes posted to chat {chat_id}")
        finally:
            await tg_client.stop()
    else:
        click.echo("Tip: use --chat-id to post notes directly to a Telegram group")

    await summarizer.close()


if __name__ == "__main__":
    main()
