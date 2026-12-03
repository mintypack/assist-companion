const NAMES: Record<string, string> = {
  get_datetime: "Checking the time",
  memory_add: "Updating notes",
  memory_replace: "Updating notes",
  memory_remove: "Updating notes",
  show_card: "Making a card",
  look: "Looking",
  tool_search: "Looking for a tool",
};

// Short text for the working chip. MCP tools are exposed as <server>__<tool>.
export function toolDisplayName(name: string): string {
  const known = NAMES[name];
  if (known !== undefined) return known;
  const split = name.indexOf("__");
  if (split > 0) return `Using ${name.slice(0, split).replaceAll("_", " ")}`;
  return "Working";
}
