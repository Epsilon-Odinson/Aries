"""LLM client for Aries — cloud NVIDIA or a LOCAL model (2026-12-17).

Providers (env ``ARIES_LLM_PROVIDER``, default ``nvidia``):
- ``nvidia``    NVIDIA hosted API (key from ``NVIDIA_API_KEY`` env only)
- ``ollama``    Ollama on this PC   (default http://127.0.0.1:11434/v1)
- ``lmstudio``  LM Studio on this PC (default http://127.0.0.1:1234/v1)
- ``llamacpp``  llama.cpp server    (default http://127.0.0.1:8080/v1)
- ``custom``    any OpenAI-compatible endpoint

``ARIES_LLM_BASE_URL`` / ``ARIES_LLM_MODEL`` / ``ARIES_LLM_API_KEY``
override per provider. Local providers need no key and work offline
once the model is downloaded. Keys are never logged or returned.
Settings → Engine (POST /api/llm/config) changes provider at runtime
and persists to ``engine.json`` in the Aries home (portable SSD data
folder), so the choice travels PC to PC. See PORTABLE.md.
"""

from __future__ import annotations

import base64
import json
import os

import httpx
import requests

API_BASE_URL = "https://integrate.api.nvidia.com/v1"
CHAT_MODEL = os.getenv("CHAT_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
# Reply cap: 4000 tokens, the value Hermes' Athena runs on the same
# model and free tier. The old 2048 cut long replies off mid-sentence.
# When the model still hits the cap, chat()/chat_stream() continue
# from where it stopped instead of returning a truncated reply.
MAX_TOKENS = 4000
# How many times a reply that hit the token cap is continued before
# giving up (4000 tokens x 3 calls is far more than any real reply).
MAX_CONTINUATIONS = 2
# The internal nudge that finishes a reply cut off by the token cap.
# It is only ever sent to the model, never stored as a user message.
CONTINUE_PROMPT = "Continue from exactly where you stopped. Do not repeat anything."
# Vision model is UNCONFIRMED on NVIDIA hosting as of 2026-11-18.
# Set VISION_MODEL only after verifying the model ID is live; the
# screenshot endpoint falls back honestly when it is not set.
VISION_MODEL = os.getenv("VISION_MODEL", "").strip()

DEFAULT_TIMEOUT = 60

PROVIDERS = {
    "nvidia": {"label": "NVIDIA (cloud)", "base_url": API_BASE_URL,
               "model": "nvidia/nemotron-3.5-lightning-30b-a3b", "needs_key": True},
    "ollama": {"label": "Ollama (local)", "base_url": "http://127.0.0.1:11434/v1",
               "model": "", "needs_key": False},
    "lmstudio": {"label": "LM Studio (local)", "base_url": "http://127.0.0.1:1234/v1",
                 "model": "", "needs_key": False},
    "llamacpp": {"label": "llama.cpp (local)", "base_url": "http://127.0.0.1:8080/v1",
                 "model": "", "needs_key": False},
    "custom": {"label": "Custom OpenAI-compatible", "base_url": "",
               "model": "", "needs_key": False},
}


def provider() -> str:
    name = os.getenv("ARIES_LLM_PROVIDER", "nvidia").strip().lower()
    return name if name in PROVIDERS else "nvidia"


def base_url() -> str:
    return (os.getenv("ARIES_LLM_BASE_URL", "").strip()
            or PROVIDERS[provider()]["base_url"]).rstrip("/")


def default_model() -> str:
    return (os.getenv("ARIES_LLM_MODEL", "").strip()
            or (CHAT_MODEL if provider() == "nvidia" else PROVIDERS[provider()]["model"]))


def _headers() -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if provider() == "nvidia":
        headers["Authorization"] = f"Bearer {_api_key()}"
    elif os.getenv("ARIES_LLM_API_KEY", "").strip():
        headers["Authorization"] = f"Bearer {os.environ['ARIES_LLM_API_KEY'].strip()}"
    return headers


def _resolve_model(model: str | None) -> str:
    chosen = (model or "").strip() or default_model()
    if not chosen:
        raise AriesLLMError(
            f"No model chosen for {PROVIDERS[provider()]['label']} yet. "
            "Download a model there first, then pick it in Settings → Engine "
            "(or set ARIES_LLM_MODEL)."
        )
    return chosen


def llm_status(timeout: int = 4) -> dict:
    """Provider + reachability + downloaded models. Never returns keys."""
    info = {"provider": provider(), "label": PROVIDERS[provider()]["label"],
            "base_url": base_url(), "model": default_model(),
            "needs_key": PROVIDERS[provider()]["needs_key"],
            "key_configured": bool(os.getenv("NVIDIA_API_KEY")) if provider() == "nvidia"
            else bool(os.getenv("ARIES_LLM_API_KEY")),
            "reachable": False, "models": [], "error": ""}
    if not base_url():
        info["error"] = "No base URL set for this provider."
        return info
    try:
        resp = requests.get(f"{base_url()}/models", headers=_headers(), timeout=timeout)
        if resp.ok:
            info["reachable"] = True
            info["models"] = [m.get("id", "") for m in resp.json().get("data", [])][:100]
        else:
            info["error"] = f"HTTP {resp.status_code}"
    except Exception as exc:  # local server simply not running yet
        info["error"] = ("not answering — is it running on this PC?"
                         if provider() != "nvidia" else str(exc)[:120])
    return info


def set_llm_config(provider_name: str, model: str = "", base: str = "") -> dict:
    """Switch provider at runtime + persist to engine.json in Aries home."""
    name = (provider_name or "").strip().lower()
    if name not in PROVIDERS:
        raise AriesLLMError(f"Unknown provider '{provider_name}'. "
                            f"Choose one of: {', '.join(PROVIDERS)}.")
    os.environ["ARIES_LLM_PROVIDER"] = name
    if model.strip():
        os.environ["ARIES_LLM_MODEL"] = model.strip()
    elif name == "nvidia":
        os.environ.pop("ARIES_LLM_MODEL", None)
    if base.strip():
        os.environ["ARIES_LLM_BASE_URL"] = base.strip().rstrip("/")
    else:
        os.environ.pop("ARIES_LLM_BASE_URL", None)
    # Persist (portable: travels on the SSD). Best-effort — cloud disk
    # may be read-only/ephemeral, runtime switch still applies.
    try:
        import pathlib
        home = pathlib.Path(os.getenv("ARIES_HOME", str(pathlib.Path.home() / ".aries")))
        home.mkdir(parents=True, exist_ok=True)
        (home / "engine.json").write_text(json.dumps({
            "provider": name, "model": os.getenv("ARIES_LLM_MODEL", ""),
            "base_url": os.getenv("ARIES_LLM_BASE_URL", ""),
        }), encoding="utf-8")
    except Exception:
        pass
    return llm_status()


class AriesLLMError(RuntimeError):
    """A clear, user-facing error from the LLM call."""


def _is_local() -> bool:
    """True when this backend is the PC sidecar, not the cloud.

    The sidecar sets ARIES_LOCAL_BACKEND=1 in prepare_environment().
    The key-missing error then points at the PC's Settings instead of
    the Render dashboard, so the stored reply is right on both
    surfaces (and in chat history).
    """
    return bool(os.getenv("ARIES_LOCAL_BACKEND"))


def _api_key() -> str:
    key = os.getenv("NVIDIA_API_KEY", "").strip()
    if not key:
        if _is_local():
            raise AriesLLMError(
                "No engine key on this PC yet — add it in Settings → "
                "More → Desktop, or switch the engine to Cloud there."
            )
        raise AriesLLMError(
            "NVIDIA_API_KEY is not set on the server. "
            "Set it in the Render dashboard (Environment), never in code."
        )
    return key


def _post_chat(
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int,
    timeout: int,
) -> dict:
    """One non-streaming call to the NVIDIA chat API.

    Returns the first choice dict (``{"message": {...},
    "finish_reason": ...}``). Raises :class:`AriesLLMError` with a
    clear, user-facing message on any failure — the same messages the
    callers have always shown.
    """
    model = _resolve_model(model)
    headers = _headers()
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        response = requests.post(
            f"{base_url()}/chat/completions",
            headers=headers,
            json=payload,
            timeout=timeout,
        )
    except requests.exceptions.Timeout as exc:
        raise AriesLLMError(
            "The NVIDIA API did not answer in time. Try again."
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        if provider() != "nvidia":
            raise AriesLLMError(
                f"{PROVIDERS[provider()]['label']} is not answering at "
                f"{base_url()} — is it running on this PC, with a model loaded?"
            ) from exc
        raise AriesLLMError(
            "Could not reach the NVIDIA API. Check the server connection."
        ) from exc
    except requests.exceptions.RequestException as exc:
        raise AriesLLMError(f"Network error talking to the NVIDIA API: {exc}") from exc

    if response.status_code == 401:
        if _is_local():
            raise AriesLLMError(
                "NVIDIA rejected the engine key on this PC (401). "
                "The key may be wrong, expired, or revoked — "
                "replace it in Settings → More → Desktop (Engine key)."
            )
        raise AriesLLMError(
            "NVIDIA rejected the server API key (401). "
            "The key may be wrong, expired, or revoked — "
            "rotate it in the Render dashboard."
        )
    if response.status_code == 410:
        raise AriesLLMError(
            f"NVIDIA says this model is gone (410): '{model}' may have "
            "reached end of life. Update CHAT_MODEL to a supported model."
        )
    if response.status_code == 429:
        raise AriesLLMError(
            "NVIDIA rate limit hit (429). Wait a minute and try again."
        )
    if not response.ok:
        raise AriesLLMError(
            f"NVIDIA API error {response.status_code}: {response.text[:300]}"
        )
    try:
        data = response.json()
        return data["choices"][0]
    except (ValueError, KeyError, IndexError) as exc:
        raise AriesLLMError(
            f"Unexpected reply from the NVIDIA API: {response.text[:300]}"
        ) from exc


def chat(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = MAX_TOKENS,
    timeout: int = DEFAULT_TIMEOUT,
) -> str:
    """Send a chat conversation to the model and return the reply text.

    If the model hits the token cap mid-reply (finish_reason
    "length"), the reply is continued from exactly where it stopped
    — up to MAX_CONTINUATIONS times — instead of being cut off
    mid-sentence.
    """
    full = ""
    current = list(messages)
    for _attempt in range(MAX_CONTINUATIONS + 1):
        choice = _post_chat(current, model, temperature, max_tokens, timeout)
        text = (choice.get("message") or {}).get("content") or ""
        full += text
        if choice.get("finish_reason") != "length" or not text:
            break
        # The model ran out of room mid-reply: continue it.
        current = current + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": CONTINUE_PROMPT},
        ]
    return full


def _stream_error(status: int, body: str, model: str) -> AriesLLMError:
    """The same user-facing errors as _post_chat, for the stream path."""
    if status == 401:
        if _is_local():
            return AriesLLMError(
                "NVIDIA rejected the engine key on this PC (401). "
                "The key may be wrong, expired, or revoked — "
                "replace it in Settings → More → Desktop (Engine key)."
            )
        return AriesLLMError(
            "NVIDIA rejected the server API key (401). "
            "The key may be wrong, expired, or revoked — "
            "rotate it in the Render dashboard."
        )
    if status == 410:
        return AriesLLMError(
            f"NVIDIA says this model is gone (410): '{model}' may have "
            "reached end of life. Update CHAT_MODEL to a supported model."
        )
    if status == 429:
        return AriesLLMError(
            "NVIDIA rate limit hit (429). Wait a minute and try again."
        )
    return AriesLLMError(f"NVIDIA API error {status}: {body[:300]}")


def chat_stream(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = MAX_TOKENS,
    timeout: int = DEFAULT_TIMEOUT,
):
    """Stream a chat reply from the model, yielding text as it arrives.

    The Hermes Athena pattern: ``"stream": True`` on the same model,
    so the first words reach the caller in ~1-2s instead of after
    the whole reply is generated. Yields str chunks. Like
    :func:`chat`, a reply that hits the token cap (finish_reason
    "length") is continued from exactly where it stopped, so a reply
    is never cut off mid-sentence. Raises :class:`AriesLLMError` on
    failure, or when the stream yields no content at all.
    """
    current = list(messages)
    yielded_any = False
    for _attempt in range(MAX_CONTINUATIONS + 1):
        payload = {
            "model": _resolve_model(model),
            "messages": current,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        try:
            with httpx.stream(
                "POST",
                f"{base_url()}/chat/completions",
                headers={**_headers(), "Accept": "text/event-stream"},
                json=payload,
                timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    body = resp.read().decode("utf-8", "replace")
                    raise _stream_error(resp.status_code, body, model)
                finish_reason = None
                partial = ""
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        choice = json.loads(data)["choices"][0]
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                    content = (choice.get("delta") or {}).get("content") or ""
                    if content:
                        yielded_any = True
                        partial += content
                        yield content
                if finish_reason != "length" or not partial:
                    if not yielded_any:
                        raise AriesLLMError(
                            "The engine came back empty — try asking again."
                        )
                    return
                # The model ran out of room mid-reply: continue it.
                current = current + [
                    {"role": "assistant", "content": partial},
                    {"role": "user", "content": CONTINUE_PROMPT},
                ]
        except httpx.TimeoutException as exc:
            raise AriesLLMError(
                "The NVIDIA API did not answer in time. Try again."
            ) from exc
        except httpx.RequestError as exc:
            if provider() != "nvidia":
                raise AriesLLMError(
                    f"{PROVIDERS[provider()]['label']} is not answering at "
                    f"{base_url()} — is it running on this PC, with a model loaded?"
                ) from exc
            raise AriesLLMError(
                "Could not reach the NVIDIA API. Check the server connection."
            ) from exc


def describe_image(image_bytes: bytes, mime: str, question: str = "") -> str:
    """Describe an image with the vision model, if one is configured.

    Falls back honestly when no vision model is configured or the
    model call fails — the caller reports this instead of inventing
    a description of an image it cannot see.
    """
    if not VISION_MODEL:
        raise AriesLLMError(
            "VISION_MODEL is not configured on the server, so I cannot "
            "see this image yet. The vision model "
            "(meta/llama-3.2-11b-vision-instruct) is unconfirmed on "
            "NVIDIA hosting — set VISION_MODEL only after verifying "
            "the model ID is live."
        )
    b64 = base64.b64encode(image_bytes).decode("ascii")
    prompt = (
        "Describe this image in detail: layout, windows, readable text "
        "quoted exactly, colours, and anything notable. Only describe "
        "what is actually visible. "
        + (f"Also answer this question about it: {question}" if question else "")
    )
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                },
            ],
        }
    ]
    return chat(messages, model=VISION_MODEL, max_tokens=1024)
