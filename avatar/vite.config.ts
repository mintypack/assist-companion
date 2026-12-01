import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { previewPacksPlugin } from "./scripts/preview-packs.ts";

// Character packs for the dev-only sprite preview page.
const packsDir =
  process.env.PACKS_DIR ?? fileURLToPath(new URL("../examples/characters", import.meta.url));

export default defineConfig({
  base: "/stage/",
  build: { outDir: "dist", emptyOutDir: true },
  plugins: [previewPacksPlugin(packsDir)],
});
