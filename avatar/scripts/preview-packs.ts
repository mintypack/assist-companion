// Dev server support for the sprite preview page: lists sprite packs and serves their avatar files.
import { existsSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { extname, join, sep } from "node:path";
import type { Plugin } from "vite";
import { parse } from "yaml";
import type { CharacterInfo, Framing } from "../src/protocol";

// Same defaults as the backend's Framing model.
const DEFAULT_FRAMING: Framing = { landscape: "full", portrait: "full", knees: 0.8, bust: 0.55 };

const CONTENT_TYPES: Record<string, string> = {
  ".json": "application/json",
  ".png": "image/png",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// Read one pack folder as the stage payload, or null when it is not a usable sprite pack.
function readPack(packsDir: string, id: string): CharacterInfo | null {
  const manifest = parse(readFileSync(join(packsDir, id, "character.yaml"), "utf8")) as unknown;
  if (!isRecord(manifest) || !isRecord(manifest.avatar)) return null;
  const avatar = manifest.avatar;
  if (avatar.kind !== "sprites") return null;
  if (typeof avatar.sheet !== "string" || resolvePackFile(packsDir, id, avatar.sheet) === null) {
    throw new Error(`sprite sheet ${String(avatar.sheet)} not found`);
  }
  const framing = isRecord(avatar.framing) ? avatar.framing : {};
  const emotions = Array.isArray(manifest.emotions) ? manifest.emotions.map(String) : [];
  return {
    id,
    name: typeof manifest.name === "string" ? manifest.name : id,
    emotions,
    wake: [],
    avatar: {
      kind: "sprites",
      sheet: `/characters/${id}/avatar/${avatar.sheet}`,
      framing: { ...DEFAULT_FRAMING, ...(framing as Partial<Framing>) },
    },
  };
}

export function listSpritePacks(packsDir: string): CharacterInfo[] {
  const packs: CharacterInfo[] = [];
  const ids = readdirSync(packsDir).filter((name) =>
    existsSync(join(packsDir, name, "character.yaml")),
  );
  for (const id of ids.sort()) {
    try {
      const info = readPack(packsDir, id);
      if (info !== null) packs.push(info);
    } catch (error) {
      console.warn(`Skipping pack ${id}: ${(error as Error).message}`);
    }
  }
  return packs;
}

// Absolute path of a file inside <packsDir>/<id>/avatar/, or null when it escapes that folder or is missing.
export function resolvePackFile(packsDir: string, id: string, path: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(path);
  } catch {
    return null;
  }
  const avatarDir = join(packsDir, id, "avatar");
  if (!existsSync(avatarDir)) return null;
  const root = realpathSync(avatarDir);
  const candidate = join(root, decoded);
  if (!existsSync(candidate)) return null;
  const real = realpathSync(candidate);
  if (!real.startsWith(root + sep) || !statSync(real).isFile()) return null;
  // The pack folder itself must sit directly inside the packs folder.
  if (realpathSync(join(packsDir, id)) !== join(realpathSync(packsDir), id)) return null;
  return real;
}

// The parts of Node's ServerResponse the middleware uses.
interface Response {
  statusCode: number;
  setHeader(name: string, value: string): void;
  end(body: string | Uint8Array): void;
}

function send(res: Response, status: number, type: string, body: string | Uint8Array): void {
  res.statusCode = status;
  res.setHeader("Content-Type", type);
  res.end(body);
}

export function previewPacksPlugin(packsDir: string): Plugin {
  return {
    name: "preview-packs",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        // The avatar has no Node types, so read the request URL through a narrow type.
        const { url: path } = req as { url?: string };
        const url = new URL(path ?? "/", "http://localhost");
        if (url.pathname === "/api/preview/packs") {
          send(res, 200, "application/json", JSON.stringify(listSpritePacks(packsDir)));
          return;
        }
        const match = /^\/characters\/([^/]+)\/avatar\/(.+)$/.exec(url.pathname);
        if (match === null) {
          next();
          return;
        }
        const file = resolvePackFile(packsDir, match[1] ?? "", match[2] ?? "");
        if (file === null) {
          send(res, 404, "text/plain", "Not found");
          return;
        }
        const type = CONTENT_TYPES[extname(file)] ?? "application/octet-stream";
        send(res, 200, type, readFileSync(file));
      });
    },
  };
}
