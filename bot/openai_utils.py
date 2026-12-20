import base64
import json
from io import BytesIO
import config
import logging

import aiohttp
import tiktoken
import openai


# setup openai
openai.api_key = config.openai_api_key
if config.openai_api_base is not None:
    openai.api_base = config.openai_api_base
logger = logging.getLogger(__name__)


OPENAI_COMPLETION_OPTIONS = {
    "temperature": 0.7,
    "max_tokens": 1000,
    "top_p": 1,
    "frequency_penalty": 0,
    "presence_penalty": 0,
    "request_timeout": 60.0,
}


class ChatGPT:
    def __init__(self, model="gpt-3.5-turbo"):
        allowed_models = {"text-davinci-003", "gpt-3.5-turbo-16k", "gpt-3.5-turbo", "gpt-4", "gpt-4-1106-preview", "gpt-4-vision-preview"}
        if config.chat_provider == "local":
            allowed_models = set(config.models["available_text_models"])
        assert model in allowed_models, f"Unknown model: {model}"
        self.model = model

    async def send_message(self, message, dialog_messages=[], chat_mode="assistant"):
        if chat_mode not in config.chat_modes.keys():
            raise ValueError(f"Chat mode {chat_mode} is not supported")

        n_dialog_messages_before = len(dialog_messages)
        answer = None
        while answer is None:
            try:
                if config.chat_provider == "local":
                    messages = self._generate_prompt_messages(message, dialog_messages, chat_mode)
                    if config.chat_local_backend == "openai":
                        answer, n_input_tokens, n_output_tokens = await _local_openai_chat(self.model, messages)
                    else:
                        answer, n_input_tokens, n_output_tokens = await _ollama_chat(self.model, messages)
                elif self.model in {"gpt-3.5-turbo-16k", "gpt-3.5-turbo", "gpt-4", "gpt-4-1106-preview", "gpt-4-vision-preview"}:
                    messages = self._generate_prompt_messages(message, dialog_messages, chat_mode)

                    r = await openai.ChatCompletion.acreate(
                        model=self.model,
                        messages=messages,
                        **OPENAI_COMPLETION_OPTIONS
                    )
                    answer = r.choices[0].message["content"]
                    n_input_tokens, n_output_tokens = r.usage.prompt_tokens, r.usage.completion_tokens
                elif self.model == "text-davinci-003":
                    prompt = self._generate_prompt(message, dialog_messages, chat_mode)
                    r = await openai.Completion.acreate(
                        engine=self.model,
                        prompt=prompt,
                        **OPENAI_COMPLETION_OPTIONS
                    )
                    answer = r.choices[0].text
                    n_input_tokens, n_output_tokens = r.usage.prompt_tokens, r.usage.completion_tokens
                else:
                    raise ValueError(f"Unknown model: {self.model}")

                answer = self._postprocess_answer(answer)
            except openai.error.InvalidRequestError as e:  # too many tokens
                if len(dialog_messages) == 0:
                    raise ValueError("Dialog messages is reduced to zero, but still has too many tokens to make completion") from e

                # forget first message in dialog_messages
                dialog_messages = dialog_messages[1:]

        n_first_dialog_messages_removed = n_dialog_messages_before - len(dialog_messages)

        return answer, (n_input_tokens, n_output_tokens), n_first_dialog_messages_removed

    async def send_message_stream(self, message, dialog_messages=[], chat_mode="assistant"):
        if chat_mode not in config.chat_modes.keys():
            raise ValueError(f"Chat mode {chat_mode} is not supported")

        n_dialog_messages_before = len(dialog_messages)
        answer = None
        while answer is None:
            try:
                if config.chat_provider == "local":
                    messages = self._generate_prompt_messages(message, dialog_messages, chat_mode)

                    answer = ""
                    n_input_tokens, n_output_tokens = 0, 0
                    if config.chat_local_backend == "openai":
                        _stream = _local_openai_chat_stream(self.model, messages)
                    else:
                        _stream = _ollama_chat_stream(self.model, messages)
                    async for partial_answer, n_input_tokens, n_output_tokens in _stream:
                        answer = partial_answer
                        n_first_dialog_messages_removed = 0
                        yield "not_finished", answer, (n_input_tokens, n_output_tokens), n_first_dialog_messages_removed

                elif self.model in {"gpt-3.5-turbo-16k", "gpt-3.5-turbo", "gpt-4", "gpt-4-1106-preview"}:
                    messages = self._generate_prompt_messages(message, dialog_messages, chat_mode)

                    r_gen = await openai.ChatCompletion.acreate(
                        model=self.model,
                        messages=messages,
                        stream=True,
                        **OPENAI_COMPLETION_OPTIONS
                    )

                    answer = ""
                    async for r_item in r_gen:
                        delta = r_item.choices[0].delta

                        if "content" in delta:
                            answer += delta.content
                            n_input_tokens, n_output_tokens = self._count_tokens_from_messages(messages, answer, model=self.model)
                            n_first_dialog_messages_removed = 0

                            yield "not_finished", answer, (n_input_tokens, n_output_tokens), n_first_dialog_messages_removed
                            

                elif self.model == "text-davinci-003":
                    prompt = self._generate_prompt(message, dialog_messages, chat_mode)
                    r_gen = await openai.Completion.acreate(
                        engine=self.model,
                        prompt=prompt,
                        stream=True,
                        **OPENAI_COMPLETION_OPTIONS
                    )

                    answer = ""
                    async for r_item in r_gen:
                        answer += r_item.choices[0].text
                        n_input_tokens, n_output_tokens = self._count_tokens_from_prompt(prompt, answer, model=self.model)
                        n_first_dialog_messages_removed = n_dialog_messages_before - len(dialog_messages)
                        yield "not_finished", answer, (n_input_tokens, n_output_tokens), n_first_dialog_messages_removed

                answer = self._postprocess_answer(answer)

            except openai.error.InvalidRequestError as e:  # too many tokens
                if len(dialog_messages) == 0:
                    raise e

                # forget first message in dialog_messages
                dialog_messages = dialog_messages[1:]

        yield "finished", answer, (n_input_tokens, n_output_tokens), n_first_dialog_messages_removed  # sending final answer

    async def send_vision_message(
        self,
        message,
        dialog_messages=[],
        chat_mode="assistant",
        image_buffer: BytesIO = None,
    ):
        n_dialog_messages_before = len(dialog_messages)
        answer = None
        while answer is None:
            try:
                if config.chat_provider == "local":
                    # Local vision: qwen4 on llama.cpp (server must be up in vision mode,
                    # i.e. qwen.sh up vision, which loads the --mmproj projector).
                    messages = self._vision_prompt_messages_openai(
                        message, dialog_messages, chat_mode, image_buffer
                    )
                    answer, n_input_tokens, n_output_tokens = await _local_openai_chat(self.model, messages)
                elif self.model == "gpt-4-vision-preview":
                    messages = self._generate_prompt_messages(
                        message, dialog_messages, chat_mode, image_buffer
                    )
                    r = await openai.ChatCompletion.acreate(
                        model=self.model,
                        messages=messages,
                        **OPENAI_COMPLETION_OPTIONS
                    )
                    answer = r.choices[0].message.content
                    n_input_tokens, n_output_tokens = (
                        r.usage.prompt_tokens,
                        r.usage.completion_tokens,
                    )
                else:
                    raise ValueError(f"Unsupported model: {self.model}")

                answer = self._postprocess_answer(answer)
            except openai.error.InvalidRequestError as e:  # too many tokens
                if len(dialog_messages) == 0:
                    raise ValueError(
                        "Dialog messages is reduced to zero, but still has too many tokens to make completion"
                    ) from e

                # forget first message in dialog_messages
                dialog_messages = dialog_messages[1:]

        n_first_dialog_messages_removed = n_dialog_messages_before - len(
            dialog_messages
        )

        return (
            answer,
            (n_input_tokens, n_output_tokens),
            n_first_dialog_messages_removed,
        )

    async def send_vision_message_stream(
        self,
        message,
        dialog_messages=[],
        chat_mode="assistant",
        image_buffer: BytesIO = None,
    ):
        n_dialog_messages_before = len(dialog_messages)
        answer = None
        while answer is None:
            try:
                if config.chat_provider == "local":
                    messages = self._vision_prompt_messages_openai(
                        message, dialog_messages, chat_mode, image_buffer
                    )

                    answer = ""
                    n_input_tokens, n_output_tokens = 0, 0
                    async for partial_answer, n_input_tokens, n_output_tokens in _local_openai_chat_stream(self.model, messages):
                        answer = partial_answer
                        n_first_dialog_messages_removed = (
                            n_dialog_messages_before - len(dialog_messages)
                        )
                        yield "not_finished", answer, (
                            n_input_tokens,
                            n_output_tokens,
                        ), n_first_dialog_messages_removed

                elif self.model == "gpt-4-vision-preview":
                    messages = self._generate_prompt_messages(
                        message, dialog_messages, chat_mode, image_buffer
                    )
                    
                    r_gen = await openai.ChatCompletion.acreate(
                        model=self.model,
                        messages=messages,
                        stream=True,
                        **OPENAI_COMPLETION_OPTIONS,
                    )

                    answer = ""
                    async for r_item in r_gen:
                        delta = r_item.choices[0].delta
                        if "content" in delta:
                            answer += delta.content
                            (
                                n_input_tokens,
                                n_output_tokens,
                            ) = self._count_tokens_from_messages(
                                messages, answer, model=self.model
                            )
                            n_first_dialog_messages_removed = (
                                n_dialog_messages_before - len(dialog_messages)
                            )
                            yield "not_finished", answer, (
                                n_input_tokens,
                                n_output_tokens,
                            ), n_first_dialog_messages_removed

                answer = self._postprocess_answer(answer)

            except openai.error.InvalidRequestError as e:  # too many tokens
                if len(dialog_messages) == 0:
                    raise e
                # forget first message in dialog_messages
                dialog_messages = dialog_messages[1:]

        yield "finished", answer, (
            n_input_tokens,
            n_output_tokens,
        ), n_first_dialog_messages_removed

    def _generate_prompt(self, message, dialog_messages, chat_mode):
        prompt = config.chat_modes[chat_mode]["prompt_start"]
        prompt += "\n\n"

        # add chat context
        if len(dialog_messages) > 0:
            prompt += "Chat:\n"
            for dialog_message in dialog_messages:
                prompt += f"User: {dialog_message['user']}\n"
                prompt += f"Assistant: {dialog_message['bot']}\n"

        # current message
        prompt += f"User: {message}\n"
        prompt += "Assistant: "

        return prompt

    def _encode_image(self, image_buffer: BytesIO) -> bytes:
        return base64.b64encode(image_buffer.read()).decode("utf-8")

    def _generate_prompt_messages(self, message, dialog_messages, chat_mode, image_buffer: BytesIO = None):
        prompt = config.chat_modes[chat_mode]["prompt_start"]

        messages = [{"role": "system", "content": prompt}]
        
        for dialog_message in dialog_messages:
            messages.append({"role": "user", "content": dialog_message["user"]})
            messages.append({"role": "assistant", "content": dialog_message["bot"]})
                    
        if image_buffer is not None:
            messages.append(
                {
                    "role": "user", 
                    "content": [
                        {
                            "type": "text",
                            "text": message,
                        },
                        {
                            "type": "image",
                            "image": self._encode_image(image_buffer),
                        }
                    ]
                }
                
            )
        else:
            messages.append({"role": "user", "content": message})

        return messages

    def _vision_prompt_messages_openai(self, message, dialog_messages, chat_mode, image_buffer: BytesIO = None):
        """Messages with an image for an OpenAI-compatible server (llama.cpp / qwen4).

        Differs from _generate_prompt_messages in the image part: the original code emits the
        legacy `{"type": "image", "image": <base64>}` shape that the 2023 gpt-4-vision-preview
        preview accepted, while llama.cpp (like any current OpenAI-compatible server) expects
        `{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}`.
        """
        messages = self._generate_prompt_messages(message, dialog_messages, chat_mode)
        if image_buffer is None:
            return messages

        b64 = self._encode_image(image_buffer)
        # replace the plain-text user message with the multimodal one
        messages[-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": message},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }
        return messages

    def _postprocess_answer(self, answer):
        answer = answer.strip()
        return answer

    def _count_tokens_from_messages(self, messages, answer, model="gpt-3.5-turbo"):
        encoding = tiktoken.encoding_for_model(model)

        if model == "gpt-3.5-turbo-16k":
            tokens_per_message = 4  # every message follows <im_start>{role/name}\n{content}<im_end>\n
            tokens_per_name = -1  # if there's a name, the role is omitted
        elif model == "gpt-3.5-turbo":
            tokens_per_message = 4
            tokens_per_name = -1
        elif model == "gpt-4":
            tokens_per_message = 3
            tokens_per_name = 1
        elif model == "gpt-4-1106-preview":
            tokens_per_message = 3
            tokens_per_name = 1
        elif model == "gpt-4-vision-preview":
            tokens_per_message = 3
            tokens_per_name = 1
        else:
            raise ValueError(f"Unknown model: {model}")

        # input
        n_input_tokens = 0
        for message in messages:
            n_input_tokens += tokens_per_message
            if isinstance(message["content"], list):
                for sub_message in message["content"]:
                    if "type" in sub_message:
                        if sub_message["type"] == "text":
                            n_input_tokens += len(encoding.encode(sub_message["text"]))
                        elif sub_message["type"] == "image_url":
                            pass
            else:
                if "type" in message:
                    if message["type"] == "text":
                        n_input_tokens += len(encoding.encode(message["text"]))
                    elif message["type"] == "image_url":
                        pass


        n_input_tokens += 2

        # output
        n_output_tokens = 1 + len(encoding.encode(answer))

        return n_input_tokens, n_output_tokens

    def _count_tokens_from_prompt(self, prompt, answer, model="text-davinci-003"):
        encoding = tiktoken.encoding_for_model(model)

        n_input_tokens = len(encoding.encode(prompt)) + 1
        n_output_tokens = len(encoding.encode(answer))

        return n_input_tokens, n_output_tokens


async def _ollama_chat(model, messages):
    """Non-streaming call to a local Ollama server's native chat API."""
    base_url = config.chat_local.get("base_url", "http://localhost:11434").rstrip("/")
    timeout_seconds = config.chat_local.get("timeout_seconds", 120)
    payload = {"model": model, "messages": messages, "stream": False}

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{base_url}/api/chat", json=payload) as response:
            body = await response.text()
            if response.status >= 400:
                raise RuntimeError(f"Local chat request failed ({response.status}): {body[:200]}")

    data = json.loads(body)
    answer = data["message"]["content"]
    n_input_tokens = data.get("prompt_eval_count", 0)
    n_output_tokens = data.get("eval_count", 0)
    return answer, n_input_tokens, n_output_tokens


async def _ollama_chat_stream(model, messages):
    """Streaming call to a local Ollama server's native chat API. Yields (answer_so_far, n_input_tokens, n_output_tokens)."""
    base_url = config.chat_local.get("base_url", "http://localhost:11434").rstrip("/")
    timeout_seconds = config.chat_local.get("timeout_seconds", 120)
    payload = {"model": model, "messages": messages, "stream": True}

    answer = ""
    n_input_tokens, n_output_tokens = 0, 0
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(f"{base_url}/api/chat", json=payload) as response:
            if response.status >= 400:
                body = await response.text()
                raise RuntimeError(f"Local chat request failed ({response.status}): {body[:200]}")

            async for line in response.content:
                line = line.strip()
                if not line:
                    continue
                chunk = json.loads(line)
                delta = chunk.get("message", {}).get("content", "")
                if delta:
                    answer += delta
                if chunk.get("done"):
                    n_input_tokens = chunk.get("prompt_eval_count", 0)
                    n_output_tokens = chunk.get("eval_count", 0)
                yield answer, n_input_tokens, n_output_tokens


def _local_openai_url():
    """Base URL of the OpenAI-compatible local server (llama.cpp: http://localhost:11435/v1)."""
    return config.chat_local.get("base_url", "http://localhost:11435/v1").rstrip("/")


def _local_openai_headers():
    # llama.cpp ignores the key entirely, but the header keeps this interchangeable with vLLM,
    # LM Studio, Ollama's /v1 endpoint, etc., which do want one.
    api_key = config.chat_local.get("api_key", "none")
    return {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}


def _local_openai_payload(model, messages, stream):
    payload = {"model": model, "messages": messages, "stream": stream}
    if stream:
        # ask for token counts in the final chunk (llama.cpp honours it; others ignore it)
        payload["stream_options"] = {"include_usage": True}
    # Pass-through for server-specific extras, e.g. disabling Qwen's thinking phase:
    #   chat.local.options: { chat_template_kwargs: { enable_thinking: false } }
    options = config.chat_local.get("options")
    if isinstance(options, dict):
        payload.update(options)
    return payload


async def _local_openai_chat(model, messages):
    """Non-streaming call to a local OpenAI-compatible server (llama.cpp serving qwen4)."""
    url = f"{_local_openai_url()}/chat/completions"
    timeout_seconds = config.chat_local.get("timeout_seconds", 120)

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=_local_openai_payload(model, messages, False),
                                headers=_local_openai_headers()) as response:
            body = await response.text()
            if response.status >= 400:
                raise RuntimeError(f"Local chat request failed ({response.status}): {body[:200]}")

    data = json.loads(body)
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    # qwen4 keeps its thinking in reasoning_content; only fall back to it if content came back empty
    answer = message.get("content") or message.get("reasoning_content") or ""
    usage = data.get("usage") or {}
    return answer, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


