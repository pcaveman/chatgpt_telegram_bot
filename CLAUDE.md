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

Run the two default bots via Docker (as deployed on the Pi):
```bash
docker-compose up --build
```

**The third profile, `swiss-valet`, is deliberately NOT started by a plain `docker-compose up -d`.**
It sits behind the `swiss` compose profile because its transcription engine (`whisper-swiss-de`,
port 8085, a Swiss-German fine-tune) is not raised by default either — starting the bot alone would
just produce connection errors on every voice message. Raise both together when German/Swiss-German
practice is actually wanted:
```bash
docker-compose --profile swiss up -d swiss_valet_telegram_bot_pi
cd ~/Documents/projects/DockerRuns/whisper-swiss-de && WHISPER_DEVICE=cpu docker-compose up -d
```
Its `restart:` is `"no"` for the same reason — do not flip it back to `always`.

`rebuild_run.sh <service-name>` rebuilds and restarts a single docker-compose service
(`chatgpt_telegram_bot1`, `secretary_telegram_bot_pi`, or `swiss_valet_telegram_bot_pi`) without
touching the other containers. **Rebuild — don't just restart — after editing a `config/config*.yml`:**
those files are copied into the image, not mounted, so a running container keeps serving the old
values (this bit once: the secretary bot kept `timeout_seconds: 120` for a day after the yaml said
`900`).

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

## Local chat provider — general mode only

Mirrors `transcription.provider` (below): `chat.provider` in `config.yml` is `openai` (default) or `local`. When `local`, `bot/config.py` overrides `config.models["available_text_models"]` to just the configured model and synthesizes a zero-cost `models["info"]` entry for it if `models.yml` wasn't hand-edited to include it — so it becomes the *only* selectable model in `/settings`, not an addition to the GPT list.

**Two local backends**, chosen by `chat.local.backend` (or the `LOCAL_CHAT_BACKEND` env var, plus `LOCAL_CHAT_MODEL` for the model — handy when flipping a container without editing yaml):

| `backend` | talks to | helper | example |
|---|---|---|---|
| `ollama` (default) | Ollama's **native** `/api/chat` | `_ollama_chat` / `_ollama_chat_stream` | `gemma4:latest` on `http://localhost:11434` |
| `openai` | any **OpenAI-compatible** `/chat/completions` | `_local_openai_chat` / `_local_openai_chat_stream` | `qwen4` on llama.cpp, `http://localhost:11435/v1` |

Both reuse the same `_generate_prompt_messages` prompt construction. Token counts come from Ollama's `prompt_eval_count`/`eval_count` or the OpenAI `usage` object (harmless: pricing is $0). The OpenAI-specific "drop oldest dialog message and retry on token-limit" loop doesn't apply to local calls — out of scope, not implemented.

**Vision (photos) — `config.vision_model`.** `bot.py` used to hard-code `gpt-4-vision-preview` in both the photo router and `_vision_message_handle_fn`, so any photo in local mode died with `Unknown model: gpt-4-vision-preview`. It now resolves the model through `config.vision_model`:

- `provider: openai` → `gpt-4-vision-preview` (unchanged behaviour).
- `provider: local` + `backend: openai` → the local model itself (`qwen4`); llama.cpp does vision when the server was raised with the projector, i.e. `qwen.sh up vision`. `config.local_vision_supported` is True in this case.
- `provider: local` + `backend: ollama` → unsupported; `local_vision_supported` is False and the bot tells the user to switch the backend instead of crashing.

The image itself goes through `_vision_prompt_messages_openai`, because the original `_generate_prompt_messages(image_buffer=...)` emits the legacy `{"type": "image", "image": <base64>}` part from the 2023 vision preview, while llama.cpp (and every current OpenAI-compatible server) expects `{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}`.

**Route photos by attachment, not by model name.** `message_handle` calls `wants_vision_route(update, current_model)`: an actual `update.message.photo` always wins, while `current_model == config.vision_model` only decides when `chat.provider` is `openai`. In local mode the single local model *is* the vision model, so the old model-name test was true for every update — text and voice messages were pushed into `_vision_message_handle_fn` and died on `update.message.effective_attachment[-1]` with `TypeError: getattr(): attribute name must be string` (a voice message's `effective_attachment` is a `Voice`, not a list). That code also now indexes defensively. Keep this predicate in that one function — it is the only thing standing between "a photo" and "everything" in local mode.

`error_handle` returns early when `update` (or its `effective_chat`) is `None`, which happens for failures outside any update (e.g. `telegram.error.NetworkError: Bad Gateway` during `getUpdates`); previously the handler crashed while reporting, so every such error produced a second traceback instead of one.

### Transcription

`transcription.provider: local` posts the whole audio buffer to `transcription.local.base_url` — on this box that is the **local Whisper engine on port 8081** (`whisper.sh cpu` / `whisper.sh gpu`), not OpenAI. Two things matter for it:

- `timeout_seconds` must cover a slow engine: the CPU engine (faster-whisper large-v3, int8) runs ≈0.4× realtime, so a 5-minute voice note needs ≈2 minutes. Configs use 900.
- `language` (empty = auto) is forwarded as an optional form field, as is the per-user language the secretary bots select in their UI. Whisper decides the language once from the first ~30 s and then *translates* into whatever it guessed — that is how Italian speech used to come back as Spanish; passing the language removes the guessing. The ROCm image ignores the field, the CPU engine honours it (`whisper.sh transcribe FILE --lang it`).

The `openai` backend exists so the bot can talk to the **llama.cpp qwen4 server** (`:11435`, `qwen.sh up`) — Ollama's own qwen4 runs at ~14.6 tok/s, llama.cpp at ~43. Notes:

- `chat.local.api_key` is sent as a Bearer header but llama.cpp ignores the value (`"none"` is fine).
- `chat.local.options` is merged verbatim into the request body — used to pass
  `chat_template_kwargs: {enable_thinking: false}` so a Qwen3-style model answers instead of printing a reasoning trace.
- The server must be running; the bot has no fallback. Raising it while the GPU is busy with Whisper will fail (`qwen.sh up` needs ~15.7 GiB).
- `qwen4` also keeps its thinking in `reasoning_content`; the helper only falls back to that field when `content` comes back empty.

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
