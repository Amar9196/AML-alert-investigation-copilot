"""LLM provider interface.

All model calls go through `get_provider(config).generate(system, user,
max_tokens=1024, json_mode=False)`. Providers:
- "mock": deterministic, no network. Default for tests and evaluation. It is
  returned bare: never cached, never throttled.
- "anthropic": Anthropic Messages API, temperature 0.
- any name under config["providers"] (e.g. "gemini"): OpenAI-compatible
  Chat Completions API, temperature 0. `json_mode` asks for a JSON object
  reply, and the section's `reasoning_effort` and `reasoning` (an object, such as
  OpenRouter's {"enabled": false}) are sent when they are set.

Every other provider comes back as ResponseCache(Throttle(provider)):
- The provider retries HTTP 429, HTTP 5xx and network or timeout errors, 3
  attempts in all, waiting 2s then 4s, or the Retry-After seconds capped at 60s.
  Any other HTTP error raises LLMError at once.
- ResponseCache keeps each reply in <cache_dir>/llm/<sha256>.json, keyed by
  provider, model, system, user and max_tokens. AMLCP_LLM_CACHE=off turns it off.
  A cached reply returns before the throttle, so it never waits.
- Throttle starts requests at least 60/rpm seconds apart when the provider section
  sets `rpm`. Every Throttle for one Throttle_Key (provider, base_url or "",
  model_id) shares one last-request time and lock, so requests from separate
  get_provider calls (back-to-back investigations) and from concurrent threads
  are spaced together.

`sleep` and `monotonic` are injectable so tests run on a fake clock. The API key
never appears in an LLMError message, a cache file or a repr.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import math
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Protocol

from contracts import canonical_json, sha256_hex

from .config import REPO_ROOT

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

MAX_ATTEMPTS = 3  # the first request and up to two retries
BACKOFF_SECONDS = (2.0, 4.0)  # the wait before the second and before the third attempt
MAX_RETRY_AFTER = 60.0
CACHE_ENV = "AMLCP_LLM_CACHE"  # "off" disables the response cache


class LLMError(RuntimeError):
    """A provider failure.

    `status` is the HTTP status, or None for a network or timeout error or a bad
    reply. `retry_after` is the Retry-After seconds the server sent, or None.
    """

    def __init__(self, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class LLMProvider(Protocol):
    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str: ...


class MockProvider:
    """Deterministic provider. Returns `responder(system, user)` or a fixed reply.
    max_tokens and json_mode are accepted and ignored."""

    def __init__(self, responder: Optional[Callable[[str, str], str]] = None):
        self._responder = responder

    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str:
        if self._responder is not None:
            return self._responder(system, user)
        return "ready"


class _HTTPProvider:
    """A JSON POST with retries, shared by the Anthropic and OpenAI-compatible providers."""

    api_name = "LLM API"

    def __init__(self, api_key: str, timeout: float, sleep: Callable[[float], None]):
        self._api_key = api_key
        self._timeout = timeout
        self._sleep = sleep

    def _request(self, url: str, body: dict, headers: dict) -> dict:
        """POST `body` and return the JSON reply. HTTP 429, HTTP 5xx and network or
        timeout errors are retried, MAX_ATTEMPTS attempts in all; any other failure,
        or the last attempt's, raises LLMError."""
        data = json.dumps(body).encode()
        attempt = 1
        while True:
            try:
                raw = _post(url, data, headers, self._timeout, self.api_name, self._api_key)
                break
            except LLMError as exc:
                if not _transient(exc):
                    raise
                if attempt == MAX_ATTEMPTS:
                    raise LLMError(
                        f"{exc} (gave up after {attempt} attempts)", status=exc.status, retry_after=exc.retry_after
                    ) from None
                self._sleep(_retry_wait(exc, attempt))
                attempt += 1
        try:
            return json.loads(raw)
        except ValueError:
            raise LLMError(f"{self.api_name} reply is not JSON") from None


class AnthropicProvider(_HTTPProvider):
    api_name = "Anthropic API"

    def __init__(self, model_id: str, api_key: str, timeout: float = 60.0, *,
                 sleep: Callable[[float], None] = time.sleep):
        if not model_id:
            raise LLMError("model_id is required for the anthropic provider")
        super().__init__(api_key, timeout, sleep)
        self.model_id = model_id

    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str:
        """json_mode is accepted and ignored: the Messages API has no JSON switch."""
        body = {
            "model": self.model_id,
            "max_tokens": max_tokens,
            "temperature": 0,
            "messages": [{"role": "user", "content": user}],
        }
        if system:
            body["system"] = system
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        payload = self._request(ANTHROPIC_URL, body, headers)
        return "".join(
            block.get("text", "") for block in payload.get("content", []) if block.get("type") == "text"
        )


