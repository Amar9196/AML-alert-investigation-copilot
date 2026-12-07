"""Tests for agent.llm: providers, retry, throttle, response cache and JSON mode.

Properties 18-21, 23 and 32 from design.md are checked with example tables, because
requirements.txt is frozen and has no property-based testing library. A fake
transport replaces urllib.request.urlopen, a fake clock replaces time.sleep and
time.monotonic, every cache lives in tmp_path, and the throttle registry is cleared
around each test, so nothing reaches the network, nothing really sleeps, no spacing
carries over between tests and the repo's .cache/ is never written.
"""
import email.message
import io
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from agent import investigate, llm
from agent.config import load_config
from agent.tool_client import StubTools
from contracts import canonical_json, sha256_hex

KEY = "SENTINEL-KEY-8c1f"  # a fake API key that must never leak
OPENAI_OK = {"choices": [{"message": {"content": "ready"}}]}
ANTHROPIC_OK = {"content": [{"type": "text", "text": "ready"}]}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """No shell setting can switch the cache off or supply a real API key."""
    for name in ("AMLCP_LLM_CACHE", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def fresh_throttles():
    """Each test starts and ends with an empty throttle registry, so no last-request
    time (on a fake clock or the real one) carries over to another test."""
    llm.reset_throttles()
    yield
    llm.reset_throttles()


class FakeClock:
    """Stands in for time.monotonic and time.sleep: sleeping advances the clock."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


class FakeAPI:
    """Stands in for urllib.request.urlopen. Answers with the outcomes in order, the
    last one repeating: a dict is a JSON reply and an exception is raised. Records
    each request's body and headers, and the clock time when a clock is given."""

    def __init__(self, outcomes, clock=None):
        self.outcomes = outcomes
        self.clock = clock
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append({
            "body": json.loads(request.data),
            "headers": dict(request.header_items()),
            "at": self.clock.now if self.clock else None,
        })
        outcome = self.outcomes[min(len(self.requests), len(self.outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return FakeResponse(outcome)


@pytest.fixture
def api(monkeypatch):
    """api(*outcomes, clock=None) installs a FakeAPI in place of urlopen and returns it."""
    def install(*outcomes, clock=None):
        fake = FakeAPI(outcomes or (OPENAI_OK,), clock)
        monkeypatch.setattr(urllib.request, "urlopen", fake)
        return fake
    return install


def http_error(code, body="", retry_after=None):
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.test", code, "error", headers, io.BytesIO(body.encode()))


def openai_provider(clock):
    return llm.OpenAICompatibleProvider("https://example.test/v1", "gemini-x", KEY, sleep=clock.sleep)


def anthropic_provider(clock):
    return llm.AnthropicProvider("claude-x", KEY, sleep=clock.sleep)


PROVIDERS = {"openai_compatible": (openai_provider, OPENAI_OK), "anthropic": (anthropic_provider, ANTHROPIC_OK)}


def gemini_config(cache_dir=None, **section):
    """A gemini config on the fake endpoint, with extra provider-section keys and,
    when given, a cache_dir. Without one the cache is off."""
    config = {
        "llm_provider": "gemini",
        "providers": {
            "gemini": {
                "base_url": "https://example.test/v1beta/openai/",
                "model_id": "gemini-x",
                "api_key_env": "GEMINI_API_KEY",
                **section,
            }
        },
    }
    if cache_dir is not None:
        config["cache_dir"] = str(cache_dir)
    return config


GEMINI_CONFIG = gemini_config()


def entry_path(cache_dir, system="sys", user="hello", max_tokens=1024):
    return cache_dir / "llm" / f"{llm.cache_key('gemini', 'gemini-x', system, user, max_tokens)}.json"


# ------------------------------------------------------- providers and keys


def test_mock_is_default():
    assert isinstance(llm.get_provider({}), llm.MockProvider)


def test_mock_responder_is_used():
    provider = llm.MockProvider(lambda system, user: f"{system}|{user}")
    assert provider.generate("sys", "hi") == "sys|hi"


def test_unknown_provider_rejected():
    with pytest.raises(llm.LLMError):
        llm.get_provider({"llm_provider": "nope"})


def test_anthropic_key_from_env(monkeypatch):
    """get_provider wraps the provider as ResponseCache(Throttle(provider)).

    **Validates: Requirements 9.20, 15.6**
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider = llm.get_provider({"llm_provider": "anthropic", "model_id": "m"})
    assert isinstance(provider, llm.ResponseCache)
    assert isinstance(provider.inner, llm.Throttle)
    assert isinstance(provider.inner.inner, llm.AnthropicProvider)
    assert provider.model_id == "m"


def test_anthropic_missing_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(llm.LLMError):
        llm.get_provider({"llm_provider": "anthropic", "model_id": "m"})


def test_anthropic_request_shape(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data)
        captured["headers"] = dict(request.header_items())
        return FakeResponse(ANTHROPIC_OK)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = llm.AnthropicProvider("model-x", "secret")
    assert provider.generate("sys", "hello") == "ready"
    assert captured["body"]["temperature"] == 0
    assert captured["body"]["model"] == "model-x"
    assert captured["body"]["system"] == "sys"
    assert captured["headers"]["X-api-key"] == "secret"


def test_gemini_missing_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(llm.LLMError):
        llm.get_provider(GEMINI_CONFIG)


def test_gemini_request_shape(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        captured["headers"] = dict(request.header_items())
        return FakeResponse(OPENAI_OK)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    provider = llm.get_provider(GEMINI_CONFIG)
    assert isinstance(provider.inner.inner, llm.OpenAICompatibleProvider)
    assert provider.model_id == "gemini-x"
    assert provider.generate("sys", "hello") == "ready"
    assert captured["url"] == "https://example.test/v1beta/openai/chat/completions"
    assert captured["body"]["temperature"] == 0
    assert captured["body"]["model"] == "gemini-x"
    assert captured["body"]["max_tokens"] == 1024
    assert captured["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert "response_format" not in captured["body"] and "reasoning_effort" not in captured["body"]
    assert captured["headers"]["Authorization"] == "Bearer g-key"


# ------------------------------------------------------ retry (Property 18)


@pytest.mark.parametrize("kind", PROVIDERS)
def test_retry_429_then_success(api, kind):
    """Property 18: an HTTP 429 is retried after 2s with the same request, and the
    reply to the retry is returned.

    **Validates: Requirements 9.3, 9.4, 9.8**
    """
    make, ok = PROVIDERS[kind]
    clock = FakeClock()
    fake = api(http_error(429), ok)
    assert make(clock).generate("sys", "hello") == "ready"
    assert len(fake.requests) == 2
    assert fake.requests[0]["body"] == fake.requests[1]["body"]
    assert clock.sleeps == [2.0]


# Retry-After header -> seconds waited before the retry. A value that is not a
# number of seconds (an HTTP date, text, NaN, a negative) falls back to 2s.
RETRY_AFTER = [
    ("5", 5.0), ("1.5", 1.5), ("0", 0.0), ("60", 60.0), ("120", 60.0), ("3600", 60.0),
    ("Wed, 21 Oct 2026 07:28:00 GMT", 2.0), ("soon", 2.0), ("nan", 2.0), ("-3", 2.0),
]


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("header,wait", RETRY_AFTER)
def test_retry_after_honoured_capped(api, status, header, wait):
    """Property 18: a failing response's numeric Retry-After is the wait before the
    next attempt, capped at 60s.

    **Validates: Requirements 9.5**
    """
    clock = FakeClock()
    fake = api(http_error(status, retry_after=header), OPENAI_OK)
    assert openai_provider(clock).generate("sys", "hello") == "ready"
    assert len(fake.requests) == 2
    assert clock.sleeps == [wait]


FAILURES = {
    "http_500": lambda: http_error(500),
    "http_502": lambda: http_error(502),
    "http_503": lambda: http_error(503),
    "network": lambda: urllib.error.URLError("connection refused"),
    "timeout": lambda: TimeoutError("timed out"),
    "reset": lambda: ConnectionResetError("connection reset by peer"),
}


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize("failure", FAILURES)
def test_retry_5xx(api, failure, kind):
    """Property 18: HTTP 5xx and network or timeout errors are retried, waiting 2s
    then 4s, so a reply on the third attempt is returned.

    **Validates: Requirements 9.3, 9.4**
    """
    make, ok = PROVIDERS[kind]
    clock = FakeClock()
    fake = api(FAILURES[failure](), FAILURES[failure](), ok)
    assert make(clock).generate("sys", "hello") == "ready"
    assert len(fake.requests) == 3
    assert clock.sleeps == [2.0, 4.0]


@pytest.mark.parametrize("kind", PROVIDERS)
@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_no_retry_on_400(api, code, kind):
    """Property 18: an HTTP 4xx other than 429 raises LLMError on the first attempt,
    even with a Retry-After. The error carries the status and the Retry-After.

    **Validates: Requirements 9.1, 9.6**
    """
    make, ok = PROVIDERS[kind]
    clock = FakeClock()
    fake = api(http_error(code, body='{"error": "bad request"}', retry_after="1"), ok)
    with pytest.raises(llm.LLMError) as caught:
        make(clock).generate("sys", "hello")
    assert len(fake.requests) == 1
    assert clock.sleeps == []
    assert (caught.value.status, caught.value.retry_after) == (code, 1.0)
    assert f"HTTP {code}" in str(caught.value)


# failure on every attempt -> (status, retry_after) of the LLMError, waits between attempts
GIVE_UP = {
    "http_503": (lambda: http_error(503), (503, None), [2.0, 4.0]),
    "http_429_retry_after": (lambda: http_error(429, retry_after="7"), (429, 7.0), [7.0, 7.0]),
    "network": (lambda: urllib.error.URLError("no route to host"), (None, None), [2.0, 4.0]),
    "timeout": (lambda: TimeoutError("timed out"), (None, None), [2.0, 4.0]),
}


@pytest.mark.parametrize("case", GIVE_UP)
def test_gives_up_after_three_attempts(api, case):
    """Property 18: when all 3 attempts fail, LLMError is raised and no fourth request
    is made. A network or timeout error has no status or retry_after.

    **Validates: Requirements 9.1, 9.3, 9.7**
    """
    failure, attributes, waits = GIVE_UP[case]
    clock = FakeClock()
    fake = api(failure(), failure(), failure(), OPENAI_OK)  # a fourth attempt would succeed
    with pytest.raises(llm.LLMError) as caught:
        openai_provider(clock).generate("sys", "hello")
    assert len(fake.requests) == 3
    assert clock.sleeps == waits
    assert (caught.value.status, caught.value.retry_after) == attributes
    assert "3 attempts" in str(caught.value)
    assert (llm.LLMError("x").status, llm.LLMError("x").retry_after) == (None, None)


# --------------------------------------------------- throttle (Property 19)


def test_throttle_spacing_fake_clock(api, monkeypatch):
    """Property 19: with rpm 8 in the provider section, the provider get_provider
    builds starts requests at least 7.5s apart on the injected clock, sleeping only
    for the time still missing.

    **Validates: Requirements 9.8, 9.9**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    fake = api(OPENAI_OK, clock=clock)
    provider = llm.get_provider(gemini_config(rpm=8), sleep=clock.sleep, monotonic=clock.monotonic)

    provider.generate("sys", "one")  # the first request does not wait
    provider.generate("sys", "two")  # straight after it: the full 7.5s
    clock.now += 3.0
    provider.generate("sys", "three")  # 3s after the last one: the 4.5s still missing
    clock.now += 20.0
    provider.generate("sys", "four")  # long after: no wait

    assert clock.sleeps == [7.5, 4.5]
    starts = [request["at"] for request in fake.requests]
    assert len(starts) == 4
    assert all(later - earlier >= 7.5 for earlier, later in zip(starts, starts[1:]))


@pytest.mark.parametrize("section", [{}, {"rpm": None}, {"rpm": 0}])
def test_no_throttle_without_rpm(api, monkeypatch, section):
    """Property 19: with no rpm in the provider section, back-to-back requests never wait.

    **Validates: Requirements 9.10**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    fake = api(OPENAI_OK, clock=clock)
    provider = llm.get_provider(gemini_config(**section), sleep=clock.sleep, monotonic=clock.monotonic)
    for n in range(5):
        provider.generate("sys", f"call {n}")
    assert len(fake.requests) == 5
    assert clock.sleeps == []


# ------------------------------------------- shared throttle (Property 32)


def test_throttle_shared_across_get_provider_calls(api, monkeypatch):
    """Property 32: providers from separate get_provider calls for one Throttle_Key,
    as back-to-back investigations build them, share one spacing: a new provider's
    first request waits the time still missing since the last one. reset_throttles
    forgets it.

    **Validates: Requirements 15.1, 15.2, 15.4, 15.8, 15.9**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    fake = api(OPENAI_OK, clock=clock)
    config = gemini_config(rpm=8)

    def build():
        return llm.get_provider(config, sleep=clock.sleep, monotonic=clock.monotonic)

    build().generate("sys", "one")  # the first investigation's request does not wait
    clock.now += 3.0
    build().generate("sys", "two")  # the next one's, 3s later: the 4.5s still missing
    build().generate("sys", "three")  # straight after: the full 7.5s
    assert clock.sleeps == [4.5, 7.5]
    starts = [request["at"] for request in fake.requests]
    assert [later - earlier for earlier, later in zip(starts, starts[1:])] == [7.5, 7.5]

    llm.reset_throttles()
    build().generate("sys", "four")  # straight after, but the registry is empty: no wait
    assert clock.sleeps == [4.5, 7.5]


# a Throttle_Key part -> a config like gemini_config(rpm=8) that differs in that part only
OTHER_KEY = {
    "model_id": lambda: gemini_config(rpm=8, model_id="gemini-y"),
    "base_url": lambda: gemini_config(rpm=8, base_url="https://other.test/v1/"),
    "provider": lambda: {"llm_provider": "other", "providers": {"other": gemini_config(rpm=8)["providers"]["gemini"]}},
}


@pytest.mark.parametrize("part", OTHER_KEY)
def test_throttle_separate_per_model(api, monkeypatch, part):
    """Property 32: providers whose Throttle_Key differs, by model_id, base_url or
    provider name, keep separate spacing: neither waits for the other's requests.

    **Validates: Requirements 15.1, 15.4**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    fake = api(OPENAI_OK, clock=clock)
    first = llm.get_provider(gemini_config(rpm=8), sleep=clock.sleep, monotonic=clock.monotonic)
    other = llm.get_provider(OTHER_KEY[part](), sleep=clock.sleep, monotonic=clock.monotonic)

    first.generate("sys", "one")
    other.generate("sys", "two")  # another key: no wait for the first key's request
    assert clock.sleeps == []
    first.generate("sys", "three")  # the first key again: the full 7.5s since its own request
    other.generate("sys", "four")  # 7.5s after the other key's own request: no wait
    assert clock.sleeps == [7.5]
    assert len(fake.requests) == 4


def test_cache_hit_skips_throttle(api, monkeypatch, tmp_path):
    """Property 32: with rpm set, a reply served from the Response_Cache waits nothing
    and does not count as a request, so the next cache miss waits only the time still
    missing since the last real request.

    **Validates: Requirements 15.6, 15.7**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    fake = api(OPENAI_OK, clock=clock)
    config = gemini_config(tmp_path, rpm=8)
    provider = llm.get_provider(config, sleep=clock.sleep, monotonic=clock.monotonic)

    assert provider.generate("sys", "hello") == "ready"  # a miss: requested at once, then cached
    clock.now += 5.0
    for again in (provider, llm.get_provider(config, sleep=clock.sleep, monotonic=clock.monotonic)):
        assert again.generate("sys", "hello") == "ready"  # 5s later, a hit: no wait, no request
    assert clock.sleeps == [] and len(fake.requests) == 1

    provider.generate("sys", "a new prompt")  # a miss: the 2.5s still missing since the request
    assert clock.sleeps == [2.5] and len(fake.requests) == 2


class ThreadClock(FakeClock):
    """A FakeClock that threads share: reads and sleeps take a lock, and each thread
    keeps its own last reading, which is when its throttle let its request start
    (another thread may move the clock on before the request is made)."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._local = threading.local()

    def monotonic(self):
        with self._lock:
            self._local.read = self.now
            return self.now

    def sleep(self, seconds):
        with self._lock:
            super().sleep(seconds)

    def last_read(self):
        return self._local.read


def test_throttle_thread_safe_spacing(monkeypatch):
    """Property 32: two threads, each with its own provider for one Throttle_Key as two
    Streamlit sessions have, make 3 requests each at the same time. The 6 requests
    start at least 7.5s apart on the shared fake clock, each waiting only the 7.5s
    still missing, and the throttle reads the clock and sleeps only while it holds
    the key's lock.

    **Validates: Requirements 15.2, 15.3, 15.4, 15.8**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = ThreadClock()
    config = gemini_config(rpm=8)
    key = ("gemini", config["providers"]["gemini"]["base_url"], "gemini-x")
    starts, held, errors = [], [], []
    record = threading.Lock()

    def fake_urlopen(request, timeout):
        with record:
            starts.append(clock.last_read())
        return FakeResponse(OPENAI_OK)

    def monotonic():
        held.append(llm._THROTTLES[key].lock.locked())
        return clock.monotonic()

    def sleep(seconds):
        held.append(llm._THROTTLES[key].lock.locked())
        clock.sleep(seconds)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ready = threading.Barrier(2, timeout=5)

    def session(name):
        try:
            provider = llm.get_provider(config, sleep=sleep, monotonic=monotonic)
            ready.wait()
            for n in range(3):
                provider.generate("sys", f"{name} {n}")
        except Exception as exc:  # pytest does not see an exception raised in a thread
            errors.append(exc)

    threads = [threading.Thread(target=session, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == [] and not any(thread.is_alive() for thread in threads)
    assert len(starts) == 6
    ordered = sorted(starts)
    assert all(later - earlier >= 7.5 for earlier, later in zip(ordered, ordered[1:]))
    assert clock.sleeps == [7.5] * 5
    assert held and all(held)


# ---------------------------------------------------- cache (Property 20)


def test_cache_hit_skips_network(api, monkeypatch, tmp_path):
    """Property 20: the first generate writes the reply to a temp file renamed to
    <cache_dir>/llm/<sha256 of canonical JSON of provider, model, system, user,
    max_tokens>.json. The same generate again, on this or a new provider instance,
    is served from that file with no request.

    **Validates: Requirements 9.11, 9.12, 9.20**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    fake = api(OPENAI_OK)
    renames = []
    real_replace = os.replace

    def recording_replace(src, dst):
        renames.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording_replace)
    config = gemini_config(tmp_path)
    provider = llm.get_provider(config)
    assert provider.generate("sys", "hello", max_tokens=99, json_mode=True) == "ready"

    key = sha256_hex(canonical_json(["gemini", "gemini-x", "sys", "hello", 99]))
    entry = tmp_path / "llm" / f"{key}.json"
    assert json.loads(entry.read_text(encoding="utf-8")) == {"reply": "ready"}
    assert [path.name for path in entry.parent.iterdir()] == [entry.name]  # no temp file left
    (src, dst), = renames
    assert dst == str(entry) and os.path.dirname(src) == str(entry.parent) and src.endswith(".tmp")
    assert len(fake.requests) == 1

    entry.write_text(json.dumps({"reply": "from cache"}), encoding="utf-8")
    for again in (provider, llm.get_provider(config)):
        assert again.generate("sys", "hello", max_tokens=99, json_mode=True) == "from cache"
    assert len(fake.requests) == 1


def test_cache_key_varies_with_input(api, monkeypatch, tmp_path):
    """Property 20: changing any one of provider, model, system, user or max_tokens
    gives a new key, so a new request and a new file. Repeating every call is then
    served from the cache.

    **Validates: Requirements 9.11**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    fake = api(OPENAI_OK)
    calls = [
        ("gemini", "gemini-x", "sys", "hello", 1024),
        ("other", "gemini-x", "sys", "hello", 1024),
        ("gemini", "gemini-y", "sys", "hello", 1024),
        ("gemini", "gemini-x", "sys 2", "hello", 1024),
        ("gemini", "gemini-x", "sys", "hello 2", 1024),
        ("gemini", "gemini-x", "sys", "hello", 2048),
    ]

    def call(provider, model, system, user, max_tokens):
        section = {**gemini_config()["providers"]["gemini"], "model_id": model}
        config = {"llm_provider": provider, "providers": {provider: section}, "cache_dir": str(tmp_path)}
        return llm.get_provider(config).generate(system, user, max_tokens=max_tokens)

    for args in calls:
        call(*args)
    keys = {sha256_hex(canonical_json(list(args))) for args in calls}
    assert len(keys) == len(calls)
    assert {path.stem for path in (tmp_path / "llm").iterdir()} == keys
    assert len(fake.requests) == len(calls)

    for args in calls:
        assert call(*args) == "ready"
    assert len(fake.requests) == len(calls)


CORRUPT = {
    "not_json": b"{not json",
    "empty": b"",
    "not_utf8": b"\xff\xfe\x00",
    "wrong_shape": b'["ready"]',
    "reply_not_text": b'{"reply": 5}',
}


@pytest.mark.parametrize("case", [*CORRUPT, "directory"])
def test_corrupt_cache_entry_ignored(api, monkeypatch, tmp_path, case):
    """Property 20: an entry that is not JSON, not a reply, or cannot be read at all
    is ignored: the provider is called and its reply returned. A bad file is replaced
    by the new entry, and no temp file is left behind.

    **Validates: Requirements 9.13**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    fake = api(OPENAI_OK)
    entry = entry_path(tmp_path)
    entry.parent.mkdir(parents=True)
    if case == "directory":
        entry.mkdir()  # an entry that cannot be read, or replaced, as a file
    else:
        entry.write_bytes(CORRUPT[case])

    assert llm.get_provider(gemini_config(tmp_path)).generate("sys", "hello") == "ready"
    assert len(fake.requests) == 1
    if case != "directory":
        assert json.loads(entry.read_text(encoding="utf-8")) == {"reply": "ready"}
    assert not list(entry.parent.glob("*.tmp"))


def test_cache_off_disables(api, monkeypatch, tmp_path):
    """Property 20: with AMLCP_LLM_CACHE=off an existing entry is not read and no entry
    is written. The variable is read on every call.

    **Validates: Requirements 9.14**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("AMLCP_LLM_CACHE", "off")
    fake = api(OPENAI_OK)
    entry = entry_path(tmp_path)
    entry.parent.mkdir(parents=True)
    entry.write_text(json.dumps({"reply": "from cache"}), encoding="utf-8")
    provider = llm.get_provider(gemini_config(tmp_path))

    assert provider.generate("sys", "hello") == "ready"
    assert provider.generate("sys", "another prompt") == "ready"
    assert len(fake.requests) == 2
    assert [path.name for path in entry.parent.iterdir()] == [entry.name]
    assert json.loads(entry.read_text(encoding="utf-8")) == {"reply": "from cache"}

    monkeypatch.delenv("AMLCP_LLM_CACHE")
    assert provider.generate("sys", "hello") == "from cache"
    assert len(fake.requests) == 2


def test_mock_never_cached(tmp_path):
    """Property 20: get_provider returns the mock provider bare, and neither it nor a
    mock investigation writes to the cache directory.

    **Validates: Requirements 9.15**
    """
    cache_dir = tmp_path / "cache"
    provider = llm.get_provider({"llm_provider": "mock", "cache_dir": str(cache_dir)})
    assert type(provider) is llm.MockProvider
    assert provider.generate("sys", "hello", max_tokens=10, json_mode=True) == "ready"

    config = {**load_config(), "llm_provider": "mock", "cache_dir": str(cache_dir), "audit_dir": str(tmp_path / "audit")}
    result = investigate("ALT-0001", config, tools=StubTools())
    assert result["validation"]["passed"] is True
    assert not cache_dir.exists()


# ------------------------------------------ JSON mode and reasoning effort (21)


def test_json_mode_adds_response_format(api):
    """Property 21: response_format {"type": "json_object"} is sent exactly when
    json_mode is true; the rest of the request is the same.

    **Validates: Requirements 9.2, 9.17**
    """
    fake = api(OPENAI_OK)
    provider = openai_provider(FakeClock())
    provider.generate("sys", "hello", json_mode=True)
    provider.generate("sys", "hello")
    with_json, without = (request["body"] for request in fake.requests)
    assert with_json["response_format"] == {"type": "json_object"}
    assert "response_format" not in without
    assert {key: value for key, value in with_json.items() if key != "response_format"} == without


@pytest.mark.parametrize("section,sent", [({"reasoning_effort": "none"}, "none"), ({"reasoning_effort": "low"}, "low"),
                                          ({}, None)])
def test_reasoning_effort_only_when_configured(api, monkeypatch, section, sent):
    """Property 21: reasoning_effort is sent exactly when the provider section sets it.

    **Validates: Requirements 9.18**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    fake = api(OPENAI_OK)
    llm.get_provider(gemini_config(**section)).generate("sys", "hello", json_mode=True)
    body = fake.requests[0]["body"]
    assert ("reasoning_effort" in body) is (sent is not None)
    assert body.get("reasoning_effort") == sent


@pytest.mark.parametrize("section,sent", [({"reasoning": {"enabled": False}}, {"enabled": False}), ({}, None)])
def test_reasoning_object_only_when_configured(api, monkeypatch, section, sent):
    """The provider section's `reasoning` object (OpenRouter) is sent as is, and only when set."""
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    fake = api(OPENAI_OK)
    llm.get_provider(gemini_config(**section)).generate("sys", "hello", json_mode=True)
    body = fake.requests[0]["body"]
    assert body.get("reasoning") == sent
    assert "reasoning_effort" not in body


def test_anthropic_and_mock_ignore_json_mode(api):
    """Property 21: AnthropicProvider and MockProvider accept json_mode and ignore it.

    **Validates: Requirements 9.19**
    """
    fake = api(ANTHROPIC_OK)
    provider = anthropic_provider(FakeClock())
    assert provider.generate("sys", "hello", max_tokens=50, json_mode=True) == "ready"
    assert provider.generate("sys", "hello", max_tokens=50) == "ready"
    with_json, without = (request["body"] for request in fake.requests)
    assert with_json == without
    assert with_json["max_tokens"] == 50 and "response_format" not in with_json

    mock = llm.MockProvider(lambda system, user: f"{system}|{user}")
    assert mock.generate("sys", "hi", max_tokens=5, json_mode=True) == "sys|hi"
    assert llm.MockProvider().generate("sys", "hi", json_mode=True) == "ready"


# -------------------------------------------------- no secrets (Property 23)


def test_key_absent_from_cache_and_errors(api, monkeypatch, tmp_path):
    """Property 23: the API key is in no cache file, no provider or wrapper repr, and
    no LLMError message, even when the API echoes the key back in an error body or a
    network error quotes it.

    **Validates: Requirements 9.16, 9.22**
    """
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clock = FakeClock()
    api(OPENAI_OK)
    provider = llm.get_provider(gemini_config(tmp_path), sleep=clock.sleep, monotonic=clock.monotonic)
    provider.generate("sys", "hello")
    files = list((tmp_path / "llm").iterdir())
    assert files and not any(KEY in path.read_text(encoding="utf-8") for path in files)
    for wrapped in (provider, provider.inner, provider.inner.inner):
        assert KEY not in repr(wrapped)

    echo = json.dumps({"error": {"message": f"API key {KEY} not valid"}})
    failures = [
        [http_error(400, body=echo)],  # rejected at once
        [http_error(503, body=echo) for _ in range(3)],  # gave up after 3 attempts
        [urllib.error.URLError(f"proxy refused key {KEY}") for _ in range(3)],
    ]
    for n, outcomes in enumerate(failures):
        api(*outcomes)
        with pytest.raises(llm.LLMError) as caught:
            provider.generate("sys", f"prompt {n}")
        assert KEY not in str(caught.value) and KEY not in repr(caught.value)
        assert "***" in str(caught.value)
    assert not any(KEY in path.read_text(encoding="utf-8") for path in (tmp_path / "llm").iterdir())
