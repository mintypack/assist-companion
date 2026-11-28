import stat
from pathlib import Path

import pytest

from companion.secret_store import MissingSecretError, SecretStore


def test_env_overrides_file(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "secrets.yaml", environ={"HA_TOKEN": "from-env"})
    store.set("HA_TOKEN", "from-file")
    assert store.get("HA_TOKEN") == "from-env"
    assert store.source("HA_TOKEN") == "env"


def test_set_writes_private_file(tmp_path: Path) -> None:
    path = tmp_path / "secrets.yaml"
    SecretStore(path, environ={}).set("API_KEY", "abc")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert SecretStore(path, environ={}).get("API_KEY") == "abc"


def test_resolve_replaces_references(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "s.yaml", environ={"TOKEN": "t1"})
    assert store.resolve("Bearer ${TOKEN}") == "Bearer t1"


def test_resolve_missing_raises(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "s.yaml", environ={})
    with pytest.raises(MissingSecretError) as err:
        store.resolve("${NOPE}")
    assert err.value.name == "NOPE"


def test_rejects_bad_name(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "s.yaml", environ={})
    with pytest.raises(ValueError):
        store.set("bad-name", "x")
    with pytest.raises(ValueError):
        store.delete("bad-name")


def test_referenced_names() -> None:
    assert SecretStore.referenced("${A} and ${B_2} and ${A}") == ["A", "B_2"]


def test_missing_file_is_empty(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "none.yaml", environ={})
    assert store.file_names() == [] and store.source("X") == "none"


def test_delete_and_file_names(tmp_path: Path) -> None:
    store = SecretStore(tmp_path / "s.yaml", environ={})
    store.set("B", "2")
    store.set("A", "1")
    assert store.file_names() == ["A", "B"]
    store.delete("A")
    store.delete("MISSING")
    assert store.file_names() == ["B"]
    assert store.source("B") == "file"


def test_invalid_file_content_raises(tmp_path: Path) -> None:
    path = tmp_path / "s.yaml"
    path.write_text("- a\n- b\n")
    with pytest.raises(ValueError, match="mapping"):
        SecretStore(path, environ={}).file_names()
    path.write_text("A: 1\n")
    with pytest.raises(ValueError, match="string"):
        SecretStore(path, environ={}).get("A")


def test_reads_fresh_on_each_call(tmp_path: Path) -> None:
    path = tmp_path / "s.yaml"
    store = SecretStore(path, environ={})
    store.set("A", "1")
    path.write_text("A: '2'\n")
    assert store.get("A") == "2"


def test_malformed_file_is_value_error_without_values(tmp_path: Path) -> None:
    path = tmp_path / "secrets.yaml"
    path.write_text("A: 'hunter2\nB: [x\n")
    with pytest.raises(ValueError, match=r"secrets\.yaml") as excinfo:
        SecretStore(path, environ={}).get("A")
    assert "hunter2" not in str(excinfo.value)
    path.write_bytes(b"A: \xff\n")
    with pytest.raises(ValueError, match=r"secrets\.yaml"):
        SecretStore(path, environ={}).get("A")


def test_deeply_nested_secrets_file_is_value_error(tmp_path):
    path = tmp_path / "secrets.yaml"
    path.write_text("a: " + "[" * 5000 + "]" * 5000)
    with pytest.raises(ValueError, match="not valid YAML"):
        SecretStore(path, environ={}).get("A")
