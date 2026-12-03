import { describe, expect, it } from "vitest";
import { toolDisplayName } from "../src/tool-names";

describe("toolDisplayName", () => {
  it.each([
    ["get_datetime", "Checking the time"],
    ["memory_add", "Updating notes"],
    ["memory_replace", "Updating notes"],
    ["memory_remove", "Updating notes"],
    ["show_card", "Making a card"],
    ["look", "Looking"],
    ["tool_search", "Looking for a tool"],
    ["home_assistant__turn_on", "Using home assistant"],
    ["ha__turn_on", "Using ha"],
    ["something_else", "Working"],
  ])("%s gives %s", (name, expected) => {
    expect(toolDisplayName(name)).toBe(expected);
  });
});
