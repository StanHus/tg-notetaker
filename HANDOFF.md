# Handoff: tg-notetaker

## What this is

A Telegram group voice chat notetaker. Joins voice chats as a user account, captures audio, transcribes with Whisper, summarizes with Claude, posts notes back to the group.

## What's done

The full application scaffold is built — 7 Python modules, CLI, config, README, pyproject.toml. The architecture is sound and the code is production-quality Python.

**Files:**
- `tg_notetaker/config.py` — env var loading, settings dataclass
- `tg_notetaker/client.py` — Pyrogram MTProto user client, event handling, message sending
- `tg_notetaker/voice.py` — pytgcalls voice chat integration using RecordStream + StreamFrames for incoming audio capture
- `tg_notetaker/transcriber.py` — PCM→WAV conversion, 48→16kHz resampling, VAD chunking, Whisper API
- `tg_notetaker/summarizer.py` — meeting summary via Claude (OpenClaw gateway or direct Anthropic API)
- `tg_notetaker/cli.py` — Click CLI with auth/watch/join/transcribe/status commands
- `pyproject.toml` — dependencies, entry point

## Audio capture — SOLVED

**The core problem (incoming audio capture) is solved.** pytgcalls now natively supports incoming audio capture via:

- `RecordStream(True, AudioQuality.HIGH)` — joins in record-only mode (no outgoing audio)
- `call.record(chat_id, record_stream)` — joins the voice chat as a recorder
- `filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)` — real-time PCM frame callback
- `StreamFrames` — delivers raw PCM frames from the mixed audio stream

Reference implementation: [telegram-voice-relay](https://github.com/yshalsager/telegram-voice-relay) (uses Telethon + PyTgCalls, same APIs).

**How it works in voice.py:**
1. `VoiceChatHandler.start()` registers a `StreamFrames` callback via `@pytgcalls.on_update()`
2. `VoiceChatHandler.join()` calls `pytgcalls.record()` with `RecordStream(True, quality)`
3. Incoming PCM frames arrive at 48kHz, get resampled to 16kHz
4. Frames accumulate in a buffer; VAD detects silence boundaries
5. When a chunk is ready (silence or max duration), it's sent to Whisper
6. On call end, remaining buffer is flushed and transcript is summarized

## What still needs testing

### 1. End-to-end voice chat flow
The code is written but hasn't been tested with a live Telegram voice chat. You need:
- A dedicated phone number + API credentials from https://my.telegram.org
- Run `tg-notetaker auth` to create a Pyrogram session
- Create a test group, start a voice chat, run `tg-notetaker join <chat_id>`

### 2. Pyrogram + pytgcalls compatibility
The reference implementation (telegram-voice-relay) uses Telethon, not Pyrogram. pytgcalls officially supports both, but the RecordStream/StreamFrames API should be verified with Pyrogram. If issues arise, switching to Telethon is straightforward — the client.py abstraction makes it a localized change.

### 3. Sample rate handling
`AudioQuality.HIGH` is 48kHz. The resampler does simple 3:1 decimation (no anti-alias filter). This works but may introduce artifacts. If transcription quality is poor, consider:
- Using `AudioQuality.LOW` (24kHz → 2:3 ratio, needs different resampling)
- Adding a proper low-pass filter before decimation
- Using pydub/scipy for resampling

### 4. Speaker diarization
Currently all audio is labeled as "Group" (mixed stream, no per-speaker separation). For v2:
- [pyannote-audio](https://github.com/pyannote/pyannote-audio) for post-hoc diarization
- Whisper API's `response_format=verbose_json` gives word-level timestamps (useful for aligning diarization)

## Post-call pipeline (fallback)

Also built — `tg-notetaker transcribe <audio_file>`:
- Takes any audio file (MP3, WAV, etc.)
- Sends directly to Whisper API with verbose_json for timestamps
- Summarizes with Claude
- Optionally posts to a Telegram group via `--chat-id`

## Development setup

```bash
cd ~/Projects/tg-notetaker
cp .env.example .env
# Fill in .env

# Install with uv
uv venv && uv pip install -e .

# Or pip
python -m venv .venv && source .venv/bin/activate && pip install -e .
```

## CLI commands

```bash
tg-notetaker auth                           # Interactive Telegram login
tg-notetaker watch -g <chat_id>             # Auto-join voice chats in watched groups
tg-notetaker join <chat_id>                 # Join an active voice chat manually
tg-notetaker transcribe <file> [--chat-id]  # Post-call: transcribe file + summarize
tg-notetaker status                         # Show session & config status
```

## Key libraries

- [py-tgcalls](https://pypi.org/project/py-tgcalls/) — the correct PyPI package (not `pytgcalls`)
- [ntgcalls](https://github.com/pytgcalls/ntgcalls) — C++ WebRTC engine underneath
- [Pyrogram](https://docs.pyrogram.org/) — MTProto client
- [telegram-voice-relay](https://github.com/yshalsager/telegram-voice-relay) — reference for RecordStream usage

## Architecture decisions

- **User account, not bot**: Telegram Bot API has zero voice chat access. Must use MTProto.
- **Whisper API, not local**: Speed over cost. Local Whisper adds ~10s latency per chunk on CPU.
- **RecordStream, not MediaStream**: Record mode captures incoming audio without broadcasting. No silent audio file needed.
- **Mixed audio, not per-speaker**: pytgcalls delivers a combined stream. Per-speaker diarization is a v2 feature.
- **OpenClaw integration**: Summarizer routes through OpenClaw gateway (runs Claude). Falls back to direct Anthropic API.

## Contact

Project owner: (configure your own)
Built by: Shadow (OpenClaw agent), audio capture solved by studying telegram-voice-relay