class OpenAICompatibleProvider(_HTTPProvider):
    """Chat Completions API. Works with Gemini, OpenAI, Groq, OpenRouter and Ollama."""

    def __init__(self, base_url: str, model_id: str, api_key: str, timeout: float = 60.0, *,
                 reasoning_effort: Optional[str] = None, reasoning: Optional[dict] = None,
                 sleep: Callable[[float], None] = time.sleep):
        if not base_url or not model_id:
            raise LLMError("base_url and model_id are required for an OpenAI-compatible provider")
        super().__init__(api_key, timeout, sleep)
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model_id = model_id
        self._reasoning_effort = reasoning_effort
        self._reasoning = dict(reasoning) if reasoning else None

    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str:
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        body = {"model": self.model_id, "messages": messages, "temperature": 0, "max_tokens": max_tokens}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if self._reasoning_effort:
            body["reasoning_effort"] = self._reasoning_effort
        if self._reasoning:
            body["reasoning"] = dict(self._reasoning)
        headers = {"Authorization": f"Bearer {self._api_key}", "content-type": "application/json"}
        payload = self._request(self.url, body, headers)
        choices = payload.get("choices") or []
        if not choices:
            raise LLMError("LLM API returned no choices")
        return choices[0].get("message", {}).get("content") or ""


class _Wrapper:
    """Passes generate on to `inner`; model_id is the inner provider's."""

    def __init__(self, inner: LLMProvider):
        self.inner = inner

    @property
    def model_id(self) -> str:
        return self.inner.model_id


class ResponseCache(_Wrapper):
    """Read-through, write-through reply cache in <cache_dir>/llm/<key>.json.

    The key is cache_key(provider, model_id, system, user, max_tokens) and the file
    holds {"reply": <text>} only. A missing, unreadable or non-JSON entry is a miss,
    so the provider is called. A write goes to a temp file renamed into place; a
    failed write is skipped. AMLCP_LLM_CACHE=off (read on every call) skips reads and
    writes, and no cache_dir means no caching.
    """

    def __init__(self, inner: LLMProvider, provider: str, cache_dir: Optional[Path]):
        super().__init__(inner)
        self._provider = provider
        self._dir = Path(cache_dir) / "llm" if cache_dir else None

    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str:
        path = self._path(system, user, max_tokens)
        reply = _read_reply(path) if path is not None else None
        if reply is None:
            reply = self.inner.generate(system, user, max_tokens=max_tokens, json_mode=json_mode)
            if path is not None:
                _write_reply(path, reply)
        return reply

    def _path(self, system: str, user: str, max_tokens: int) -> Optional[Path]:
        if self._dir is None or os.environ.get(CACHE_ENV, "").strip().lower() == "off":
            return None
        return self._dir / f"{cache_key(self._provider, self.model_id, system, user, max_tokens)}.json"


ThrottleKey = tuple[str, str, str]  # Throttle_Key: (provider, base_url or "", model_id)


