# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This is a fork of the [karfly/chatgpt_telegram_bot](https://github.com/karfly/chatgpt_telegram_bot) project, repurposed to run as a single-purpose **voice-transcription "Secretary" bot** deployed on a Raspberry Pi. Most of the original project's multi-chat-mode ChatGPT/DALL-E/Vision functionality is still present in the code but is no longer reachable in practice — `register_user_if_not_exists` in `bot/bot.py` always forces `current_chat_mode` to `"secretary"`, and `config/chat_modes.yml` only defines that one mode. Voice message transcription is the actual product feature.

## Running the bot

There is no test suite, linter config, or package build step in this repo — the only "commands" are running/deploying the bot itself.

Local setup (first time):
```bash
cp config/config.example.yml config/config.yml   # then fill in telegram_token / openai_api_key
cp config/config.example.env config/config.env
```

Run directly:
```bash
python3 bot/bot.py
```

Run via Docker (as deployed on the Pi):
```bash
docker-compose up --build
```

`rebuild_run.sh` is the manual redeploy script used on the target host: it stops/removes the old container and image, then rebuilds. It does not `docker run` the new image afterward — that's expected to happen via `docker-compose up` separately or an external supervisor.

## Configuration loading (`bot/config.py`)

All runtime config is assembled at import time from `config/`:
- `config.yml` — non-secret feature toggles, `transcription:` block (provider/openai/local sub-keys), `allowed_telegram_usernames`, etc.
- `config.env` — secrets only: `TELEGRAM_TOKEN`, `OPENAI_API_KEY`, plus the (effectively dead) Mongo-related vars — see Database section.
- `chat_modes.yml` — chat mode definitions (only `secretary` is defined)
- `models.yml` — model metadata/pricing used for `/balance` and `/settings`

`config.example.yml` / `config.example.env` are the templates; real `config.yml` / `config.env` are gitignored.

**Secrets live only in `config/config.env`, never in `config.yml`.** This is enforced by `.claude/settings.json`, which denies Claude Code `Read`/`Grep`/`Glob` on `config/config.env` — don't try to work around that to "check" the tokens; treat the file as write-only from this assistant's perspective. If a task needs a value from it, ask the user to confirm it out of band instead.

## Database: two implementations, only one is live

- **`bot/databasefake.py`** — in-memory, list-based `Database` class. This is what `bot/bot.py` actually imports (`import databasefake` → `db = databasefake.Database()`). All user/dialog state is lost on process restart — this is intentional for the Pi deployment ("fake database changes to be run in raspberry pi" per commit history).
- **`bot/database.py`** — the original MongoDB-backed `Database` class (pymongo). It is not imported anywhere; `config.mongodb_uri` is commented out in `config.py`, and `docker-compose.yml` has no Mongo service. Treat this file as dead/reference code unless a task specifically asks to restore real persistence.

Both classes expose the same interface (`add_new_user`, `get_user_attribute`/`set_user_attribute`, `start_new_dialog`, `get_dialog_messages`/`set_dialog_messages`, `update_n_used_tokens`), so if you change one method's contract, check whether the other implementation needs the same change to stay swappable. Note `databasefake.py` currently has a duplicate `set_dialog_messages` definition (an incomplete stub immediately followed by the real one) — the second definition wins in Python, but be aware when editing that method.

## Transcription pipeline (the main feature)

Entry point: `voice_message_handle` → `secretary_voice_message_handle` in `bot/bot.py`.

1. On first use, the user is prompted to pick a transcription language via inline keyboard (`show_language_selection`), stored as `secretary_language` on the user record.
2. Voice files are downloaded **to memory** (`BytesIO`), never to disk, except temporarily when splitting long audio.
3. If the voice message duration exceeds the configured chunk duration, `handle_long_voice_message` uses `pydub` (requires `ffmpeg`, installed in the Dockerfile) to split it into chunks, transcribes each chunk separately, and concatenates the results. If `pydub` isn't available, it falls back to sending the whole file in one request.
4. Actual transcription happens in `bot/openai_utils.py::transcribe_audio`, which dispatches on `config.transcription_provider`:
   - `"openai"` → `_transcribe_openai`, calls the OpenAI Whisper API (`openai.Audio.atranscribe`).
   - `"local"` → `_transcribe_local`, POSTs the audio to a self-hosted Whisper-compatible HTTP endpoint (`transcription.local.base_url` in `config.yml`), with its own file-size and timeout limits.
5. Results longer than Telegram's 4096-char limit are split across multiple messages by `send_transcription_result`.

The local Whisper engine runs in a sibling container on the same Raspberry Pi, publishing port 8081 to the host. `docker-compose.yml` runs the bot service with `network_mode: host` specifically so `transcription.local.base_url` can point at `http://localhost:8081/transcribe` instead of a LAN IP — don't reintroduce a hardcoded IP there, and don't remove `network_mode: host` without giving the bot another way to reach that port (e.g. a shared Docker network keyed on the engine's container name).

`n_transcribed_seconds` on the user record accumulates usage for the `/balance` command's cost estimate (priced via `models.yml`'s `whisper` entry).

## Bot command/handler wiring

`run_bot()` in `bot/bot.py` builds the `python-telegram-bot` `Application` and registers handlers. Notable points:
- `allowed_telegram_usernames` in `config.yml` can mix usernames (str), user IDs (positive int), and group/chat IDs (negative int) — `run_bot()` splits these into separate filters and ORs them together.
- Every handler starts by calling `register_user_if_not_exists`, which both creates the user record if missing and backfills any newly-added user attributes for existing users (the in-memory equivalent of a migration).
- `is_previous_message_not_answered_yet` + the `user_semaphores`/`user_tasks` dicts implement per-user request serialization and `/cancel` support — a user can only have one in-flight request, and cancelling it relies on `asyncio.Task.cancel()` propagating into the handler's `try/except asyncio.CancelledError`.
- Text/photo/settings/mode-switching/vision/DALL-E handlers (`message_handle`, `generate_image_handle`, `_vision_message_handle_fn`, `set_chat_mode_handle`, etc.) are inherited from the upstream project and still functional, but are effectively unreachable in the current single-mode deployment — don't assume they're dead code to delete without checking whether a task wants to re-enable multi-mode behavior.
