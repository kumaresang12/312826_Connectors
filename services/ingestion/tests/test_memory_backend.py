"""Backend selection tests (``ingestion.memory_backend``).

The sink is a deployment choice, so the thing worth pinning down is that
the *selection* is honest: the default stays hermetic, a name we don't
know fails loudly instead of quietly writing nowhere, and the boot log
never prints a credential.
"""

from __future__ import annotations

import pytest
from ingestion.cognee_memory import CogneeEnterpriseMemory
from ingestion.memory import InMemoryEnterpriseMemory
from ingestion.memory_backend import backend_name, build_memory, describe_backend

_ENV = (
    "CF_INGEST_MEMORY_BACKEND",
    "CF_INGEST_COGNEE_URL",
    "CF_INGEST_COGNEE_API_KEY",
    "CF_INGEST_COGNEE_EMAIL",
    "CF_INGEST_COGNEE_PASSWORD",
    "CF_INGEST_COGNEE_COGNIFY",
    "CF_INGEST_COGNEE_TIMEOUT_S",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_default_backend_is_in_memory() -> None:
    # The hermetic default is load-bearing: the test suites and a
    # credential-free boot must not need an external service or an LLM key.
    assert backend_name() == "inmemory"
    assert isinstance(build_memory(), InMemoryEnterpriseMemory)


def test_explicit_inmemory_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "inmemory")
    assert isinstance(build_memory(), InMemoryEnterpriseMemory)


def test_backend_name_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "CogNee")
    assert backend_name() == "cognee"
    assert isinstance(build_memory(), CogneeEnterpriseMemory)


def test_unknown_backend_refuses_to_build(monkeypatch: pytest.MonkeyPatch) -> None:
    # Not a fallback to in-memory: a typo that degrades silently is
    # indistinguishable from "the external service isn't receiving data".
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "congee")
    with pytest.raises(ValueError, match="unknown CF_INGEST_MEMORY_BACKEND") as exc:
        build_memory()
    assert "cognee" in str(exc.value)
    assert "inmemory" in str(exc.value)


def test_cognee_reads_url_and_cognify_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "cognee")
    monkeypatch.setenv("CF_INGEST_COGNEE_URL", "http://memory.internal:9000/")
    monkeypatch.setenv("CF_INGEST_COGNEE_COGNIFY", "false")
    mem = build_memory()
    assert isinstance(mem, CogneeEnterpriseMemory)
    assert mem._base_url == "http://memory.internal:9000"
    assert mem._cognify is False


def test_cognee_defaults_to_single_user_login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "cognee")
    mem = build_memory()
    assert isinstance(mem, CogneeEnterpriseMemory)
    assert mem._email == "default_user@example.com"
    assert mem._password == "default_password"
    assert mem._api_key is None


def test_api_key_suppresses_login_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two auth paths must not both be live: sending a password we were not
    # asked to use is a credential leak, not a fallback.
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "cognee")
    monkeypatch.setenv("CF_INGEST_COGNEE_API_KEY", "ck_secret")
    monkeypatch.setenv("CF_INGEST_COGNEE_PASSWORD", "hunter2")
    mem = build_memory()
    assert isinstance(mem, CogneeEnterpriseMemory)
    assert mem._api_key == "ck_secret"
    assert mem._email is None
    assert mem._password is None


def test_bad_timeout_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "cognee")
    monkeypatch.setenv("CF_INGEST_COGNEE_TIMEOUT_S", "soon")
    mem = build_memory()
    assert isinstance(mem, CogneeEnterpriseMemory)
    assert mem._timeout == 120.0


def test_describe_backend_never_prints_a_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CF_INGEST_MEMORY_BACKEND", "cognee")
    monkeypatch.setenv("CF_INGEST_COGNEE_API_KEY", "ck_secret")
    monkeypatch.setenv("CF_INGEST_COGNEE_PASSWORD", "hunter2")
    described = describe_backend()
    assert "ck_secret" not in described
    assert "hunter2" not in described
    assert "auth=api-key" in described


def test_describe_backend_inmemory() -> None:
    assert describe_backend() == "inmemory"
