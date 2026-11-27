import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml

_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_REFERENCE_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")


class MissingSecretError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(f"Secret {name} is not set")
        self.name = name


def _check_name(name: str) -> None:
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid secret name {name!r}: must match [A-Z][A-Z0-9_]*")


class SecretStore:
    def __init__(self, path: Path, environ: Mapping[str, str] | None = None) -> None:
        self._path = path
        self._environ = os.environ if environ is None else environ

    def get(self, name: str) -> str | None:
        value = self._environ.get(name)
        if value is not None:
            return value
        return self._load().get(name)

    def source(self, name: str) -> Literal["env", "file", "none"]:
        if name in self._environ:
            return "env"
        if name in self._load():
            return "file"
        return "none"

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        secrets = self._load()
        secrets[name] = value
        self._write(secrets)

    def delete(self, name: str) -> None:
        _check_name(name)
        secrets = self._load()
        if name in secrets:
            del secrets[name]
            self._write(secrets)

    def file_names(self) -> list[str]:
        return sorted(self._load())

    def resolve(self, value: str) -> str:
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            secret = self.get(name)
            if secret is None:
                raise MissingSecretError(name)
            return secret

        return _REFERENCE_RE.sub(replace, value)

    @staticmethod
    def referenced(value: str) -> list[str]:
        return list(dict.fromkeys(_REFERENCE_RE.findall(value)))

    def _load(self) -> dict[str, str]:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except UnicodeDecodeError:
            raise ValueError(f"{self._path} is not valid UTF-8") from None
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            # The parser message can quote file content, so it is not included
            raise ValueError(f"{self._path} is not valid YAML") from None
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError(f"{self._path} must contain a YAML mapping of names to strings")
        for key, val in data.items():
            if not isinstance(key, str) or not isinstance(val, str):
                raise ValueError(f"{self._path}: value for {key!r} must be a string")
        return data

    def _write(self, secrets: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self._path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                yaml.safe_dump(secrets, handle, default_flow_style=False)
            os.replace(tmp_name, self._path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
