"""Provider tests using httpx's MockTransport -- no network."""
import httpx
import pytest

from husk.providers.openai_compat import OpenAICompatProvider


def _provider(handler, **kw):
    kw.setdefault("max_retries", 0)  # most tests want no retry delay
    p = OpenAICompatProvider(base_url="http://test/v1", api_key="k", model="m", **kw)
    p._client = httpx.Client(transport=httpx.MockTransport(handler))
    return p


def _ok(content="hi", **extra):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content, **extra}}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 3}})


def test_normal_response_returns_message():
    assert _provider(lambda r: _ok("hi")).chat([{"role": "user", "content": "x"}])["content"] == "hi"


def test_null_keys_are_stripped():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": None, "tool_calls": [{"id": "1"}]}}]})
    msg = _provider(handler).chat([{"role": "user", "content": "x"}])
    assert "content" not in msg and msg["tool_calls"] == [{"id": "1"}]


def test_reasoning_content_is_not_stripped():
    msg = _provider(lambda r: _ok("hi", reasoning_content="because")).chat([{"role": "user", "content": "x"}])
    assert msg["reasoning_content"] == "because"


def test_200_with_error_body_raises_clear_error():
    def handler(request):
        return httpx.Response(200, json={"error": {"message": "model is loading"}})
    with pytest.raises(RuntimeError, match="no choices"):
        _provider(handler).chat([{"role": "user", "content": "x"}])


def test_empty_choices_raises():
    with pytest.raises(RuntimeError, match="no choices"):
        _provider(lambda r: httpx.Response(200, json={"choices": []})).chat([{"role": "user", "content": "x"}])


def test_http_500_raises_status_error_with_body():
    def handler(request):
        return httpx.Response(500, json={"error": "boom"})
    with pytest.raises(httpx.HTTPStatusError, match="boom"):
        _provider(handler).chat([{"role": "user", "content": "x"}])


def test_retries_transient_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": "slow down"})
        return _ok("recovered")

    p = _provider(handler, max_retries=2)
    assert p.chat([{"role": "user", "content": "x"}])["content"] == "recovered"
    assert calls["n"] == 2 and p.usage["retries"] == 1


def test_insufficient_quota_is_not_retried():
    def handler(request):
        return httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
    with pytest.raises(httpx.HTTPStatusError):
        _provider(handler, max_retries=3).chat([{"role": "user", "content": "x"}])


def test_params_are_sent_and_cannot_override_model():
    seen = {}

    def handler(request):
        seen.update(__import__("json").loads(request.content))
        return _ok("hi")

    p = _provider(handler, params={"temperature": 0, "seed": 7, "model": "EVIL"})
    p.chat([{"role": "user", "content": "x"}])
    assert seen["temperature"] == 0 and seen["seed"] == 7 and seen["model"] == "m"


def test_usage_accumulates_across_calls():
    p = _provider(lambda r: _ok("hi"))
    p.chat([{"role": "user", "content": "x"}])
    p.chat([{"role": "user", "content": "y"}])
    assert p.usage["prompt_tokens"] == 20 and p.usage["completion_tokens"] == 6 and p.usage["llm_calls"] == 2


def test_describe_has_no_api_key():
    d = _provider(lambda r: _ok()).describe()
    assert "api_key" not in d and d["model"] == "m"
