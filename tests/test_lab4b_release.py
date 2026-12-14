"""Релиз-конфигурация: провайдер модели, stub без сети и отсутствие секретов."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from school_lab.ai import HttpModelAdapter, InvalidModelResponse, LocalModelStub, ModelUnavailable
from school_lab.application import build_model_adapter, build_registry
from school_lab.config import ModelProvider, Settings


def test_default_provider_is_stub() -> None:
    settings = Settings.from_env({})

    assert settings.model_provider is ModelProvider.STUB
    assert isinstance(build_model_adapter(settings), LocalModelStub)


def test_http_provider_from_settings() -> None:
    settings = Settings.from_env(
        {
            "SCHOOL_LAB_MODEL_PROVIDER": "http",
            "SCHOOL_LAB_MODEL_URL": "http://provider.invalid/v1/chat/completions",
            "SCHOOL_LAB_MODEL_NAME": "test-model",
            "SCHOOL_LAB_MODEL_API_KEY_ENV": "PROVIDER_KEY",
        }
    )

    adapter = build_model_adapter(settings)

    assert settings.model_provider is ModelProvider.HTTP
    assert isinstance(adapter, HttpModelAdapter)


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(ValueError, match="провайдер"):
        Settings.from_env({"SCHOOL_LAB_MODEL_PROVIDER": "cloud"})


def test_provenance_never_contains_key_value() -> None:
    settings = Settings.from_env(
        {"SCHOOL_LAB_MODEL_PROVIDER": "http", "SCHOOL_LAB_MODEL_API_KEY_ENV": "PROVIDER_KEY"}
    )

    payload = settings.provenance()

    assert payload["model_api_key_env"] == "PROVIDER_KEY"
    assert "PROVIDER_KEY" not in json.dumps(payload).replace("PROVIDER_KEY", "", 1)


def test_stub_registry_works_without_network(monkeypatch) -> None:
    import urllib.request

    def forbidden(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("stub не должен ходить в сеть")

    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    registry = build_registry(settings=Settings.from_env({}))
    analyzer = registry.create("stub-feedback")

    assert analyzer.analyzer_id == "stub-feedback"


@contextmanager
def _response(payload: object, status: int = 200) -> Iterator[object]:
    class _R:
        def read(self, size: int = -1) -> bytes:
            body = json.dumps(payload).encode("utf-8")
            return body if size < 0 else body[:size]

        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_exc):  # type: ignore[no-untyped-def]
            return False

    yield _R()


def test_http_adapter_parses_openai_envelope() -> None:
    content = json.dumps({"schema_version": 1, "explanation": "ok", "review_required": False})

    def opener(request, timeout):  # type: ignore[no-untyped-def]
        return _response({"choices": [{"message": {"content": content}}]})

    adapter = HttpModelAdapter("http://local", opener=opener)

    assert adapter.generate({"x": 1}) == {
        "schema_version": 1,
        "explanation": "ok",
        "review_required": False,
    }


def test_http_adapter_reports_unavailable() -> None:
    def opener(request, timeout):  # type: ignore[no-untyped-def]
        raise OSError("no route")

    adapter = HttpModelAdapter("http://local", opener=opener)

    with pytest.raises(ModelUnavailable):
        adapter.generate({})


def test_http_adapter_rejects_broken_envelope() -> None:
    def opener(request, timeout):  # type: ignore[no-untyped-def]
        return _response({"unexpected": True})

    adapter = HttpModelAdapter("http://local", opener=opener)

    with pytest.raises(InvalidModelResponse):
        adapter.generate({})
