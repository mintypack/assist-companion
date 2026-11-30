import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_STAGE = Path(__file__).parents[3] / "avatar" / "dist"


@dataclass(frozen=True)
class Paths:
    config: Path
    data: Path
    characters: Path
    stage: Path = DEFAULT_STAGE

    @classmethod
    def from_env(cls) -> "Paths":
        return cls(
            config=Path(os.environ.get("COMPANION_CONFIG", "config.yaml")),
            data=Path(os.environ.get("COMPANION_DATA", "data")),
            characters=Path(os.environ.get("COMPANION_CHARACTERS", "characters")),
            stage=Path(os.environ.get("COMPANION_STAGE", str(DEFAULT_STAGE))),
        )
