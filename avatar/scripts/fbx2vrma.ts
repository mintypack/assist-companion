// Converts Mixamo FBX animations into VRM animations (.vrma) for a character pack.
//
//   npm run fbx2vrma -- <file.fbx|folder> <out folder>
//
// Download clips from mixamo.com as FBX, "Without Skin", 30 fps. Mixamo's terms do not
// allow sharing the animation files, so keep the input and output in a private pack and
// never commit them.
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { basename, extname, join } from "node:path";
import { FBXLoader } from "three/examples/jsm/loaders/FBXLoader.js";
import { toVrma } from "./vrma.ts";

function fbxFiles(input: string): string[] {
  if (!statSync(input).isDirectory()) return [input];
  return readdirSync(input)
    .filter((name) => extname(name).toLowerCase() === ".fbx")
    .sort()
    .map((name) => join(input, name));
}

function convert(file: string, outDir: string): void {
  const bytes = readFileSync(file);
  const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  const root = new FBXLoader().parse(buffer as ArrayBuffer, "");
  const clip = root.animations[0];
  if (!clip) throw new Error("no animation in the file");
  const out = join(outDir, `${basename(file, extname(file))}.vrma`);
  writeFileSync(out, toVrma(root, clip));
  console.log(`${out}: ${clip.duration.toFixed(1)}s`);
}

const [input, outDir] = process.argv.slice(2);
if (!input || !outDir) {
  console.error("usage: npm run fbx2vrma -- <file.fbx|folder> <out folder>");
  process.exitCode = 2;
} else {
  mkdirSync(outDir, { recursive: true });
  for (const file of fbxFiles(input)) {
    try {
      convert(file, outDir);
    } catch (error) {
      console.error(`${file}: ${error instanceof Error ? error.message : error}`);
      process.exitCode = 1;
    }
  }
}
