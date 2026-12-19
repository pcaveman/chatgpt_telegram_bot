import os
import yaml
import dotenv
from pathlib import Path

config_dir = Path(__file__).parent.parent.resolve() / "config"

# CONFIG_PROFILE selects which config.yml/config.env pair to load (e.g. "secretary" ->
# config.secretary.yml / config.secretary.env). Empty/unset means the default "general" profile.
config_profile = os.environ.get("CONFIG_PROFILE", "").strip()
_suffix = f".{config_profile}" if config_profile else ""

# load yaml config
with open(config_dir / f"config{_suffix}.yml", 'r') as f:
    config_yaml = yaml.safe_load(f)

# load .env config
config_env = dotenv.dotenv_values(config_dir / f"config{_suffix}.env")

# bot_mode drives all secretary-vs-general behavior branches in bot.py. It defaults to the
# profile name (so the common case still can't drift from the selected files), but a profile
# can override it via `bot_mode:` in its own yaml - e.g. a differently-named profile that should
# still get secretary-only (transcription-only) behavior.
bot_mode = config_yaml.get("bot_mode", config_profile if config_profile else "general")

# config parameters
telegram_token = config_env["TELEGRAM_TOKEN"]
openai_api_key = config_env["OPENAI_API_KEY"]
openai_api_base = config_yaml.get("openai_api_base", None)
allowed_telegram_usernames = config_yaml["allowed_telegram_usernames"]
new_dialog_timeout = config_yaml["new_dialog_timeout"]
enable_message_streaming = config_yaml.get("enable_message_streaming", True)
return_n_generated_images = config_yaml.get("return_n_generated_images", 1)
image_size = config_yaml.get("image_size", "512x512")
n_chat_modes_per_page = config_yaml.get("n_chat_modes_per_page", 5)

_transcription = config_yaml.get("transcription", {})
transcription_provider = _transcription.get("provider", "openai")
transcription_openai = _transcription.get("openai", {})
transcription_local = _transcription.get("local", {})

_chat = config_yaml.get("chat", {})
chat_provider = _chat.get("provider", "openai")
chat_local = _chat.get("local", {})

# Which protocol the "local" chat provider speaks:
#   ollama       -> Ollama's native /api/chat          (gemma4:latest on :11434)
#   openai       -> any OpenAI-compatible server       (qwen4 on llama.cpp, :11435/v1)
# Overridable with the LOCAL_CHAT_BACKEND env var so a container can be flipped without editing yaml.
chat_local_backend = (os.environ.get("LOCAL_CHAT_BACKEND") or chat_local.get("backend", "ollama")).strip().lower()
chat_local_model_override = os.environ.get("LOCAL_CHAT_MODEL") or chat_local.get("model")

#mongodb_uri = f"mongodb://mongo:{config_env['MONGODB_PORT']}"

# chat_modes (shared across profiles)
with open(config_dir / "chat_modes.yml", 'r') as f:
    chat_modes = yaml.safe_load(f)

# models (shared across profiles)
with open(config_dir / "models.yml", 'r') as f:
    models = yaml.safe_load(f)

# when running against a local model, it's the *only* selectable text model -
# override the OpenAI model list instead of adding to it, and make sure its pricing/info
# entry exists even if models.yml wasn't hand-edited to include it.
if chat_provider == "local":
    _local_default = "qwen4" if chat_local_backend == "openai" else "gemma4:latest"
    _local_model_name = chat_local_model_override or _local_default
    _local_base_url = chat_local.get("base_url", "http://localhost:11434")
    _local_server = f"OpenAI-compatible server ({_local_base_url})" if chat_local_backend == "openai" \
                    else f"Ollama ({_local_base_url})"
    models["available_text_models"] = [_local_model_name]
    models["info"].setdefault(_local_model_name, {
        "type": "chat_completion",
        "name": _local_model_name,
        "description": f"Local model served via {_local_server}.",
        "price_per_1000_input_tokens": 0,
        "price_per_1000_output_tokens": 0,
        "scores": {"Smart": 3, "Fast": 3, "Cheap": 5},
    })

# Which model handles photos (bot.py used to hard-code gpt-4-vision-preview, which doesn't exist
# locally - that's what made images fail with "Unknown model: gpt-4-vision-preview"):
#   provider openai -> OpenAI's vision model
#   provider local  -> the local model itself. qwen4 does vision when the llama.cpp server was
#                      started with the projector (qwen.sh up vision); Ollama's backend can't
#                      carry an image here, so images stay unavailable with backend=ollama.
vision_model = "gpt-4-vision-preview"
local_vision_supported = False
if chat_provider == "local":
    vision_model = _local_model_name
    local_vision_supported = chat_local_backend == "openai"

# files
help_group_chat_video_path = Path(__file__).parent.parent.resolve() / "static" / "help_group_chat.mp4"
