# Client protocol

The contract between the backend and its clients (the chat page, the avatar frontend, the Android app). Any change to the protocol updates this file in the same commit.

## Transport

- One WebSocket per client at `ws://<host>:8765/ws` (`COMPANION_PORT` changes the port).
- Control messages are JSON text frames, each an object with a `type` field.
- Audio travels as binary frames: utterance audio from a stage device, and reply speech from the server.
- **Host check (all HTTP and WebSocket requests):** the `Host` header's name, ignoring port and case, must be an IP address, `localhost`, or listed in the config's `allowed_hosts`. Anything else, including a missing `Host`, gets HTTP 421, or a WebSocket close with code 1008 before accepting. This blocks DNS rebinding. `allowed_hosts` is ignored only while `config.yaml` itself cannot be parsed; then connect by IP address or localhost to reach the settings page. Other startup failures (an unset secret, a missing character pack) keep the configured list.
- **Cover art:** `GET /media/art/<key>` returns the picture of the player in the latest `media` message, as an image with its content type. The key comes from the `art` field and changes with the picture. An unknown or old key, an unavailable picture, a non-image type, or a backend without a `home_assistant` section gets 404. It passes the host check like every other request.
- **Origin check:** if the handshake has an `Origin` header, its host and port (default port for the scheme when omitted) must equal the `Host` header, or the server closes with code 1008 before accepting. Browser pages must therefore be served by the backend itself. Native clients (the Android app) send no `Origin` and are allowed.
- **Access token (optional):** when the `WS_TOKEN` environment variable is set, the server sends nothing after accepting until the client's first frame arrives. That frame must be a `hello` whose `token` equals `WS_TOKEN`, within 10 seconds; otherwise the server closes with code 4401. The token travels in the message, not the URL, so it stays out of access logs. Without `WS_TOKEN`, any client that passes the checks above may connect. The chat page asks for the token after a 4401 close and keeps it in the browser's local storage.

## Client to server

| Type | Fields | When sent | Status |
|------|--------|-----------|--------|
| `hello` | `device` (string, optional): the device name, for example "Desk"; `stage` (bool, optional): this client is a stage device; `app` (bool, optional): this client is the Android app; `token` (string, optional) | After connecting, to identify the client; must be the first frame when `WS_TOKEN` is set. A later `hello` replaces `device`, `stage` and `app` (absent `stage` or `app` means false). `app` only decides which stage speaks a reminder | Implemented; `token` is checked when `WS_TOKEN` is set, otherwise ignored |
| `text` | `text` (non-blank string) | The user typed a message; starts a turn, cancelling any running turn. From a stage device it starts a spoken turn on that device | Implemented |
| `cancel` | none | Stop the running turn (Stop button, barge-in). From a device that is listening it also ends its utterance without a turn and is answered with `idle` | Implemented |
| `audio_start` | `sample_rate` (int, must be `16000`) | A stage device starts streaming an utterance (after its wake word). The server answers `state: listening`, or `stand_down`, or an error (see Voice input below) | Implemented |
| binary frame | PCM16, 16 kHz, mono | Utterance audio, between `audio_start` and `audio_end` | Implemented |
| `audio_end` | none | End of the utterance: the server transcribes it and runs a spoken turn on the device | Implemented |
| `reminder_action` | `id` (non-blank string), `action`: `done`, `snooze`, `cancel`, or `add_time` with `minutes` (integer 1 to 60) | A reminder card, the ringing screen, or the timer details: `done` finishes a ringing item (a repeating one waits for its next time), `snooze` rings it again in 10 minutes; `cancel` removes a pending or snoozed item, `add_time` moves its due time later. From any client. An unknown id, or an item in another status (a stale press, for example one sent after a reconnect), is ignored | Implemented |
| `media_action` | `action`: `play_pause`, `next`, `previous`, or `volume` with `level` (number 0 to 1) | A touch on the music widget. It acts on the player of the last `media` message. `play_pause` becomes an explicit pause when that player is playing and a play otherwise, so a stale tap cannot toggle the wrong way. Ignored when the backend has no Home Assistant section, no player is shown, or Home Assistant refuses it (the error is logged, not sent) | Implemented |

