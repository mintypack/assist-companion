# Client protocol

The contract between the backend and its clients (the chat page, the avatar frontend, the Android app). Any change to the protocol updates this file in the same commit.

## Transport

- One WebSocket per client at `ws://<host>:8765/ws` (`COMPANION_PORT` changes the port).
- Control messages are JSON text frames, each an object with a `type` field.
- Audio travels as binary frames (phase 3).
- **Host check (all HTTP and WebSocket requests):** the `Host` header's name, ignoring port and case, must be an IP address, `localhost`, or listed in the config's `allowed_hosts`. Anything else, including a missing `Host`, gets HTTP 421, or a WebSocket close with code 1008 before accepting. This blocks DNS rebinding. `allowed_hosts` is ignored only while `config.yaml` itself cannot be parsed; then connect by IP address or localhost to reach the settings page. Other startup failures (an unset secret, a missing character pack) keep the configured list.
- **Origin check:** if the handshake has an `Origin` header, its host and port (default port for the scheme when omitted) must equal the `Host` header, or the server closes with code 1008 before accepting. Browser pages must therefore be served by the backend itself. Native clients (the Android app) send no `Origin` and are allowed.
- **Access token (optional):** when the `WS_TOKEN` environment variable is set, the server sends nothing after accepting until the client's first frame arrives. That frame must be a `hello` whose `token` equals `WS_TOKEN`, within 10 seconds; otherwise the server closes with code 4401. The token travels in the message, not the URL, so it stays out of access logs. Without `WS_TOKEN`, any client that passes the checks above may connect. The chat page asks for the token after a 4401 close and keeps it in the browser's local storage.

## Client to server

| Type | Fields | When sent | Status |
|------|--------|-----------|--------|
| `hello` | `device` (string, optional), `token` (string, optional) | After connecting, to identify the client; must be the first frame when `WS_TOKEN` is set | Implemented; `token` is checked when `WS_TOKEN` is set, otherwise ignored |
| `text` | `text` (non-blank string) | The user typed a message; starts a turn, cancelling any running turn | Implemented |
| `cancel` | none | Stop the running turn (Stop button, barge-in) | Implemented |
| `audio_start` | to be defined | Before streaming an utterance | Not implemented yet (phase 3) |
| binary frame | PCM16, 16 kHz, mono | Utterance audio, between `audio_start` and `audio_end` | Not implemented yet (phase 3) |
| `audio_end` | to be defined | End of the utterance | Not implemented yet (phase 3) |

## Server to client

| Type | Fields | When sent | Status |
|------|--------|-----------|--------|
| `state` | `state`: `idle`, `listening`, `thinking`, `speaking` | `idle` on connect; `thinking` when a turn starts; `idle` when it ends or is cancelled | Implemented (`idle`, `thinking`); `listening` and `speaking` arrive in phase 3 |
| `reply_text` | `delta` (string) | Streamed reply text (emotion tags will be stripped once `emotion` exists) | Implemented |
| `tool` | `name` (exposed tool name), `status`: `start`, `done`, `error` | A tool call started or finished, for display | Implemented |
| `error` | `message` (string) | A turn failed, a message was rejected, or the backend is not configured or restarting | Implemented |
| `transcript` | to be defined | Speech-to-text result of the user's utterance | Not implemented yet (phase 3) |
| `emotion` | to be defined | Emotion tag from the reply, for the avatar | Not implemented yet (phase 3) |
| binary frame | audio chunk | Reply speech | Not implemented yet (phase 3) |
| `audio_end` | none | End of the reply speech | Not implemented yet (phase 3) |
| `character` | to be defined | The active character pack changed | Not implemented yet (phase 6) |
| `notify` | to be defined | A proactive turn is starting | Not implemented yet (phase 6) |

## Example turn

```
client: {"type":"text","text":"turn on the lamp"}
server: {"type":"state","state":"thinking"}
server: {"type":"tool","name":"ha__turn_on","status":"start"}
server: {"type":"tool","name":"ha__turn_on","status":"done"}
server: {"type":"reply_text","delta":"Done, "}
server: {"type":"reply_text","delta":"the lamp is on."}
server: {"type":"state","state":"idle"}
```

## Rules

- **Shared conversation:** there is one owner and one session. Every connected client receives every broadcast, whichever client sent the `text`.
- **One turn at a time:** a new `text` cancels the running turn. A cancelled turn ends with one `{"type":"state","state":"idle"}`.
- **Bad messages:** a frame that is not JSON, not an object, has an unknown `type`, or has invalid fields (for example a blank `text`) gets `{"type":"error","message":"bad message"}`. Binary frames get the same reply until audio is implemented. The connection stays open.
- **Unconfigured backend:** when the config or secrets cannot be loaded, the backend sends `{"type":"error","message":"Backend is not configured: <reason>. Open /settings."}` after the connect `idle`, and answers every `text` with the same message. `cancel` does nothing. The socket stays open; once the settings are fixed and the backend reloads, turns work without reconnecting.
- **Restarting backend:** a `text` sent while the backend is reloading makes the backend broadcast `{"type":"error","message":"Backend is restarting, try again in a moment."}` to every connected client, not only the sender. Clients may retry.
- **Slow clients:** a client that does not accept a message within 5 seconds is disconnected so it cannot hold up a turn. Clients should reconnect (the chat page retries every 2 seconds).
