// Types for the few Node built-ins the scripts and tests use, so the avatar
// needs no @types/node dependency.
declare module "node:fs" {
  export function readFileSync(path: string | URL): Uint8Array;
  export function writeFileSync(path: string | URL, data: string | Uint8Array): void;
  export function mkdirSync(path: string | URL, options?: { recursive?: boolean }): void;
}

declare module "node:zlib" {
  export function deflateSync(data: Uint8Array): Uint8Array;
  export function inflateSync(data: Uint8Array): Uint8Array;
  export function crc32(data: Uint8Array, value?: number): number;
}
