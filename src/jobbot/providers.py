"""Async EmbeddingProvider and LLMClient protocols with httpx provider adapters."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Sequence
from typing import Any, Protocol, TypeVar, runtime_checkable

import httpx
from pydantic import BaseModel, ValidationError

from jobbot.config import EmbeddingProviderConfig, LLMProviderConfig

TModel = TypeVar("TModel", bound=BaseModel)

_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1"
_DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
_ANTHROPIC_API_VERSION = "2023-06-01"
_ANTHROPIC_TOOL_NAME = "structured_output"
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)
_RETRY_BASE_DELAY_SECONDS = 0.5
_MAX_TRANSIENT_RETRIES = 2
_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    """Raised when a model provider is misconfigured, unreachable, or returns invalid data."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol for async single and batch text embedding providers."""

    @property
    def model_id(self) -> str:
        """Canonical identifier for the active embedding provider, model, and dimensions."""

    async def embed_text(self, text: str) -> tuple[float, ...]:
        """Embed a single text string into a float vector."""

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        """Embed multiple text strings into vectors preserving input order."""


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for async structured JSON generation backed by an LLM."""

    @property
    def model_id(self) -> str:
        """Canonical identifier for the active LLM provider and model."""

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        """Generate a JSON response validated against response_model."""


def _embedding_model_id(config: EmbeddingProviderConfig) -> str:
    base = f"{config.provider}:{config.model}"
    return f"{base}@{config.dimensions}" if config.dimensions is not None else base


def _resolve_api_key(api_key_env: str | None, *, required: bool = False, default_env: str | None = None) -> str | None:
    env_name = api_key_env or default_env
    if env_name is None:
        return None
    value = os.environ.get(env_name, "").strip()
    if not value:
        if required or api_key_env is not None:
            raise ProviderError(f"Missing required API key environment variable: {env_name}")
        return None
    return value


def _to_vector(raw_vector: Any) -> tuple[float, ...]:
    if not isinstance(raw_vector, list) or not raw_vector:
        raise ProviderError("Provider returned an empty or non-list embedding vector")
    try:
        return tuple(float(x) for x in raw_vector)
    except (TypeError, ValueError) as exc:
        raise ProviderError(f"Provider returned non-numeric embedding entries: {exc}") from exc


def _format_http_status_error(exc: httpx.HTTPStatusError, provider_label: str) -> ProviderError:
    status_code = exc.response.status_code
    body_text = exc.response.text.strip()
    if body_text:
        preview = body_text[:500]
        return ProviderError(f"{provider_label} request failed (HTTP {status_code}): {preview}")
    return ProviderError(f"{provider_label} request failed (HTTP {status_code}): {exc}")


async def _post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    provider_label: str,
) -> Any:
    for attempt in range(_MAX_TRANSIENT_RETRIES + 1):
        try:
            response = await client.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code in _RETRYABLE_STATUS_CODES and attempt < _MAX_TRANSIENT_RETRIES:
                retry_after = exc.response.headers.get("retry-after")
                delay = _RETRY_BASE_DELAY_SECONDS * (2**attempt)
                if retry_after is not None:
                    try:
                        delay = min(max(float(retry_after), 0.0), 10.0)
                    except ValueError:
                        pass
                logger.warning(
                    "%s transient HTTP %s (attempt %d/%d); retrying in %.2fs",
                    provider_label,
                    status_code,
                    attempt + 1,
                    _MAX_TRANSIENT_RETRIES + 1,
                    delay,
                )
                if delay > 0:
                    await asyncio.sleep(delay)
                continue
            err = _format_http_status_error(exc, provider_label)
            logger.error("%s", err)
            raise err from exc
        except httpx.HTTPError as exc:
            if attempt < _MAX_TRANSIENT_RETRIES:
                delay = _RETRY_BASE_DELAY_SECONDS * (2**attempt)
                logger.warning(
                    "%s transport error (%s, attempt %d/%d); retrying in %.2fs",
                    provider_label,
                    type(exc).__name__,
                    attempt + 1,
                    _MAX_TRANSIENT_RETRIES + 1,
                    delay,
                )
                if delay > 0:
                    await asyncio.sleep(delay)
                continue
            err = ProviderError(f"{provider_label} request failed: {exc}")
            logger.error("%s", err, exc_info=True)
            raise err from exc
        except ValueError as exc:
            err = ProviderError(f"{provider_label} response was not valid JSON: {exc}")
            logger.error("%s", err)
            raise err from exc
    raise ProviderError(f"{provider_label} request failed after retries")


class OpenAIEmbeddingProvider:
    """Async EmbeddingProvider adapter for OpenAI and OpenAI-compatible endpoints."""

    def __init__(self, config: EmbeddingProviderConfig, client: httpx.AsyncClient) -> None:
        if config.provider != "openai":
            raise ProviderError(f"Expected provider='openai', got {config.provider!r}")
        self._config = config
        self._client = client
        self._base_url = (config.base_url or _DEFAULT_OPENAI_BASE_URL).rstrip("/")
        self._api_key = _resolve_api_key(config.api_key_env)
        self._model_id = _embedding_model_id(config)

    @property
    def model_id(self) -> str:
        return self._model_id

    async def embed_text(self, text: str) -> tuple[float, ...]:
        vectors = await self.embed_batch([text])
        return vectors[0]

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        items = list(texts)
        if not items:
            return []

        payload: dict[str, Any] = {
            "model": self._config.model,
            "input": items,
        }
        if self._config.dimensions is not None:
            payload["dimensions"] = self._config.dimensions

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"

        body = await _post_json(
            self._client,
            f"{self._base_url}/embeddings",
            payload=payload,
            headers=headers,
            timeout=self._config.timeout_seconds,
            provider_label="OpenAI embedding",
        )

        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != len(items):
            raise ProviderError(
                f"OpenAI embedding response length mismatch: expected {len(items)}"
            )

        indexed_vectors: dict[int, tuple[float, ...]] = {}
        for entry in data:
            if not isinstance(entry, dict) or not isinstance(entry.get("index"), int):
                raise ProviderError("OpenAI embedding entry missing integer 'index'")
            indexed_vectors[entry["index"]] = _to_vector(entry.get("embedding"))

        if len(indexed_vectors) != len(items) or any(idx not in indexed_vectors for idx in range(len(items))):
            raise ProviderError("OpenAI embedding response indices are incomplete")

        return [indexed_vectors[idx] for idx in range(len(items))]


class OllamaEmbeddingProvider:
    """Async EmbeddingProvider adapter for local Ollama /api/embed endpoints."""

    def __init__(self, config: EmbeddingProviderConfig, client: httpx.AsyncClient) -> None:
        if config.provider != "ollama":
            raise ProviderError(f"Expected provider='ollama', got {config.provider!r}")
        self._config = config
        self._client = client
        self._base_url = (config.base_url or _DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        self._model_id = _embedding_model_id(config)

    @property
    def model_id(self) -> str:
        return self._model_id

    async def embed_text(self, text: str) -> tuple[float, ...]:
        vectors = await self.embed_batch([text])
        return vectors[0]

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        items = list(texts)
        if not items:
            return []

        body = await _post_json(
            self._client,
            f"{self._base_url}/api/embed",
            payload={"model": self._config.model, "input": items},
            headers={"Content-Type": "application/json"},
            timeout=self._config.timeout_seconds,
            provider_label="Ollama embedding",
        )
        embeddings = body.get("embeddings") if isinstance(body, dict) else None
        if not isinstance(embeddings, list) or len(embeddings) != len(items):
            raise ProviderError(
                f"Ollama embedding response length mismatch: expected {len(items)}"
            )
        return [_to_vector(raw) for raw in embeddings]


def _validate_response_model(payload: Any, response_model: type[TModel], provider_label: str) -> TModel:
    try:
        return response_model.model_validate(payload)
    except ValidationError as exc:
        raise ProviderError(
            f"{provider_label} output failed schema validation for {response_model.__name__}: {exc}"
        ) from exc


def _parse_json_text(raw_text: str, response_model: type[TModel], provider_label: str) -> TModel:
    cleaned = raw_text.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match is not None:
        cleaned = fence_match.group(1).strip()
    try:
        decoded = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"{provider_label} returned invalid JSON: {exc}") from exc
    return _validate_response_model(decoded, response_model, provider_label)


def _build_chat_messages(prompt: str, system_prompt: str | None) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if system_prompt is not None and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    return messages


class OpenAILLMClient:
    """Async LLMClient adapter for OpenAI and OpenAI-compatible chat completions."""

    def __init__(self, config: LLMProviderConfig, client: httpx.AsyncClient) -> None:
        if config.provider != "openai":
            raise ProviderError(f"Expected provider='openai', got {config.provider!r}")
        self._config = config
        self._client = client
        self._base_url = (config.base_url or _DEFAULT_OPENAI_BASE_URL).rstrip("/")
        self._api_key = _resolve_api_key(config.api_key_env)
        self._model_id = f"{config.provider}:{config.model}"

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"

        payload = {
            "model": self._config.model,
            "messages": _build_chat_messages(prompt, system_prompt),
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "schema": response_model.model_json_schema(),
                },
            },
        }
        body = await _post_json(
            self._client,
            f"{self._base_url}/chat/completions",
            payload=payload,
            headers=headers,
            timeout=self._config.timeout_seconds,
            provider_label="OpenAI LLM",
        )

        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ProviderError("OpenAI LLM response missing choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("OpenAI LLM response missing message content")
        return _parse_json_text(content, response_model, "OpenAI LLM")


class AnthropicLLMClient:
    """Async LLMClient adapter for Anthropic /v1/messages with tool-use JSON enforcement."""

    def __init__(self, config: LLMProviderConfig, client: httpx.AsyncClient) -> None:
        if config.provider != "anthropic":
            raise ProviderError(f"Expected provider='anthropic', got {config.provider!r}")
        self._config = config
        self._client = client
        self._base_url = (config.base_url or _DEFAULT_ANTHROPIC_BASE_URL).rstrip("/")
        api_key = _resolve_api_key(config.api_key_env, required=True, default_env="ANTHROPIC_API_KEY")
        assert api_key is not None
        self._api_key = api_key
        self._model_id = f"{config.provider}:{config.model}"

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": _ANTHROPIC_API_VERSION,
        }
        payload: dict[str, Any] = {
            "model": self._config.model,
            "max_tokens": self._config.max_tokens,
            "temperature": self._config.temperature,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [
                {
                    "name": _ANTHROPIC_TOOL_NAME,
                    "description": f"Return structured JSON matching {response_model.__name__}.",
                    "input_schema": response_model.model_json_schema(),
                }
            ],
            "tool_choice": {"type": "tool", "name": _ANTHROPIC_TOOL_NAME},
        }
        if system_prompt is not None and system_prompt.strip():
            payload["system"] = system_prompt

        body = await _post_json(
            self._client,
            f"{self._base_url}/messages",
            payload=payload,
            headers=headers,
            timeout=self._config.timeout_seconds,
            provider_label="Anthropic LLM",
        )

        blocks = body.get("content") if isinstance(body, dict) else None
        if not isinstance(blocks, list) or not blocks:
            raise ProviderError("Anthropic LLM response missing content blocks")

        for block in blocks:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("name") == _ANTHROPIC_TOOL_NAME
                and "input" in block
            ):
                return _validate_response_model(block["input"], response_model, "Anthropic LLM")

        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    return _parse_json_text(text, response_model, "Anthropic LLM")

        raise ProviderError("Anthropic LLM response contained neither structured tool_use nor JSON text")


class OllamaLLMClient:
    """Async LLMClient adapter for local Ollama /api/chat with JSON schema format."""

    def __init__(self, config: LLMProviderConfig, client: httpx.AsyncClient) -> None:
        if config.provider != "ollama":
            raise ProviderError(f"Expected provider='ollama', got {config.provider!r}")
        self._config = config
        self._client = client
        self._base_url = (config.base_url or _DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        self._model_id = f"{config.provider}:{config.model}"

    @property
    def model_id(self) -> str:
        return self._model_id

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        payload = {
            "model": self._config.model,
            "messages": _build_chat_messages(prompt, system_prompt),
            "stream": False,
            "format": response_model.model_json_schema(),
            "options": {
                "temperature": self._config.temperature,
                "num_predict": self._config.max_tokens,
            },
        }
        body = await _post_json(
            self._client,
            f"{self._base_url}/api/chat",
            payload=payload,
            headers={"Content-Type": "application/json"},
            timeout=self._config.timeout_seconds,
            provider_label="Ollama LLM",
        )
        message = body.get("message") if isinstance(body, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("Ollama LLM response missing message content")
        return _parse_json_text(content, response_model, "Ollama LLM")


_EMBEDDING_BUILDERS: dict[str, type[OpenAIEmbeddingProvider] | type[OllamaEmbeddingProvider]] = {
    "openai": OpenAIEmbeddingProvider,
    "ollama": OllamaEmbeddingProvider,
}

_LLM_BUILDERS: dict[str, type[OpenAILLMClient] | type[AnthropicLLMClient] | type[OllamaLLMClient]] = {
    "openai": OpenAILLMClient,
    "anthropic": AnthropicLLMClient,
    "ollama": OllamaLLMClient,
}


def build_embedding_provider(
    config: EmbeddingProviderConfig,
    client: httpx.AsyncClient,
) -> EmbeddingProvider:
    """Instantiate the configured EmbeddingProvider adapter."""
    builder = _EMBEDDING_BUILDERS.get(config.provider)
    if builder is None:
        raise ProviderError(f"Unsupported embedding provider: {config.provider!r}")
    return builder(config, client)


def build_llm_client(
    config: LLMProviderConfig,
    client: httpx.AsyncClient,
) -> LLMClient:
    """Instantiate the configured LLMClient adapter."""
    builder = _LLM_BUILDERS.get(config.provider)
    if builder is None:
        raise ProviderError(f"Unsupported LLM provider: {config.provider!r}")
    return builder(config, client)
