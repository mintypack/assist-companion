import json

import pytest

from companion.registry import ToolRegistry, ToolSpec, deferred_index


def spec(name, desc="", source="ha") -> ToolSpec:
    async def h(args):
        return f"{name}:{json.dumps(args, sort_keys=True)}"

    return ToolSpec(name, desc, {"type": "object", "properties": {}}, h, source)


def failing_spec(name, exc: Exception) -> ToolSpec:
    async def h(args):
        raise exc

    return ToolSpec(name, "", {"type": "object", "properties": {}}, h, "ha")


def test_loaded_and_deferred_split():
    r = ToolRegistry([spec("a"), spec("b"), spec("c")], loaded={"a"})
    assert [s.name for s in r.loaded_specs()] == ["a"]
    assert [s.name for s in r.deferred_specs()] == ["b", "c"]
    assert r.openai_tools()[0]["function"]["name"] == "a"


def test_openai_tools_shape():
    r = ToolRegistry([spec("a", "Does a")], loaded={"a"})
    assert r.openai_tools() == [
        {
            "type": "function",
            "function": {
                "name": "a",
                "description": "Does a",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]


def test_register_adds_and_rejects_duplicates():
    r = ToolRegistry([spec("a")], loaded={"a"})
    r.register(spec("b"), loaded=False)
    r.register(spec("c"), loaded=True)
    assert [s.name for s in r.loaded_specs()] == ["a", "c"]
    assert [s.name for s in r.deferred_specs()] == ["b"]
    with pytest.raises(ValueError):
        r.register(spec("a"), loaded=False)


def test_search_ranks_name_over_description():
    r = ToolRegistry(
        [
            spec("calendar__list_events", "List events"),
            spec("ha__HassTurnOn", "Turn on a light or calendar switch"),
        ],
        loaded=set(),
    )
    assert [s.name for s in r.search("calendar")] == [
        "calendar__list_events",
        "ha__HassTurnOn",
    ]
    assert next(s.name for s in r.search("turn on")) == "ha__HassTurnOn"
    assert r.search("zzz") == []


def test_search_tokenizes_names():
    r = ToolRegistry(
        [spec("x__getHTTPStatus"), spec("x__relay2-switch"), spec("x__other")],
        loaded=set(),
    )
    assert [s.name for s in r.search("http")] == ["x__getHTTPStatus"]
    assert [s.name for s in r.search("status")] == ["x__getHTTPStatus"]
    assert [s.name for s in r.search("2")] == ["x__relay2-switch"]
    assert [s.name for s in r.search("switch")] == ["x__relay2-switch"]


def test_search_ties_keep_registration_order_and_limit():
    r = ToolRegistry([spec("a__x"), spec("b__x"), spec("c__x")], loaded=set())
    assert [s.name for s in r.search("x")] == ["a__x", "b__x", "c__x"]
    assert [s.name for s in r.search("x", limit=2)] == ["a__x", "b__x"]


def test_search_skips_loaded():
    r = ToolRegistry([spec("a__x"), spec("b__x")], loaded={"a__x"})
    assert [s.name for s in r.search("x")] == ["b__x"]


def test_load_moves_to_loaded_in_order():
    r = ToolRegistry([spec("a"), spec("b"), spec("c")], loaded={"a"})
    assert r.load(["c", "nope", "a"]) == ["c"]
    assert [s.name for s in r.loaded_specs()] == ["a", "c"]


@pytest.mark.anyio
async def test_call_errors_and_deferred_autoload():
    r = ToolRegistry([spec("a"), spec("b")], loaded={"a"})
    assert await r.call("a", "{bad") == "Error: arguments are not valid JSON"
    assert await r.call("a", "[1]") == "Error: arguments must be a JSON object"
    assert await r.call("zz", "{}") == "Error: unknown tool zz"
    assert await r.call("b", '{"x": 1}') == 'b:{"x": 1}'
    assert "b" in {s.name for s in r.loaded_specs()} and r.used() == {"b"}


@pytest.mark.anyio
@pytest.mark.parametrize("raw", ["", "   \n"])
async def test_call_empty_arguments_mean_empty_object(raw):
    r = ToolRegistry([spec("a")], loaded={"a"})
    assert await r.call("a", raw) == "a:{}"


@pytest.mark.anyio
async def test_call_handler_exception_is_not_recorded_as_used():
    r = ToolRegistry([failing_spec("a", RuntimeError("boom"))], loaded={"a"})
    assert await r.call("a", "{}") == "Error: boom"
    assert r.used() == set()


def test_deferred_index_lines():
    text = deferred_index([spec("x__y", "Does y. More detail here.")])
    assert text == "- x__y: Does y."


def test_deferred_index_sentence_rules():
    specs = [
        spec("a", "Ends with dot."),
        spec("b", "Is it on? Maybe."),
        spec("c", "Wow! Really."),
        spec("d", "Version 1.5 is supported"),
        spec("e", ""),
        spec("f", "x" * 150),
    ]
    lines = deferred_index(specs).split("\n")
    assert lines[0] == "- a: Ends with dot."
    assert lines[1] == "- b: Is it on?"
    assert lines[2] == "- c: Wow!"
    assert lines[3] == "- d: Version 1.5 is supported"
    assert lines[4] == "- e"
    assert lines[5] == "- f: " + "x" * 100


def test_deferred_index_collapses_newlines():
    text = deferred_index([spec("a", "Turn on a light\nArgs:\n  name: the light")])
    assert "\n" not in text
    assert text == "- a: Turn on a light Args: name: the light"
