"""HTTP providers using only urllib.  API keys are read from environment variables."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .base import AIProvider, AIProviderError, NullProvider

DEFAULT_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "custom": "",
}
DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "deepseek": "deepseek-chat",
    "anthropic": "claude-3-5-sonnet-latest",
    "gemini": "gemini-1.5-flash",
}
KEY_ENV = {
    "openai": ["EBS_AI_API_KEY", "OPENAI_API_KEY"],
    "deepseek": ["EBS_AI_API_KEY", "DEEPSEEK_API_KEY"],
    "custom": ["EBS_AI_API_KEY"],
    "anthropic": ["EBS_AI_API_KEY", "ANTHROPIC_API_KEY"],
    "gemini": ["EBS_AI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"],
}


def _key(provider: str) -> str:
    for name in KEY_ENV.get(provider, ["EBS_AI_API_KEY"]):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return ""


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise AIProviderError(f"HTTP {exc.code}: {detail}") from exc
    except Exception as exc:  # network / decoding
        raise AIProviderError(f"Request failed: {exc}") from exc


class _HttpProvider(AIProvider):
    def __init__(self, config: Optional[Dict[str, Any]] = None, provider_key: Optional[str] = None):
        super().__init__(config)
        ai_cfg = (config or {}).get("ai", config or {})
        self.provider_key = provider_key or self.name
        self.api_key = _key(self.provider_key)
        self.base_url = (ai_cfg.get("base_url") or DEFAULT_ENDPOINTS.get(self.provider_key, "")).rstrip("/")
        self.model = ai_cfg.get("model") or DEFAULT_MODELS.get(self.provider_key, "")
        self.timeout = int(ai_cfg.get("timeout_seconds", 45))

    def is_available(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)


class OpenAICompatibleProvider(_HttpProvider):
    """Also covers DeepSeek and any OpenAI-compatible endpoint."""

    def __init__(self, config=None, provider_key="openai", name="openai"):
        super().__init__(config, provider_key)
        self.name = name

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        if not self.is_available():
            raise AIProviderError("Provider not configured (missing API key, model or base URL).")
        url = self.base_url + "/chat/completions"
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        data = _post_json(url, headers, payload, self.timeout)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AIProviderError("Unexpected OpenAI-compatible response shape.") from exc


class AnthropicProvider(_HttpProvider):
    name = "anthropic"

    def __init__(self, config=None):
        super().__init__(config, "anthropic")
        self.base_url = ((config or {}).get("ai", {}).get("base_url") or "https://api.anthropic.com/v1").rstrip("/")

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        if not self.is_available():
            raise AIProviderError("Provider not configured (missing ANTHROPIC_API_KEY or EBS_AI_API_KEY).")
        url = self.base_url + "/messages"
        payload = {
            "model": self.model,
            "max_tokens": 1800,
            "temperature": 0,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        data = _post_json(url, headers, payload, self.timeout)
        try:
            parts = data.get("content", [])
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except Exception as exc:
            raise AIProviderError("Unexpected Anthropic response shape.") from exc


class GeminiProvider(_HttpProvider):
    name = "gemini"

    def __init__(self, config=None):
        super().__init__(config, "gemini")
        ai_cfg = (config or {}).get("ai", {})
        self.base_url = (ai_cfg.get("base_url") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        self.model = ai_cfg.get("model") or DEFAULT_MODELS["gemini"]

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        if not self.is_available():
            raise AIProviderError("Provider not configured (missing GEMINI_API_KEY/GOOGLE_API_KEY or EBS_AI_API_KEY).")
        url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 1800},
        }
        # redact=True prevents the key-bearing URL from reaching logs; only used by run_command
        data = _post_json(url, {"Content-Type": "application/json"}, payload, self.timeout)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except (KeyError, IndexError, TypeError) as exc:
            raise AIProviderError("Unexpected Gemini response shape.") from exc


class CustomProvider(OpenAICompatibleProvider):
    def __init__(self, config=None):
        ai_cfg = (config or {}).get("ai", {})
        super().__init__(config, "custom", name="custom")
        self.base_url = (os.environ.get("EBS_AI_BASE_URL") or ai_cfg.get("base_url") or "").rstrip("/")

    def is_available(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)


def create_provider(cfg: Dict[str, Any], provider_name: Optional[str] = None) -> AIProvider:
    ai_cfg = cfg.get("ai", {})
    enabled = bool(ai_cfg.get("enabled", False))
    name = (provider_name or ai_cfg.get("provider") or "none").strip().lower()
    if name in ("", "none", "off", "disabled") or (not enabled and provider_name is None):
        return NullProvider(cfg)
    if name == "deepseek":
        return OpenAICompatibleProvider(cfg, "deepseek", name="deepseek")
    if name in ("openai", "gpt"):
        return OpenAICompatibleProvider(cfg, "openai", name="openai")
    if name in ("custom", "openai-compatible", "compatible"):
        return CustomProvider(cfg)
    if name in ("anthropic", "claude"):
        return AnthropicProvider(cfg)
    if name in ("gemini", "google"):
        return GeminiProvider(cfg)
    return NullProvider(cfg)


def redact_secrets(text: str) -> str:
    out = text or ""
    for env_name in ("EBS_AI_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "")
        if val and len(val) > 4:
            out = out.replace(val, "***")
    return out
