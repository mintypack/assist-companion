import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    config: Path
    data: Path
    characters: Path

    @classmethod
    def from_env(cls) -> "Paths":
        return cls(
            config=Path(os.environ.get("COMPANION_CONFIG", "config.yaml")),
            data=Path(os.environ.get("COMPANION_DATA", "data")),
            characters=Path(os.environ.get("COMPANION_CHARACTERS", "characters")),
        )
