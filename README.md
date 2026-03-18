# tg-notetaker

Telegram group voice chat notetaker — joins voice chats, transcribes with Whisper, and posts AI-generated meeting notes back to the group.

## How it works

1. A **dedicated Telegram user account** (not a bot) joins group voice chats via [pytgcalls](https://github.com/pytgcalls/pytgcalls)
2. Raw audio from each participant is captured, buffered, and chunked by silence detection
3. Audio chunks are sent to **OpenAI Whisper API** for transcription with speaker labels
4. When the voice chat ends, the full transcript is summarized via **Claude** (through OpenClaw or direct Anthropic API)
5. Summary + transcript are posted back to the group chat

## ⚠️ Important notes

- **Requires a user account** — Telegram bots cannot join voice chats. You need a dedicated phone number/account for the listener.
- **ToS gray area** — Automating a user account technically violates Telegram's Terms of Service. Use at your own risk.
- **Group voice chats only** — 1-on-1 calls are E2E encrypted and cannot be accessed.

## Setup

### 1. Get Telegram API credentials

Go to [my.telegram.org](https://my.telegram.org), create an app, and note your `api_id` and `api_hash`.

### 2. Configure

```bash
cp .env.example .env
# Edit .env with your credentials
```

### 3. Install

```bash
# With uv (recommended)
uv pip install -e .

# Or with pip
pip install -e .
```

### 4. Authenticate

```bash
tg-notetaker auth
# Follow the prompts — enter phone code and optional 2FA
```

### 5. Run

```bash
# Watch specific groups for voice chats (auto-join)
tg-notetaker watch --groups -1001234567890 --groups -1009876543210

# Or join an active voice chat manually
tg-notetaker join -1001234567890

# Check status
tg-notetaker status
```

## Configuration

All config is via environment variables (or `.env` file):

| Variable | Required | Description |
|----------|----------|-------------|
| `TG_API_ID` | ✅ | Telegram API ID from my.telegram.org |
| `TG_API_HASH` | ✅ | Telegram API hash |
| `TG_PHONE` | ✅ | Phone number for listener account (+international format) |
| `OPENAI_API_KEY` | ✅ | OpenAI API key for Whisper transcription |
| `OPENCLAW_GATEWAY_URL` | | OpenClaw gateway URL for AI summary |
| `OPENCLAW_GATEWAY_TOKEN` | | OpenClaw gateway auth token |
| `ANTHROPIC_API_KEY` | | Anthropic API key (fallback summarizer) |
| `WATCH_GROUPS` | | Comma-separated chat IDs to auto-watch |

## Architecture

```
Telegram Group Voice Chat
  ↓ (MTProto + pytgcalls)
tg_notetaker/client.py     — Pyrogram user client, event handling
tg_notetaker/voice.py      — pytgcalls voice chat join/capture
tg_notetaker/transcriber.py — Audio chunking, VAD, Whisper API
tg_notetaker/summarizer.py  — Claude/OpenClaw meeting summary
tg_notetaker/cli.py         — Click CLI (auth/watch/join/status)
tg_notetaker/config.py      — Env var loading
```

## Audio pipeline

- pytgcalls delivers raw PCM: 48kHz, 16-bit, mono
- Downsampled to 16kHz for Whisper
- Voice Activity Detection (webrtcvad) chunks by silence (>1.5s) or max duration (30s)
- Each chunk is transcribed independently with speaker labels
- Segments are sorted by timestamp for the final transcript

## License

MIT
