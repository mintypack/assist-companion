# Backend

The backend (`backend/`, Python package `companion`) is the agent behind every client. It talks to any OpenAI-compatible LLM endpoint, connects to MCP servers, keeps memory and session summaries, and serves a WebSocket gateway on port 8765 (contract in [docs/protocol.md](protocol.md)).

It runs with Docker Compose 2.24 or newer, which the compose file's optional `env_file` needs.

- Config: `config/config.yaml`. Start from `backend/config.example.yaml`.
- Data: `data/` holds memory, session transcripts, reminders, usage records and `secrets.yaml`.
- Characters: `characters/` holds character packs; copy `examples/characters/` to get started.
- The container runs as UID 1000, so `config/` and `data/` must be writable by it (for example `chown -R 1000:1000 config data`).
- Open `http://<host>:8765/` for chat and `/settings` for configuration. Set `ADMIN_PASSWORD` in an optional `.env` file next to `compose.yaml` to protect `/settings`, and `WS_TOKEN` to require a token for chat (the chat page asks for it); the same file can hold secret overrides such as `OPENROUTER_API_KEY`.
- To reach the backend by a host name such as `nas.local`, add it to `allowed_hosts` in the config. Other host names are rejected.

The settings page has a Validate button that checks the config before saving, and a Debug view of recent turns and tool calls.

## MCP servers

`mcpServers` in the config has the same shape as Claude Code's, so a server entry can be copied between the two:

- `type`: `stdio` or `http`. Stdio servers take `command`, `args` and `env`; http servers take `url` and `headers`. The Docker image includes `uvx` and `npx`, so Python and Node servers can be launched by package name (for example `command: npx`, `args: ["-y", "<package>"]`).
- `backend/config.example.yaml` has ready entries to uncomment for web search through Perplexica and a web browser through agent-browser (attached to a dedicated Chrome started with `--remote-debugging-port=9222`).
- `disabled`: tools hidden from the model. Every tool a server lists is enabled unless named here.
- `always`: tools loaded up front; the rest are deferred and loaded on demand. Omit it to load every enabled tool up front, or set `[]` to defer all. A tool cannot be in both `always` and `disabled`.
- `oauth` (http only: `clientId`, optional `clientSecret`): for servers that need a pre-registered OAuth client. Without `oauth` a client is registered dynamically when the server supports it.
- Secrets are written as `${NAME}` and resolved from `data/secrets.yaml` or environment variables. They are allowed only in `llm.api_key`, `stt.api_key`, `tts.api_key`, `env` and `headers` values, and `oauth.clientSecret`.

The agent has no shell or code execution tools. Everything it can do beyond the built-in tools comes from the MCP servers you add, so choose them carefully.

## OAuth login for HTTP MCP servers

No HTTPS or reverse proxy is needed. The redirect URI is `http://localhost:8765/oauth/callback`, which the browser usually cannot reach, so login is a paste-back flow on the settings page:

1. Click Connect on the server.
2. Sign in on the provider in the new tab.
3. The tab ends on a page that fails to load. Copy its full URL from the address bar.
4. Paste the URL into the settings page and click Finish login.

A login expires after 10 minutes. Tokens are stored in `data/oauth/` and refreshed automatically. Scopes and the login server come only from what the MCP server advertises; they cannot be set in the config.

## Home Assistant

Home Assistant has its own section on the settings page (Settings > Home Assistant) instead of an `mcpServers` entry. Home Assistant needs its Model Context Protocol Server integration enabled.

- Click Add Home Assistant, enter its address (for example `http://homeassistant.local:8123`), and set the token: a long-lived access token from your Home Assistant profile, Security tab. The token is saved right away as the `HA_TOKEN` secret; the address is staged until you save and apply. Test connection checks both.
- Its tools reach the model as `home_assistant__<tool>`. Their Enabled and Always load switches are in the same section and are saved as `disabled` and `always` under `home_assistant` in the config.
- An `mcpServers.home_assistant` entry next to the section is a config error. To move an existing entry, edit `config.yaml` by hand: replace the entry with a `home_assistant` section holding `url` (the address without `/api/mcp`) and the entry's `always` and `disabled` lists, then set `HA_TOKEN` to the token from the old entry's `Authorization` header.

