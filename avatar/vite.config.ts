import { defineConfig } from "vite";

export default defineConfig({
  base: "/stage/",
  build: { outDir: "dist", emptyOutDir: true },
});
