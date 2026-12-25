"""Клиент Qwen. Из потока собираем только текст, вызовы и расход токенов."""
import json
import os
import time
import threading
from urllib.error import HTTPError
from pathlib import Path
from urllib.request import Request, urlopen

URL = "http://77.50.203.6/v1/chat/completions"
MODEL = "qwen3.6-27b"


def api_key():
    if os.getenv("QWEN_TOKEN"):
        return os.environ["QWEN_TOKEN"]
    path = Path(__file__).with_name(".env")
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("QWEN_TOKEN="):
                return line.split("=", 1)[1].strip()
    return ""


def read_stream(lines, on_text=None):
    calls, text, usage = {}, "", None
    finished = False
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        event = json.loads(data)
        if event.get("usage"):
            usage = {k: event["usage"][k] for k in
                     ("prompt_tokens", "completion_tokens", "total_tokens")}
        for choice in event.get("choices", []):
            delta = choice.get("delta", {})
            fragment = delta.get("content") or ""
            # Если модель переключилась на инструмент, сбрасываем черновик ответа.
            if on_text and delta.get("tool_calls") and not calls and text:
                on_text(None)
            if on_text and fragment and not calls and not delta.get("tool_calls"):
                on_text(fragment)
            text += fragment
            for part in delta.get("tool_calls", []):
                call = calls.setdefault(part["index"], {
                    "type": "function", "id": "", "function": {"name": "", "arguments": ""}
                })
                call["id"] += part.get("id") or ""
                for key in ("name", "arguments"):
                    call["function"][key] += part.get("function", {}).get(key) or ""
            if choice.get("finish_reason") in ("stop", "tool_calls"):
                finished = True
    else:
        raise ValueError("Обрыв SSE")
    if not finished or not usage or not (calls or text.strip()):
        raise ValueError("Неполный ответ")
    return {"role": "assistant", "content": text.strip(), "tool_calls": list(calls.values())}, usage


gate = threading.Lock()
next_request = 0.0


def pace():
    global next_request
    with gate:
        time.sleep(max(0, next_request - time.monotonic()))
        next_request = time.monotonic() + 2.1


def chat(messages, tools, on_text=None):
    token = api_key()
    if not token:
        raise ValueError("Нет QWEN_TOKEN")
    body = dict(model=MODEL, messages=messages, tools=tools, stream=True,
                stream_options={"include_usage": True}, temperature=0.25, max_tokens=500,
                chat_template_kwargs={"enable_thinking": False})
    request = Request(URL, json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": "Bearer " + token
    })
    for attempt in range(4):
        pace()
        try:
            with urlopen(request, timeout=50) as response:
                return read_stream(response, on_text)
        except HTTPError as error:
            if error.code not in (429, 502, 503, 504) or attempt == 3:
                raise
            delay = int(error.headers.get("Retry-After") or 10 * (attempt+1))
            print(f"HTTP {error.code}, пауза {delay} с", flush=True)
            time.sleep(delay)