async def _local_openai_chat_stream(model, messages):
    """Streaming call to a local OpenAI-compatible server. Yields (answer_so_far, n_input, n_output)."""
    url = f"{_local_openai_url()}/chat/completions"
    timeout_seconds = config.chat_local.get("timeout_seconds", 120)

    answer = ""
    n_input_tokens, n_output_tokens = 0, 0
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=_local_openai_payload(model, messages, True),
                                headers=_local_openai_headers()) as response:
            if response.status >= 400:
                body = await response.text()
                raise RuntimeError(f"Local chat request failed ({response.status}): {body[:200]}")

            async for raw_line in response.content:
                line = raw_line.decode("utf-8", "ignore").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[len("data:"):].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                for choice in chunk.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if delta:
                        answer += delta
                usage = chunk.get("usage") or {}
                if usage:
                    n_input_tokens = usage.get("prompt_tokens", n_input_tokens)
                    n_output_tokens = usage.get("completion_tokens", n_output_tokens)
                yield answer, n_input_tokens, n_output_tokens


async def transcribe_audio(audio_file, language=None) -> str:
    if config.transcription_provider == "local":
        return await _transcribe_local(audio_file, language=language)
    return await _transcribe_openai(audio_file, language=language)


async def _transcribe_openai(audio_file, language=None) -> str:
    model = config.transcription_openai.get("model", "whisper-1")
    if language:
        r = await openai.Audio.atranscribe(model=model, file=audio_file, language=language)
    else:
        r = await openai.Audio.atranscribe(model=model, file=audio_file)
    return r["text"] or ""


