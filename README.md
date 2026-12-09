<p align="center">
  <img src="docs/logo.png" alt="assist-companion logo" width="160">
</p>

<h1 align="center">assist-companion</h1>

<p align="center">
  A voice-first personal secretary with a swappable animated character, running as a kiosk on an Android tablet.
</p>

Say "hey Nova" across the room and ask for something. The character on the tablet listens, thinks, and answers out loud with lip sync and expressions. She remembers what you told her, reminds you of things (including what is on your calendar), controls your smart home through Home Assistant, and reaches any other service you connect through MCP servers. The brain runs on your own server; the tablet only listens for the wake phrase and shows the stage.

## Screenshots

<table>
  <tr>
    <td width="30%"><img src="docs/screenshots/tablet.png" alt="Nova on the tablet with a timer running"></td>
    <td><img src="docs/screenshots/stage-desktop.png" alt="Desktop stage with Nova answering and a caption"></td>
  </tr>
  <tr>
    <td>The tablet stage with a timer</td>
    <td>The desktop stage, with a caption and the device panel</td>
  </tr>
</table>

<table>
  <tr>
    <td><img src="docs/screenshots/chat.png" alt="Chat page with a tool call"></td>
    <td><img src="docs/screenshots/settings.png" alt="Settings page listing MCP servers"></td>
  </tr>
  <tr>
    <td>The chat page</td>
    <td>MCP servers on the settings page</td>
  </tr>
</table>

## Features

- **Voice on a tablet.** On-device wake phrase (or a double tap), a follow-up window for the next question, tap to interrupt, kiosk mode that comes back after a reboot.
- **Swappable characters.** Pixel-art sprites, Live2D, or 3D VRM models, each with their own voice, wake phrases and personality. Switch between them by voice in the middle of a conversation.
- **Any LLM.** Works with any OpenAI-compatible endpoint (OpenRouter, a local proxy, others), with any OpenAI-compatible speech to text and text to speech endpoint (for example Speaches, Kokoro or Chatterbox).
- **Tools through MCP.** MCP servers configured in the same shape as Claude Code's, with stdio and http servers, OAuth login, and per-tool enable and deferred loading.
- **Home Assistant.** Its MCP tools, a now-playing music widget with controls, phone notifications, and calendars.
- **Reminders and timers.** One-off and repeating reminders, several timers at once, alarm cards with your own ring sounds and videos, and a phone notification when nobody confirms. A nightly calendar scan turns the day's events into reminders.
- **Quiet mode** for meetings: no speaking up on her own until it ends, then a short summary.
- **Memory.** Notes about you and her own notes, session summaries, and search over past conversations, with automatic tidying and retention.
- **Camera.** Ask "what's this?" and she takes a photo with the tablet's cameras, after a visible countdown. Photos are never stored.
- **Settings page.** Everything is configurable from a browser, with validation, connection tests and a debug view of recent turns.

## How it fits together

```mermaid
flowchart LR
    subgraph Tablet["Android tablet"]
        App["Companion app<br/>wake phrase, mic, playback"]
        Stage["Stage page in a WebView<br/>character, captions, cards"]
        App <--> Stage
    end
    subgraph Server["Your server (Docker)"]
        Backend["Backend<br/>agent, memory, reminders,<br/>WebSocket gateway, settings"]
    end
    App <-- "WebSocket" --> Backend
    Stage <-- "WebSocket" --> Backend
    Browser["Browser<br/>chat, stage, settings"] <--> Backend
    Backend --> LLM["LLM endpoint"]
    Backend --> Speech["STT and TTS endpoints"]
    Backend --> MCP["MCP servers"]
    Backend --> HA["Home Assistant"]
```

The repository has three parts, each with its own tooling:

| Part | What it is |
|---|---|
| `backend/` | Python (uv). Agent loop, MCP manager, memory, sessions, reminders, the WebSocket gateway, the chat page and the settings page. Runs in Docker. |
| `avatar/` | TypeScript (Vite). The stage page with the sprite, Live2D and VRM renderers. Built into the Docker image and served by the backend. |
| `android/` | Kotlin (Gradle). Mic, sherpa-onnx wake word, voice activity detection, playback, lip sync, camera, and the WebView host. |

`docs/protocol.md` is the WebSocket protocol, the contract between all three parts. `examples/characters/` holds example character packs.

## Quick start

1. **Run the backend.** Copy `compose.example.yaml` to `compose.yaml`. It runs the released image; to build from the checkout instead, replace the `image:` line with `build: .`. Then:

       mkdir config data characters
       cp backend/config.example.yaml config/config.yaml
       cp -r examples/characters/default characters/
       chown -R 1000:1000 config data
       docker compose up -d

   The compose file also has optional Speaches (speech to text) and Chatterbox Turbo (text to speech) services for an NVIDIA GPU. They start only with `docker compose --profile voice up -d`; see [Voice](docs/backend.md#voice).

2. **Configure it.** Open `http://<server>:8765/settings`. Set the LLM endpoint and key, and optionally speech to text, text to speech, Home Assistant and MCP servers. Try it out in the chat page at `http://<server>:8765/`.
3. **Install the app.** Download `assist-companion-X.Y.Z.apk` from the [releases](https://github.com/mintypack/assist-companion/releases), install it on the tablet, and enter the backend address at first run (see [Android app](docs/android.md)).

## Documentation

| Guide | What it covers |
|---|---|
| [Backend](docs/backend.md) | Config and data folders, MCP servers and OAuth login, Home Assistant (music widget, calendar scan), speech to text and text to speech |
| [Features in detail](docs/features.md) | Memory and sessions, the stage page, reminders and timers, quiet mode, the camera |
| [Characters](docs/characters.md) | Character packs, sprites, Live2D and VRM, per-character settings, wake phrases, the wake chime |
| [Android app](docs/android.md) | Install and first run, permissions, tablet settings, kiosk mode, test results, debugging |
| [Development](docs/development.md) | Checks per part, the dev loop, releases |
| [Protocol](docs/protocol.md) | The WebSocket protocol between the backend, the stage and the app |

## Roadmap

- [ ] **iOS app** for iPhone and iPad, not started. Like the Android app, it would host the stage and handle the mic, wake phrase and playback, and speak to the backend through the WebSocket protocol in [docs/protocol.md](docs/protocol.md), so the backend needs no changes. Until then, the chat page and the stage work in a browser on any device.
- [ ] Improve wake word detection. 

## License

[MIT](LICENSE). Character models, animations and voices you add are covered by their own licenses: Live2D Cubism Core is loaded from Live2D's server under its own terms, and models from other sources (Live2D, VRM, Mixamo animations) stay under theirs.