## Server to client

| Type | Fields | When sent | Status |
|------|--------|-----------|--------|
| `state` | `state`: `idle`, `listening`, `thinking`, `working` | `idle` on connect, to every client. In a turn: `thinking` when it starts and `idle` when it ends or is cancelled, to the turn's device and every text client; `working` while a tool runs and `thinking` after it returns, to the turn's device only. `listening` goes to the device that started an utterance, and its `thinking` comes at `audio_end`, before the `transcript`. The server never sends `speaking`: the stage page derives it from playback | Implemented |
| `reply_text` | `delta` (string) | Streamed reply text with cue tags (`[joy]`, `[card]`) and one adjacent space removed, to every client | Implemented |
| `tool` | `name` (exposed tool name), `status`: `start`, `done`, `error` | A tool call started or finished, for display, to every client | Implemented |
| `card` | `id` (string, for example `c1`), `card_type`: `table` or `list`, `title` (string), `subtitle` (string or null), `data` (object, shape set by `card_type`), `text` (plain-text rendering) | The `show_card` tool succeeded, to every client. The stage page holds the card until a segment reveals it; other clients may show `text` at once | Implemented |
| `error` | `message` (string) | A turn failed, a message was rejected, or the backend is not configured or restarting, to every client. Voice input errors go to the device only (see Voice input below) | Implemented |
| `notice` | `message` (string) | A setup hint, not a failure, to one stage device: after its `hello` with `stage: true` (and again after each reload) when the config has no `stt` or no `tts` section, and in answer to `audio_start` without `stt`. The stage shows it calmly in the caption area | Implemented |
| `segment` | `id` (int, from 1 per turn), `text` (caption), `emotion` (`neutral` or one of the character's emotions), `cards` (ids revealed by this segment), `sample_rate` (int, Hz), `audio` (bool) | One spoken sentence of the reply, to the turn's device only. `audio: false` means no binary frames follow (no TTS config, or synthesis failed): play the caption and cues on a short timer | Implemented |
| binary frame | PCM16 mono audio at the segment's `sample_rate` | Reply speech for the last announced `segment`, to the turn's device only | Implemented |
| `segment_end` | `id` (int) | All audio of that segment has been sent, to the turn's device only | Implemented |
| `stop` | none | The device's turn was cancelled: drop queued audio now. Followed by `idle`. Also sent alone when the next turn starts or a `cancel` arrives after the device's turn finished, since its reply may still be playing | Implemented |
| `stand_down` | none | Answers an `audio_start` that came within 500 ms of another device's: that device answers instead. Return to idle; the audio of this utterance is ignored | Implemented |
| `timing` | `stt_ms`, `first_token_ms`, `first_audio_ms`, `total_ms` (int milliseconds from the turn's start, or null when it never happened) | Before the final `idle` of a device's turn, to that device only. A voice turn starts at `audio_end` and `stt_ms` is the speech-to-text time; `stt_ms` is null for a typed turn. Not sent when the turn is cancelled or fails with an unexpected error | Implemented |
| `transcript` | `text` (string, may be empty) | Speech-to-text result of the device's utterance, to that device only, after its `thinking` | Implemented |
| `character` | `id` (string): the active character pack | After the backend reloads (for example a settings save), to every connected client, before the reminders list. A stage page showing another character reloads itself to load the new one; the chat page ignores it | Implemented |
| `reminders` | `now` (ISO time with offset), `items` (list of objects with `id`, `kind`: `reminder` or `timer`, `text`, `due` (ISO time), `repeat` (null, or an object with `times`: local `HH:MM` strings and `days`: weekday abbreviations such as `mon`, empty for every day), `important` (bool), `status`: `pending`, `snoozed` or `ringing`, `created` (ISO time, where a timer's progress starts)) | The full list, to every client on connect (and after a backend reload) and after every change, a hand edit of the file included (noticed within a minute). While the file cannot be read it carries the last list read. Clients draw their cards and the ring from it, and count down timers against `now` | Implemented |
| `notify` | `kind`: `reminder` or `timer`, `ids` (list of strings), `texts` (list of strings, same order) | A reminder turn is starting for one or more reminders, or a timer started ringing (one id), to every client. It repeats for the same reminder when the turn is retried; a client treats a repeated `notify` as harmless | Implemented |
| `alarm` | `id` (string) | An item started ringing (a timer, or an important reminder after it was told), to every client. The ring itself is drawn from the `reminders` list; the Android app uses `alarm` to bring its stage up | Implemented |
| `media` | `state`: `playing`, `paused`, or `none` (nothing to show; the fields below are then absent); `entity` (string), `title`, `artist`, `album` (string or null); `art` (URL path such as `/media/art/<key>`, or null; it changes whenever the picture changes); `duration`, `position` (seconds or null), `position_at` (ISO time the position was measured, or null); `volume` (0 to 1 or null); `source` (string or null): the device it plays on; `paused_since` (ISO time, only when paused); `can`: object of booleans `pause`, `next`, `previous`, `volume` | The now-playing state of the shown Home Assistant media player, to every client. Sent on connect (after `reminders`) and after a backend reload, with `state: none` when the backend has no media service (no `home_assistant` section, no `HA_TOKEN`, or not configured), and on every change of the shown player, at most a few per second. Position-only changes are not sent: clients count forward from `position` and `position_at` while `playing` | Implemented |

## Example turn

A spoken turn as the stage device that sent the `text` sees it. A text client sees only `thinking`, the `tool` and `reply_text` messages, and `idle`; another stage device sees only the `tool` and `reply_text` messages.

```
device: {"type":"hello","device":"Desk","stage":true}
device: {"type":"text","text":"turn on the lamp"}
server: {"type":"state","state":"thinking"}
server: {"type":"tool","name":"ha__turn_on","status":"start"}
server: {"type":"state","state":"working"}
server: {"type":"tool","name":"ha__turn_on","status":"done"}
server: {"type":"state","state":"thinking"}
server: {"type":"reply_text","delta":"Done,"}
server: {"type":"reply_text","delta":" the lamp is on."}
server: {"type":"segment","id":1,"text":"Done, the lamp is on.","emotion":"joy","cards":[],"sample_rate":24000,"audio":true}
server: <binary PCM16 frames>
server: {"type":"segment_end","id":1}
server: {"type":"timing","stt_ms":null,"first_token_ms":420,"first_audio_ms":910,"total_ms":2380}
server: {"type":"state","state":"idle"}
```

The model streamed `[joy] Done, ` and `the lamp is on.`; the cue sets the segment's emotion and is removed from `reply_text` with the space after it. Trailing whitespace of a delta is sent with the next one.

A voice turn on the same device starts like this, then continues as above without a second `thinking`:

```
device: {"type":"audio_start","sample_rate":16000}
server: {"type":"state","state":"listening"}
device: <binary PCM16 frames>
device: {"type":"audio_end"}
server: {"type":"state","state":"thinking"}
server: {"type":"transcript","text":"turn on the lamp"}
```

## Rules

- **Devices and broadcasts:** there is one owner and one session, shared by every client. A client that sends `hello` with `stage: true` is a stage device; any other client is a text client. A turn started by a stage device belongs to that device: its `segment`, audio, `segment_end`, `stop`, `timing`, and `state` messages go to it and to no other stage device. `reply_text`, `tool`, `card`, and `error` go to every client. Text clients also receive each turn's `thinking` and `idle`. A turn started by a text client is not spoken anywhere and sends no state to stage devices.
- **One turn at a time:** a new `text` from any client, or an accepted `audio_start`, cancels the running turn. A cancelled device turn sends `{"type":"stop"}` to its device, then every cancelled turn ends with one `{"type":"state","state":"idle"}`. A turn cancelled before it started sends only `idle`, since nothing was queued. A device whose turn already finished may still be playing its reply, so the next turn (from any client, including that device) or a `cancel` first sends it `{"type":"stop"}` alone, once per finished turn; a cancelled turn's device already got its `stop` and gets no second one.
- **Voice input:** only a stage device may stream an utterance; `audio_start` from a text client gets `{"type":"error","message":"audio_start needs hello with stage: true"}`. Without an `stt` section in the config, `audio_start` gets `{"type":"notice","message":"Voice input is not set up yet. Add speech to text in /settings."}`, and the frames and `audio_end` of that utterance are ignored silently (the device streams before the answer arrives). Otherwise the device becomes the listener and gets `listening`, unless another device sent `audio_start` less than 500 ms before: then it gets `stand_down`, and its frames and `audio_end` are ignored silently. A device that sends `audio_start` again restarts its utterance. At `audio_end` the server sends `thinking` to the device and `transcript` once transcribed, then runs the turn as for `text` (text clients get `thinking` only then). An empty transcript ends with `idle` and no reply; a failed transcription sends `{"type":"error","message":"Speech to text failed: <reason>"}`, then `idle`, both to the device only. Cancelling during transcription sends only `idle`. A `cancel` from the listening device ends its utterance without a turn: it gets `idle`, and its later frames and `audio_end` are ignored silently. A `text` from any client while a device is listening sends `idle` to that device, and its later `audio_end` gets only `idle`; so does an `audio_end` after the backend reloaded mid-utterance.
- **Utterance cap:** an utterance holds at most 60 seconds of audio (1,920,000 bytes). Past that, the server sends `{"type":"error","message":"utterance too long"}` and `idle`, then ignores the frames and `audio_end` of that utterance.
- **Reminders:** when a reminder is due, the backend runs a turn on one stage device that nobody asked for. It picks the stage that last started a turn among Android app stages (`hello` with `app: true`), else the app stage that connected last, else the browser stage that last started a turn, else any stage. Reminders due together are told in one turn. That device gets the turn like one it started itself: `thinking`, `segment` and audio, `segment_end`, `timing`, `idle`, and the usual follow-up; other clients get `reply_text`, `tool` and `card`. A timer never uses the model: the same stage speaks a fixed line ("<Name> timer is done.") as a turn of its own, with the same messages, once no turn runs and the last reply should have finished playing. A reminder turn also waits for that, plus a short grace time. With no stage connected, nothing is spoken and the backend retries. `notify` precedes the turn on every client, and cards and the ring show on every client. Spoken items leave the list or move to their next time, except important ones and timers, which ring until `reminder_action` or 10 minutes pass.
- **Bad messages:** a frame that is not JSON, not an object, has an unknown `type`, or has invalid fields (for example a blank `text`, a non-boolean `stage` or `app`, a `reminder_action` with a blank `id`, another `action`, or `add_time` without a whole `minutes` from 1 to 60, a `media_action` with another `action` or a `volume` without a numeric `level` from 0 to 1, or an `audio_start` whose `sample_rate` is not 16000) gets `{"type":"error","message":"bad message"}`. So do binary frames and `audio_end` outside an utterance. The connection stays open.
- **Unconfigured backend:** when the config or secrets cannot be loaded, the backend sends `{"type":"error","message":"Backend is not configured: <reason>. Open /settings."}` after the connect `idle`, and answers every `text` and `audio_start` with the same message (the frames and `audio_end` of a refused utterance are ignored silently). `cancel` does nothing. The socket stays open; once the settings are fixed and the backend reloads, turns work without reconnecting.
- **Restarting backend:** a `text`, `audio_start`, or `audio_end` sent while the backend is reloading makes the backend broadcast `{"type":"error","message":"Backend is restarting, try again in a moment."}` to every connected client, not only the sender (an `audio_end` also gets `idle`). Clients may retry.
- **Slow clients:** a client that does not accept a message within 5 seconds is disconnected so it cannot hold up a turn. Clients should reconnect (the chat page retries every 2 seconds).
- **Android app:** the app in `android/` is a stage device. It sends `audio_start` after its wake word or when speech starts in its follow-up window, sends `cancel` on a tap, a barge-in, or when the turn cannot continue (no speech after the wake word, no answer from the server, page lost), and receives everything a stage device receives. It sends `hello` with `app: true`, follows a turn it did not start (a reminder turn) like one it started, and sends `reminder_action` from the ring screen. It adds no other messages.
