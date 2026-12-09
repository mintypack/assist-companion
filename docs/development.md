# Development

Each part is built and checked on its own. Enable the pre-commit hook with `git config core.hooksPath .githooks`; it runs the checks of each part a commit touches:

| Part | Checks |
|---|---|
| `backend/` | `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest -q` |
| `avatar/` | `npm run check`, `npm run lint`, `npm test` |
| `android/` | `./gradlew testDebugUnitTest lintDebug` (skipped without a JDK, the SDK, or the native library) |

Dev loop for the backend and stage: rebuild the page on change and run the backend from `backend/`, which serves `avatar/dist` by default and reads `config.yaml`, `data/` and `characters/` from the working directory (or `COMPANION_CONFIG`, `COMPANION_DATA`, `COMPANION_CHARACTERS`). Reload the page after a rebuild.

    cd avatar && npm ci && npm run dev
    cd backend && uv run companion

A tablet that cannot reach the PC directly can use `adb reverse tcp:8765 tcp:8765` with the backend address `http://localhost:8765`.

Any change to the WebSocket protocol updates [docs/protocol.md](protocol.md) in the same commit.

## Releases

Pushing a tag `vX.Y.Z` builds the Docker image `ghcr.io/mintypack/assist-companion` (tags `X.Y.Z`, `X.Y` and `latest`) and a signed APK, attached to the GitHub release for the tag. The version comes only from the tag.

## Nova art

The default pack's pixel-art Nova is drawn by `avatar/scripts/nova.ts`, which writes `nova.png` and `nova.json` into `examples/characters/default/avatar/`. Regenerate it with `cd avatar && npm run nova` (needs Node 24 or newer, for type stripping and `zlib.crc32`). The export also opens in Aseprite or LibreSprite.
