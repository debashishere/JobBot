"""Tests for EmbeddingProvider and LLMClient protocols, adapters, and factories."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from jobbot.config import EmbeddingProviderConfig, LLMProviderConfig, load_config
from jobbot.providers import (
    AnthropicLLMClient,
    EmbeddingProvider,
    LLMClient,
    OllamaEmbeddingProvider,
    OllamaLLMClient,
    OpenAIEmbeddingProvider,
    OpenAILLMClient,
    ProviderError,
    build_embedding_provider,
    build_llm_client,
)


class _SampleAssessment(BaseModel):
    fit_score: float
    summary: str


async def test_openai_embedding_provider_embeds_single_and_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk-test-123")
    seen_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.example.com/v1/embeddings"
        assert request.headers["authorization"] == "Bearer sk-test-123"
        payload = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(payload)
        if payload["input"] == ["single text"]:
            return httpx.Response(
                200,
                json={"data": [{"index": 0, "embedding": [0.25, 0.75]}]},
            )
        if payload["input"] == ["first", "second"]:
            # Return out-of-order indices to ensure index sorting.
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 1, "embedding": [0.4, 0.6]},
                        {"index": 0, "embedding": [0.1, 0.9]},
                    ]
                },
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    config = EmbeddingProviderConfig(
        provider="openai",
        model="text-embedding-3-small",
        base_url="https://api.example.com/v1",
        api_key_env="TEST_OPENAI_KEY",
        dimensions=2,
        timeout_seconds=15.0,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAIEmbeddingProvider(config, client)
        assert isinstance(provider, EmbeddingProvider)
        assert provider.model_id == "openai:text-embedding-3-small@2"

        single = await provider.embed_text("single text")
        batch = await provider.embed_batch(["first", "second"])
        empty = await provider.embed_batch([])

    assert single == (0.25, 0.75)
    assert batch == [(0.1, 0.9), (0.4, 0.6)]
    assert empty == []
    assert len(seen_payloads) == 2
    assert seen_payloads[0] == {
        "model": "text-embedding-3-small",
        "input": ["single text"],
        "dimensions": 2,
    }


async def test_openai_embedding_provider_raises_on_missing_key_or_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MISSING_OPENAI_KEY", raising=False)
    config = EmbeddingProviderConfig(
        provider="openai",
        model="text-embedding-3-small",
        api_key_env="MISSING_OPENAI_KEY",
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"error": {"message": "upstream failure"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as client:
        with pytest.raises(ProviderError, match="MISSING_OPENAI_KEY"):
            OpenAIEmbeddingProvider(config, client)

        unauth_config = EmbeddingProviderConfig(
            provider="openai",
            model="local-embed",
            base_url="http://localhost:8000/v1",
        )
        provider = OpenAIEmbeddingProvider(unauth_config, client)
        with pytest.raises(ProviderError, match="502"):
            await provider.embed_text("hello")


async def test_ollama_embedding_provider_embeds_single_and_batch_and_validates_count() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "nomic-embed-text"
        if payload["input"] == ["one"]:
            return httpx.Response(200, json={"embeddings": [[0.5, 0.5]]})
        if payload["input"] == ["a", "b"]:
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0], [0.0, 1.0]]})
        if payload["input"] == ["mismatch"]:
            return httpx.Response(200, json={"embeddings": []})
        raise AssertionError(f"Unexpected payload: {payload}")

    config = EmbeddingProviderConfig(provider="ollama", model="nomic-embed-text")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OllamaEmbeddingProvider(config, client)
        assert isinstance(provider, EmbeddingProvider)
        assert provider.model_id == "ollama:nomic-embed-text"

        single = await provider.embed_text("one")
        batch = await provider.embed_batch(["a", "b"])
        with pytest.raises(ProviderError, match="mismatch"):
            await provider.embed_text("mismatch")

    assert single == (0.5, 0.5)
    assert batch == [(1.0, 0.0), (0.0, 1.0)]
    assert seen_urls == [
        "http://localhost:11434/api/embed",
        "http://localhost:11434/api/embed",
        "http://localhost:11434/api/embed",
    ]


async def test_openai_llm_client_generates_validated_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_TEST_KEY", "sk-llm-999")
    captured_requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-llm-999"
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        prompt_text = body["messages"][-1]["content"]
        if prompt_text == "valid":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"fit_score": 0.91, "summary": "Strong match"}\n```'
                            }
                        }
                    ]
                },
            )
        if prompt_text == "invalid_schema":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"fit_score": "not-a-float"}'}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not json at all"}}]},
        )

    config = LLMProviderConfig(
        provider="openai",
        model="gpt-4o-mini",
        api_key_env="OPENAI_TEST_KEY",
        temperature=0.1,
        max_tokens=512,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = OpenAILLMClient(config, client)
        assert isinstance(llm, LLMClient)
        assert llm.model_id == "openai:gpt-4o-mini"

        result = await llm.generate_json(
            "valid",
            _SampleAssessment,
            system_prompt="Return JSON only.",
        )
        with pytest.raises(ProviderError, match="validation"):
            await llm.generate_json("invalid_schema", _SampleAssessment)
        with pytest.raises(ProviderError, match="JSON"):
            await llm.generate_json("not_json", _SampleAssessment)

    assert result == _SampleAssessment(fit_score=0.91, summary="Strong match")
    assert captured_requests[0] == {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": "Return JSON only."},
            {"role": "user", "content": "valid"},
        ],
        "temperature": 0.1,
        "max_tokens": 512,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "_SampleAssessment",
                "schema": _SampleAssessment.model_json_schema(),
            },
        },
    }


async def test_anthropic_llm_client_uses_tool_schema_and_parses_tool_or_text_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_TEST_KEY", "sk-ant-123")
    captured_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        assert request.headers["x-api-key"] == "sk-ant-123"
        assert request.headers["anthropic-version"] == "2023-06-01"
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        user_content = payload["messages"][0]["content"]
        if user_content == "tool_mode":
            return httpx.Response(
                200,
                json={
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "structured_output",
                            "input": {"fit_score": 0.85, "summary": "Good fit"},
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": '{"fit_score": 0.65, "summary": "Fallback text"}'}
                ]
            },
        )

    config = LLMProviderConfig(
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        api_key_env="ANTHROPIC_TEST_KEY",
        temperature=0.2,
        max_tokens=1024,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = AnthropicLLMClient(config, client)
        assert isinstance(llm, LLMClient)
        assert llm.model_id == "anthropic:claude-3-5-sonnet-latest"

        from_tool = await llm.generate_json(
            "tool_mode",
            _SampleAssessment,
            system_prompt="Score candidate",
        )
        from_text = await llm.generate_json("text_mode", _SampleAssessment)

    assert from_tool == _SampleAssessment(fit_score=0.85, summary="Good fit")
    assert from_text == _SampleAssessment(fit_score=0.65, summary="Fallback text")
    assert captured_payloads[0]["system"] == "Score candidate"
    assert captured_payloads[0]["tool_choice"] == {"type": "tool", "name": "structured_output"}
    assert captured_payloads[0]["tools"][0]["input_schema"] == _SampleAssessment.model_json_schema()


async def test_anthropic_llm_client_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config = LLMProviderConfig(provider="anthropic", model="claude-3-5-sonnet-latest")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    ) as client:
        with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
            AnthropicLLMClient(config, client)


async def test_ollama_llm_client_generates_structured_json_with_schema() -> None:
    captured_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://localhost:11434/api/chat"
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": '{"fit_score": 0.78, "summary": "Local match"}',
                }
            },
        )

    config = LLMProviderConfig(
        provider="ollama",
        model="llama3.2",
        temperature=0.0,
        max_tokens=768,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = OllamaLLMClient(config, client)
        assert isinstance(llm, LLMClient)
        assert llm.model_id == "ollama:llama3.2"

        result = await llm.generate_json(
            "Evaluate fit",
            _SampleAssessment,
            system_prompt="Be concise.",
        )

    assert result == _SampleAssessment(fit_score=0.78, summary="Local match")
    assert captured_payloads[0] == {
        "model": "llama3.2",
        "messages": [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Evaluate fit"},
        ],
        "stream": False,
        "format": _SampleAssessment.model_json_schema(),
        "options": {"temperature": 0.0, "num_predict": 768},
    }


async def test_factory_builders_construct_per_stage_providers_from_jobbot_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-factory")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-factory")

    example_config = load_config(Path("jobbot.config.example.json"))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    ) as client:
        embedding = build_embedding_provider(example_config.providers.embedding, client)
        matching_llm = build_llm_client(example_config.providers.matching, client)
        tailoring_llm = build_llm_client(example_config.providers.tailoring, client)

        assert isinstance(embedding, OllamaEmbeddingProvider)
        assert isinstance(matching_llm, OpenAILLMClient)
        assert isinstance(tailoring_llm, AnthropicLLMClient)

        openai_embed = build_embedding_provider(
            EmbeddingProviderConfig(provider="openai", model="text-embedding-3-small"),
            client,
        )
        ollama_llm = build_llm_client(
            LLMProviderConfig(provider="ollama", model="llama3.2"),
            client,
        )
        assert isinstance(openai_embed, OpenAIEmbeddingProvider)
        assert isinstance(ollama_llm, OllamaLLMClient)

        with pytest.raises(ProviderError, match="Unsupported embedding provider"):
            build_embedding_provider(SimpleNamespace(provider="unknown"), client)  # type: ignore[arg-type]

        with pytest.raises(ProviderError, match="Unsupported LLM provider"):
            build_llm_client(SimpleNamespace(provider="unknown"), client)  # type: ignore[arg-type]


async def test_openai_llm_client_preserves_http_error_body_and_retries_transient_429_5xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jobbot.providers as providers_mod

    monkeypatch.setenv("OPENAI_TEST_KEY", "sk-retry")
    monkeypatch.setattr(providers_mod, "_RETRY_BASE_DELAY_SECONDS", 0.0, raising=False)

    attempts = 0

    def retry_then_ok(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        if attempts == 2:
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"fit_score": 0.88, "summary": "Retried OK"}'}}
                ]
            },
        )

    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "invalid schema parameter"}})

    config = LLMProviderConfig(
        provider="openai",
        model="gpt-4o-mini",
        api_key_env="OPENAI_TEST_KEY",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(retry_then_ok)) as client:
        llm = OpenAILLMClient(config, client)
        result = await llm.generate_json("hello", _SampleAssessment)

    assert attempts == 3
    assert result == _SampleAssessment(fit_score=0.88, summary="Retried OK")

    bad_attempts = 0

    def counting_bad_request(request: httpx.Request) -> httpx.Response:
        nonlocal bad_attempts
        bad_attempts += 1
        return bad_request_handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(counting_bad_request)) as client:
        llm = OpenAILLMClient(config, client)
        with pytest.raises(ProviderError, match="invalid schema parameter"):
            await llm.generate_json("hello", _SampleAssessment)

    assert bad_attempts == 1
