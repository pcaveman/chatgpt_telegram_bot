# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This is a fork of the [karfly/chatgpt_telegram_bot](https://github.com/karfly/chatgpt_telegram_bot) project. One codebase now runs as **two separate Telegram bots / Docker containers**, selected by config profile at startup:

- **General** (`chatgpt_telegram_bot1` service) — the original multi-mode ChatGPT bot: 16 chat-mode personas (Assistant, Code Assistant, Artist/DALL-E, Psychologist, Elon Musk, ...) switchable via `/mode`, plus `/retry`, `/settings`, Vision, and voice-message-as-chat-input.
- **Secretary** (`secretary_telegram_bot_pi` service) — a single-purpose voice-transcription bot. No `/mode`, no `/retry` — every user is locked into transcription-only behavior.

Both flavors share `bot/bot.py`/`config.py`/`openai_utils.py` and are just two different config profiles of the same code (see "Config profiles" below). Don't reintroduce hard-coded "always secretary" logic — profile-conditional branches all key off `config.bot_mode`.

## Running the bot

There is no test suite, linter config, or package build step in this repo — the only "commands" are running/deploying the bot itself.

Local setup (first time), general profile:
```bash
cp config/config.example.yml config/config.yml       # then fill in secrets in config.env below
cp config/config.example.env config/config.env       # TELEGRAM_TOKEN / OPENAI_API_KEY
python3 bot/bot.py
```

Secretary profile (separate Telegram bot token):
```bash
cp config/config.example.secretary.yml config/config.secretary.yml
cp config/config.example.secretary.env config/config.secretary.env
CONFIG_PROFILE=secretary python3 bot/bot.py
```

Run both via Docker (as deployed on the Pi):
```bash
docker-compose up --build
```

`rebuild_run.sh <service-name>` rebuilds and restarts a single docker-compose service (`chatgpt_telegram_bot1` or `secretary_telegram_bot_pi`) without touching the other container.

## Config profiles (`bot/config.py`)

`CONFIG_PROFILE` (an env var, set per docker-compose service) selects which `config.yml`/`config.env` pair loads:
- unset/empty → `config.yml` / `config.env` (general profile)
- `secretary` → `config.secretary.yml` / `config.secretary.env`
- `swiss-valet` → `config.swiss-valet.yml` / `config.swiss-valet.env` (a second transcription-only bot, own Telegram token, own local Whisper engine on port 8085 — see below)

`config.bot_mode` defaults to the `CONFIG_PROFILE` value (`"secretary"` or `"general"`) but can be overridden per profile via a `bot_mode:` key in that profile's own `config*.yml` — this is how `swiss-valet` gets secretary-style (transcription-only) behavior despite not being named `"secretary"`. Only the profile's own yaml can set its own `bot_mode`, so file selection and behavior still can't drift *within* a profile; just don't add a `bot_mode:` override casually — every behavior branch in `bot/bot.py` keys off the literal string `"secretary"` vs anything else, so an override is only meaningful when it's exactly `secretary`. `chat_modes.yml` and `models.yml` are **shared, unsuffixed** across all profiles — every bot sees the same 16+1 chat modes and the same model/pricing table; only the token, chosen provider, and default chat mode differ per profile.

All runtime config assembled at import time from `config/`:
- `config{.profile}.yml` — non-secret feature toggles, `transcription:` block, `chat:` block (see below), `allowed_telegram_usernames`, etc.
- `config{.profile}.env` — secrets only: `TELEGRAM_TOKEN`, `OPENAI_API_KEY`, plus the (effectively dead) Mongo-related vars — see Database section.
- `chat_modes.yml` — all 16 original personas + `secretary`, shared across profiles.
- `models.yml` — model metadata/pricing used for `/balance` and `/settings`, shared across profiles.

`config.example*.yml` / `config.example*.env` are the templates; the real per-profile files are gitignored.

**Secrets live only in `config/config*.env`, never in the `.yml` files.** `.claude/settings.json` denies Claude Code `Read`/`Grep`/`Glob` on `config/config.env`, `config/config.secretary.env`, and `config/config.swiss-valet.env` — don't try to work around that to "check" the tokens; treat those files as write-only from this assistant's perspective. If a task needs a value from one, ask the user to confirm it out of band instead. Add the same three deny rules for any future profile's `.env` file.

## Local chat provider (Ollama) — general mode only

Mirrors `transcription.provider` (below): `chat.provider` in `config.yml` is `openai` (default) or `local`. When `local`, `bot/config.py` overrides `config.models["available_text_models"]` to just the configured model (default `gemma4:latest`) and synthesizes a zero-cost `models["info"]` entry for it if `models.yml` wasn't hand-edited to include it — so it becomes the *only* selectable model in `/settings`, not an addition to the GPT list. `bot/openai_utils.py::ChatGPT` routes to a sibling Ollama server's native `/api/chat` endpoint (`chat.local.base_url`, default `http://localhost:11434`) via `_ollama_chat`/`_ollama_chat_stream` instead of the OpenAI API, reusing the same `_generate_prompt_messages` prompt construction. Ollama's `prompt_eval_count`/`eval_count` stand in for input/output token counts in `/balance` bookkeeping (harmless since pricing is $0). The OpenAI-specific "drop oldest dialog message and retry on token-limit error" loop doesn't apply to local calls — out of scope, not implemented. Vision is simply unreachable in local-chat mode since `gpt-4-vision-preview` isn't in `available_text_models` when `chat.provider == "local"`.