class _ThrottleState:
    """One Throttle_Key's last request start (monotonic seconds, None before the first)
    and the lock held while it is read, waited on and updated."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.last: Optional[float] = None


_THROTTLES: dict[ThrottleKey, _ThrottleState] = {}  # the Throttle_Registry
_REGISTRY_LOCK = threading.Lock()


def _throttle_state(key: ThrottleKey) -> _ThrottleState:
    with _REGISTRY_LOCK:
        return _THROTTLES.setdefault(key, _ThrottleState())


def reset_throttles() -> None:
    """Clear the Throttle_Registry, so no key remembers a last request (tests only)."""
    with _REGISTRY_LOCK:
        _THROTTLES.clear()


class Throttle(_Wrapper):
    """Starts requests at least 60/rpm seconds apart, sleeping only for the time still
    missing. Every Throttle built with the same `key` shares one _ThrottleState from
    the Throttle_Registry, so the spacing holds across instances and threads. The
    key's lock is held while the wait is computed, slept and the start recorded, not
    while the request runs. No wait when rpm is unset or not positive."""

    def __init__(self, inner: LLMProvider, rpm: Optional[float] = None, *, key: ThrottleKey,
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic):
        super().__init__(inner)
        self._interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._state = _throttle_state(key)
        self._sleep = sleep
        self._monotonic = monotonic

    def generate(self, system: str, user: str, max_tokens: int = 1024, json_mode: bool = False) -> str:
        state = self._state
        with state.lock:
            if self._interval and state.last is not None:
                wait = state.last + self._interval - self._monotonic()
                if wait > 0:
                    self._sleep(wait)
            state.last = self._monotonic()
        return self.inner.generate(system, user, max_tokens=max_tokens, json_mode=json_mode)


def cache_key(provider: str, model_id: str, system: str, user: str, max_tokens: int) -> str:
    """The Response_Cache key: sha256 of the canonical JSON of the five inputs."""
    return sha256_hex(canonical_json([provider, model_id, system, user, max_tokens]))


def _read_reply(path: Path) -> Optional[str]:
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # missing, unreadable, not UTF-8 or not JSON
        return None
    reply = entry.get("reply") if isinstance(entry, dict) else None
    return reply if isinstance(reply, str) else None


def _write_reply(path: Path, reply: str) -> None:
    """Write {"reply": reply} to a temp file in the cache folder and rename it onto
    `path`, so a reader never sees half an entry. Best effort: an OSError skips it."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    except OSError:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"reply": reply}, handle, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _post(url: str, data: bytes, headers: dict, timeout: float, name: str, secret: str) -> bytes:
    """One POST; the reply body. Any failure is an LLMError with `secret` masked."""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        # The error body describes the problem. Some APIs quote the key back, so it is
        # masked before the body is shortened.
        message = _mask(f"{name} returned HTTP {exc.code}: {_error_body(exc)}", secret)[:400]
        raise LLMError(message, status=exc.code, retry_after=_retry_after(exc.headers)) from None
    except urllib.error.URLError as exc:
        raise LLMError(_mask(f"{name} unreachable: {exc.reason}", secret)) from None
    except (OSError, http.client.HTTPException) as exc:  # a timeout, a reset or a cut-off reply
        raise LLMError(f"{name} request failed: {type(exc).__name__}") from None


def _error_body(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode(errors="replace")
    except (OSError, http.client.HTTPException):
        return ""


def _mask(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _retry_after(headers) -> Optional[float]:
    """Retry-After in seconds, or None when it is absent or not a number (an HTTP date, say)."""
    value = headers.get("Retry-After") if headers is not None else None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _transient(exc: LLMError) -> bool:
    """HTTP 429, HTTP 5xx, or a network or timeout error (which has no status)."""
    return exc.status is None or exc.status == 429 or 500 <= exc.status <= 599


def _retry_wait(exc: LLMError, attempt: int) -> float:
    """Seconds to wait after failed attempt `attempt`: Retry-After capped at 60s, else 2s then 4s."""
    if exc.retry_after is not None:
        return min(exc.retry_after, MAX_RETRY_AFTER)
    return BACKOFF_SECONDS[attempt - 1]


def _api_key(env_var: str, secret_name: Optional[str], region: str) -> str:
    key = os.environ.get(env_var)
    if key:
        return key
    if not secret_name:
        raise LLMError(f"Set {env_var} or a Secrets Manager secret name in config.json")
    import boto3  # Imported here so the mock provider needs no AWS dependency.

    client = boto3.client("secretsmanager", region_name=region)
    return client.get_secret_value(SecretId=secret_name)["SecretString"].strip()


def _cache_dir(config: dict) -> Optional[Path]:
    """config["cache_dir"], a relative one taken from the repo root; None when unset."""
    value = config.get("cache_dir")
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def get_provider(config: dict, *, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> LLMProvider:
    """The provider config["llm_provider"] names. Mock comes back bare; any other as
    ResponseCache(Throttle(provider)), throttled by the provider section's `rpm` on the
    shared state for the Throttle_Key (provider, base_url or "", model_id). `sleep`
    and `monotonic` time the retries and the throttle."""
    provider = config.get("llm_provider", "mock")
    region = config.get("region", "us-east-1")
    if provider == "mock":
        return MockProvider()
    section = (config.get("providers") or {}).get(provider)
    if provider == "anthropic":
        key = _api_key("ANTHROPIC_API_KEY", config.get("anthropic_secret_name"), region)
        raw = AnthropicProvider(config.get("model_id", ""), key, sleep=sleep)
    elif section is not None:
        key = _api_key(section.get("api_key_env", ""), section.get("secret_name"), region)
        raw = OpenAICompatibleProvider(
            section.get("base_url", ""), section.get("model_id", ""), key,
            reasoning_effort=section.get("reasoning_effort"), reasoning=section.get("reasoning"), sleep=sleep,
        )
    else:
        raise LLMError(f"Unknown llm_provider: {provider!r}")
    section = section or {}
    throttle_key = (provider, section.get("base_url") or "", raw.model_id)
    throttled = Throttle(raw, section.get("rpm"), key=throttle_key, sleep=sleep, monotonic=monotonic)
    return ResponseCache(throttled, provider, _cache_dir(config))