async def _transcribe_local(audio_file, language=None) -> str:
    local_config = config.transcription_local
    base_url = local_config.get("base_url")
    if not base_url:
        raise ValueError("transcription.local.base_url is not configured")

    model = local_config.get("model", "base")
    max_file_size_mb = local_config.get("max_file_size_mb", 25)
    timeout_seconds = local_config.get("timeout_seconds", 120)
    # The engine picks the language itself once, from the first ~30 s, and then translates into
    # whatever it guessed (Italian speech coming back as Spanish). An explicit language removes the
    # guesswork; our engine accepts it as an optional form field, the OpenAI-shaped one ignores it.
    language = language or local_config.get("language") or ""

    audio_file.seek(0)
    audio_bytes = audio_file.read()
    file_size_mb = len(audio_bytes) / (1024 * 1024)
    if file_size_mb > max_file_size_mb:
        raise ValueError(
            f"Audio file size ({file_size_mb:.1f} MB) exceeds local limit ({max_file_size_mb} MB)"
        )

    filename = getattr(audio_file, "name", "audio.oga")
    form = aiohttp.FormData()
    form.add_field("file", audio_bytes, filename=filename, content_type="application/octet-stream")
    form.add_field("model", model)
    if language:
        form.add_field("language", language)

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(base_url, data=form) as response:
            body = await response.text()
            if response.status >= 400:
                snippet = body[:200] if body else response.reason
                raise RuntimeError(f"Local transcription failed ({response.status}): {snippet}")

    try:
        result = json.loads(body)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Local transcription returned invalid JSON: {body[:200]}") from e

    return result.get("text") or ""


async def generate_images(prompt, n_images=4, size="512x512"):
    r = await openai.Image.acreate(prompt=prompt, n=n_images, size=size)
    image_urls = [item.url for item in r.data]
    return image_urls


async def is_content_acceptable(prompt):
    r = await openai.Moderation.acreate(input=prompt)
    return not all(r.results[0].categories.values())