import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

ToolHandler = Callable[[dict[str, Any]], Awaitable[str]]

NAME_WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
TEXT_WORD = re.compile(r"[a-z0-9]+")
SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
INDEX_DESCRIPTION_MAX = 100
NAME_SCORE = 3
DESCRIPTION_SCORE = 1


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    source: str


def name_tokens(name: str) -> set[str]:
    return {word.lower() for word in NAME_WORD.findall(name)}


def text_tokens(text: str) -> set[str]:
    return set(TEXT_WORD.findall(text.lower()))


def first_sentence(text: str) -> str:
    text = " ".join(text.split())
    match = SENTENCE_END.search(text)
    if match:
        text = text[: match.start() + 1]
    return text[:INDEX_DESCRIPTION_MAX]


def deferred_index(specs: list[ToolSpec]) -> str:
    lines = []
    for spec in specs:
        summary = first_sentence(spec.description)
        lines.append(f"- {spec.name}: {summary}" if summary else f"- {spec.name}")
    return "\n".join(lines)


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec], loaded: set[str]) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._loaded: list[str] = []
        self._used: set[str] = set()
        for spec in specs:
            self.register(spec, loaded=spec.name in loaded)

    def register(self, spec: ToolSpec, loaded: bool) -> None:
        if spec.name in self._specs:
            raise ValueError(f"tool already registered: {spec.name}")
        self._specs[spec.name] = spec
        if loaded:
            self._loaded.append(spec.name)

    def loaded_specs(self) -> list[ToolSpec]:
        return [self._specs[name] for name in self._loaded]

    def deferred_specs(self) -> list[ToolSpec]:
        loaded = set(self._loaded)
        return [spec for name, spec in self._specs.items() if name not in loaded]

    def openai_tools(self, hidden: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self.loaded_specs()
            if spec.name not in hidden
        ]

    def search(self, query: str, limit: int = 5) -> list[ToolSpec]:
        query_words = text_tokens(query)
        scored: list[tuple[int, ToolSpec]] = []
        for spec in self.deferred_specs():
            score = NAME_SCORE * len(query_words & name_tokens(spec.name))
            score += DESCRIPTION_SCORE * len(query_words & text_tokens(spec.description))
            if score > 0:
                scored.append((score, spec))
        scored.sort(key=lambda item: -item[0])
        return [spec for _, spec in scored[:limit]]

    def load(self, names: list[str]) -> list[str]:
        newly_loaded = []
        for name in names:
            if name in self._specs and name not in self._loaded:
                self._loaded.append(name)
                newly_loaded.append(name)
        return newly_loaded

    async def call(self, name: str, arguments_json: str) -> str:
        raw = arguments_json.strip() or "{}"
        try:
            arguments = json.loads(raw)
        except json.JSONDecodeError:
            return "Error: arguments are not valid JSON"
        if not isinstance(arguments, dict):
            return "Error: arguments must be a JSON object"
        spec = self._specs.get(name)
        if spec is None:
            return f"Error: unknown tool {name}"
        self.load([name])
        try:
            result = await spec.handler(arguments)
        except Exception as exc:
            return f"Error: {exc}"
        self._used.add(name)
        return result

    def used(self) -> set[str]:
        return set(self._used)
