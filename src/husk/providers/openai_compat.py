"""A minimal OpenAI-compatible chat client. See DECISIONS.md #4.

The /v1/chat/completions shape is a de-facto standard (OpenAI, DeepSeek,
Together, Groq, vLLM, Ollama), so one client reaches every provider via env
vars. It also captures usage/timing for measurement and retries transient errors.

    HUSK_BASE_URL   https://api.openai.com/v1 (default) | https://api.deepseek.com/v1
                    | http://localhost:11434/v1  (Ollama: set HUSK_CONTEXT_WINDOW to its num_ctx)
    HUSK_API_KEY    bearer token (blank for local servers)
    HUSK_MODEL      e.g. gpt-4o-mini, deepseek-chat, llama3.1
    HUSK_CONTEXT_WINDOW  token window used for compaction (default 128000)
    HUSK_TIMEOUT    per-request seconds (default 120)
    HUSK_MAX_RETRIES  transient-error retries (default 2)
    HUSK_PARAMS     JSON of extra sampling params, e.g. {"temperature":0,"seed":7}
"""
from __future__ import annotations

import collections
import json
import os
import random
import time

import httpx

_RETRY = {408, 409, 425, 429, 500, 502, 503, 504}
_NET = (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ConnectTimeout, httpx.PoolTimeout)


class OpenAICompatProvider:
    def __init__(self, *, base_url=None, api_key=None, model=None, timeout=None,
                 context_window=None, max_retries=None, params=None):
        self.base_url = (base_url or os.getenv("HUSK_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.getenv("HUSK_API_KEY", "")
        self.model = model or os.getenv("HUSK_MODEL", "gpt-4o-mini")
        self.context_window = context_window or int(os.getenv("HUSK_CONTEXT_WINDOW", "128000"))
        self.max_retries = int(os.getenv("HUSK_MAX_RETRIES", "2")) if max_retries is None else max_retries
        self.params = params if params is not None else json.loads(os.getenv("HUSK_PARAMS") or "{}")
        self.usage: collections.Counter = collections.Counter()  # cumulative, see chat()
        self.last_meta: dict = {}
        self._client = httpx.Client(timeout=timeout or float(os.getenv("HUSK_TIMEOUT", "120")))

    def _post(self, payload: dict, headers: dict) -> httpx.Response:
        """POST with bounded retry on transient errors; honours Retry-After."""
        url = f"{self.base_url}/chat/completions"
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                resp = self._client.post(url, json=payload, headers=headers)
            except _NET:
                if last:
                    raise
                delay = 2 ** attempt + random.random()
            else:
                retryable = resp.status_code in _RETRY and "insufficient_quota" not in resp.text
                if last or not retryable:
                    if resp.is_error:
                        raise httpx.HTTPStatusError(f"HTTP {resp.status_code}: {resp.text[:500]}",
                                                    request=resp.request, response=resp)
                    return resp
                ra = resp.headers.get("retry-after", "")
                delay = float(ra) if ra.replace(".", "", 1).isdigit() else 2 ** attempt + random.random()
            self.usage["retries"] += 1
            time.sleep(min(20.0, delay))
        raise RuntimeError("unreachable")

    def chat(self, messages: list, tools: list | None = None) -> dict:
        """One chat-completion request; returns the assistant message and records usage."""
        payload = {**self.params, "model": self.model, "messages": messages}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        t0 = time.monotonic()
        resp = self._post(payload, headers)
        dt = time.monotonic() - t0
        try:
            data = resp.json()
        except ValueError as e:
            raise RuntimeError(f"provider returned a non-JSON body: {e}") from e
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message")
        if not msg:
            err = data.get("error")
            detail = err.get("message") if isinstance(err, dict) else err
            raise RuntimeError(f"provider returned no choices/message "
                               f"(finish_reason={choice.get('finish_reason')}): {detail or data}")
        u = data.get("usage") or {}
        pd = u.get("prompt_tokens_details") or {}
        self.usage.update(llm_calls=1,
                          prompt_tokens=u.get("prompt_tokens") or 0,
                          completion_tokens=u.get("completion_tokens") or 0,
                          cached_tokens=pd.get("cached_tokens") or u.get("prompt_cache_hit_tokens") or 0,
                          reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
        self.usage["llm_s"] += dt
        self.last_meta = {"finish_reason": choice.get("finish_reason"), "model": data.get("model"), "usage": u}
        # Echo every non-null key back (some thinking models need reasoning_content).
        return {k: v for k, v in msg.items() if v is not None}

    def describe(self) -> dict:
        """Public config for the run manifest; never the api_key."""
        return {"class": type(self).__name__, "base_url": self.base_url, "model": self.model,
                "params": self.params, "context_window": self.context_window, "max_retries": self.max_retries}

    def close(self) -> None:
        self._client.close()
