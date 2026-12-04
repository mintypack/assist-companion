// Types for the few Node built-ins the scripts and tests use, so the avatar
// needs no @types/node dependency.
declare module "node:fs" {
  export function readFileSync(path: string | URL, encoding: "utf8"): string;
  export function readFileSync(path: string | URL): Uint8Array;
  export function writeFileSync(path: string | URL, data: string | Uint8Array): void;
  export function mkdirSync(path: string | URL, options?: { recursive?: boolean }): void;
  export function mkdtempSync(prefix: string): string;
  export function existsSync(path: string): boolean;
  export function readdirSync(path: string): string[];
  export function realpathSync(path: string): string;
  export function statSync(path: string): { isFile(): boolean; isDirectory(): boolean };
}

declare module "node:os" {
  export function tmpdir(): string;
}

declare module "node:path" {
  export const sep: string;
  export function join(...parts: string[]): string;
  export function extname(path: string): string;
  export function basename(path: string, suffix?: string): string;
}

declare module "node:url" {
  export function fileURLToPath(url: string | URL): string;
}

declare module "node:zlib" {
  export function deflateSync(data: Uint8Array): Uint8Array;
  export function inflateSync(data: Uint8Array): Uint8Array;
  export function crc32(data: Uint8Array, value?: number): number;
}

declare const process: {
  env: Record<string, string | undefined>;
  argv: string[];
  exitCode?: number;
};