### Music widget

When Home Assistant has a media player, the stage shows a now-playing card with the cover, title and artist: bottom right in landscape, across the bottom in portrait. While the assistant is busy it shrinks to a small pill in the top left. It dims when paused and hides after 10 minutes without playback.

- Tap to play or pause, swipe left or right for next or previous, long-press for the volume panel.
- The Music player field in the Home Assistant section pins the widget to one player (`media_player: media_player.spotify` under `home_assistant`). Leave it empty to follow whichever player is playing.
- The assistant gets `music_browse` and `music_play` to search and start music on the player.
- Changes made to Spotify outside Home Assistant (for example from the Spotify app) can take up to 30 seconds to show.

### Calendar scan

Once a night the backend reads the day's events from the Home Assistant calendars you tick and turns them into reminders. The model decides per event whether it needs one, how early (up to 3 hours before), the reminder text, and whether it is important.

- In the Home Assistant section, tick the calendars to scan (`calendars` under `home_assistant`) and set the scan time (`calendar_scan_time`, default `01:00`, in the configured timezone). No calendars ticked turns the scan off.
- Ask "scan my calendar" after adding something during the day: the `scan_calendar` tool runs the same scan for the rest of today and Nova says what was added, moved or removed.
- Scanning again never duplicates a reminder. A moved event moves its pending reminder, a removed event removes it, and a reminder you cancelled or confirmed is not created again. Reminders you set by voice are never touched.
- All-day events and events that already started are skipped.
- If the backend was down at scan time, the scan runs at startup. A failed nightly scan is retried every 15 minutes, up to 4 times. The last scan's time and result show next to the calendar list on the settings page.

## Voice

Voice is optional. Both sections are groups on the settings page.

- `stt`: any OpenAI-compatible transcriptions endpoint (for example Speaches): `base_url`, `model`, `api_key`, `language` (default `en`). Without it, voice input is refused with an error naming the missing config; text still works.
- `tts`: any OpenAI-compatible speech endpoint (for example Kokoro): `base_url`, `model`, `voice`, `api_key`, and optional `speed`. Audio is requested as WAV, which Kokoro, Chatterbox and Speaches all return, and the sample rate is read from it. Without it, replies show captions and cues only. `tts.voice` is the default; a character's own voice replaces it (see [Characters](characters.md)).
- Each group has a Test button that uses the unsaved values: STT transcribes a bundled sample and shows what it heard, TTS speaks a short sentence and reports the time to first audio.
- Square-bracket tags that are not one of the character's emotions are left in the text sent to TTS. With [Chatterbox Turbo](https://github.com/resemble-ai/chatterbox), which reads tags such as `[laugh]`, `[chuckle]`, `[sigh]`, `[gasp]` and `[cough]`, the character laughs or sighs in her own voice when the persona asks the model to use them. The tags also show in the captions. This has been tested only with Chatterbox Turbo. Other engines such as Kokoro have no such tags and may read them out as words; if so, leave them out of the persona.
- Emotion tags (the character's `emotions`) are removed before the text reaches TTS, so they work with any engine.

The setup this was built and tested on, all on one NAS with an 8 GB NVIDIA GPU, is the one in `compose.example.yaml`:

| Part | Service | Settings |
|---|---|---|
| Speech to text | [Speaches](https://github.com/speaches-ai/speaches) | `stt.base_url: http://speaches:8000/v1`, model `deepdml/faster-whisper-large-v3-turbo-ct2` |
| Text to speech | [Chatterbox-TTS-Server](https://github.com/devnen/Chatterbox-TTS-Server) with the Chatterbox Turbo model | `tts.base_url: http://chatterbox:8004/v1`, `voice` a file in its `voices` folder |

- Speaches loads a model only when it is first used. Download the Whisper model through its API first (see the Speaches docs). `STT_MODEL_TTL` unloads it after five idle minutes so both fit in VRAM.
- Chatterbox-TTS-Server needs its `config.yaml` before the first start: copy it from its repository to `chatterbox/config.yaml` and set `model.repo_id: chatterbox-turbo`. Its web UI on port 8007 can clone a voice from a reference clip.
- Chatterbox-TTS-Server ignores `tts.model`, but the field is required; any value works.