## Database: two implementations, only one is live

- **`bot/databasefake.py`** — in-memory, list-based `Database` class. This is what `bot/bot.py` actually imports (`import databasefake` → `db = databasefake.Database()`). All user/dialog state is lost on process restart — intentional for the Pi deployment ("fake database changes to be run in raspberry pi" per commit history).
- **`bot/database.py`** — the original MongoDB-backed `Database` class (pymongo). It is not imported anywhere; `config.mongodb_uri` is commented out in `config.py`, and `docker-compose.yml` has no Mongo service. Treat this file as dead/reference code unless a task specifically asks to restore real persistence.

Both classes expose the same interface (`add_new_user`, `get_user_attribute`/`set_user_attribute`, `start_new_dialog`, `get_dialog_messages`/`set_dialog_messages`, `update_n_used_tokens`), so if you change one method's contract, check whether the other implementation needs the same change to stay swappable. `add_new_user` sets a new user's default `current_chat_mode` based on `config.bot_mode` (`"secretary"` for the secretary profile, `"assistant"` otherwise) — keep both files in sync on this. Note `databasefake.py` currently has a duplicate `set_dialog_messages` definition (an incomplete stub immediately followed by the real one) — the second definition wins in Python, but be aware when editing that method.

## Transcription pipeline

Entry point: `voice_message_handle` in `bot/bot.py` checks the user's **`current_chat_mode`** (not the container profile) — if it's `"secretary"`, it delegates to `secretary_voice_message_handle`; otherwise it falls back to the original General-mode behavior (plain transcription, then the transcript is fed into `message_handle` as chat input). This means a General-bot user who `/mode`s into Secretary correctly gets the full dedicated pipeline instead of the transcript being fed into a chat completion — keep this keyed on chat mode, not on `config.bot_mode`, if you touch it.

`secretary_voice_message_handle` flow:
1. On first use, the user is prompted to pick a transcription language via inline keyboard (`show_language_selection`), stored as `secretary_language` on the user record.
2. Voice files are downloaded **to memory** (`BytesIO`), never to disk, except temporarily when splitting long audio.
3. If the voice message duration exceeds the configured chunk duration, `handle_long_voice_message` uses `pydub` (requires `ffmpeg`, installed in the Dockerfile) to split it into chunks, transcribes each chunk separately, and concatenates the results. If `pydub` isn't available, it falls back to sending the whole file in one request.
4. Actual transcription happens in `bot/openai_utils.py::transcribe_audio`, which dispatches on `config.transcription_provider`:
   - `"openai"` → `_transcribe_openai`, calls the OpenAI Whisper API (`openai.Audio.atranscribe`).
   - `"local"` → `_transcribe_local`, POSTs the audio to a self-hosted Whisper-compatible HTTP endpoint (`transcription.local.base_url`), with its own file-size and timeout limits.
5. Results longer than Telegram's 4096-char limit are split across multiple messages by `send_transcription_result`.

The local Whisper engine runs in a sibling container on the same Raspberry Pi, publishing its port to the host — port 8081 for the `secretary` profile, port 8085 for `swiss-valet` (each profile's own engine instance, set via that profile's `transcription.local.base_url`). `docker-compose.yml` runs all three bot services with `network_mode: host` specifically so `transcription.local.base_url` / `chat.local.base_url` can point at `localhost` instead of a LAN IP — don't reintroduce a hardcoded IP there, and don't remove `network_mode: host` without giving the bot another way to reach those sibling containers' ports.

`n_transcribed_seconds` on the user record accumulates usage for the `/balance` command's cost estimate (priced via `models.yml`'s `whisper` entry).

## Bot command/handler wiring

`run_bot()` in `bot/bot.py` builds the `python-telegram-bot` `Application` and registers handlers. Notable points:
- `allowed_telegram_usernames` in `config.yml` can mix usernames (str), user IDs (positive int), and group/chat IDs (negative int) — `run_bot()` splits these into separate filters and ORs them together.
- Every handler starts by calling `register_user_if_not_exists`, which both creates the user record if missing and backfills any newly-added user attributes for existing users (the in-memory equivalent of a migration). A user's default `current_chat_mode`, when missing, falls back to `config.bot_mode`-aware logic (`"secretary"` vs `"assistant"`) here too, for back-compat records.
- `is_previous_message_not_answered_yet` + the `user_semaphores`/`user_tasks` dicts implement per-user request serialization and `/cancel` support — a user can only have one in-flight request, and cancelling it relies on `asyncio.Task.cancel()` propagating into the handler's `try/except asyncio.CancelledError`.
- `/mode`, `/retry` and their two callback handlers (`show_chat_modes*`, `set_chat_mode`) are only registered when `config.bot_mode != "secretary"` — that's the entire mechanism keeping the Secretary bot single-purpose. Everything else (`/language`, the secretary-language callback, `/settings`, `/balance`, `/new`, `/cancel`, `/help`, text/photo/voice handlers) is registered in both profiles; `/language` in particular must stay universal since a General-bot user who's switched into Secretary mode still needs it. `HELP_MESSAGE`, `post_init`'s bot-commands list, and `start_handle`'s welcome flow are similarly picked by `config.bot_mode`.
