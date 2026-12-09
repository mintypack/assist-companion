# Features in detail

How memory, the stage, reminders, quiet mode and the camera behave. Setup is in [backend.md](backend.md).

## Memory and sessions

- Nova keeps two memory files in `data/`: `USER.md` (what she knows about you) and `MEMORY.md` (her own notes, shared by all characters). She edits them with `memory_add`, `memory_replace` and `memory_remove`. Both are plain text and can be edited by hand.
- The files have size caps (`memory.user_max_chars`, default 4000, and `memory.memory_max_chars`, default 6000). When a save leaves a file 90% full, Nova is told. At the end of a session, a file at 90% or more is compacted by one model call that merges duplicates and drops stale entries; the previous version is kept as `USER.md.bak` or `MEMORY.md.bak`.
- A conversation is one session. After `session.idle_timeout_minutes` (default 25) of silence it ends and is summarized. Summaries from the last `session.summary_window_hours` (default 36) are part of the prompt.
- Older conversations are reachable through `session_search`, which searches the summaries and the conversation text (not tool output), optionally within a date range. Ask "what did we talk about last month about the trip?".
- Sessions older than `session.retention_days` (default 180) are deleted completely, transcript and summary. This runs at startup and once a day.
- Every message you send is stamped with the local time, so Nova always knows the date and time.

## Stage

The stage page at `http://<host>:8765/stage` shows the character, speaks replies, and shows captions and cards. Each open stage page is a device with a name (set on the device, default "Stage"; names need not be unique). A reply plays only on the device that started the turn.

- `?client=app` selects the tablet layout that the Android app loads. Without it the page shows the desktop layout: the same stage in a resizable frame, with push-to-talk (also the space bar), a text box whose replies are spoken on this device, an orientation and size preview, the event log, and turn timings. `?client=app` also works in a desktop browser for testing.
- Device settings (device name, framing per orientation, card timeout, theme) are stored in the browser. They are in the side panel on the desktop layout; on the app layout a long press on the stage opens them. Framing defaults come from the character pack.
- The microphone needs a secure context: `localhost` or HTTPS. Without HTTPS, tunnel the port and open `http://localhost:8765/stage`, for example `ssh -L 8765:localhost:8765 nas.local`. Otherwise the panel says why the mic is off and the text box still works.
- With `WS_TOKEN` set, the page asks for the token.

## Reminders and timers

Ask Nova by voice: a one-off reminder ("remind me at 3pm to call the bank", "in 20 minutes"), a repeating one (times of day, optionally on certain weekdays), or a timer ("5 minutes for the stove"). Several timers can run at once; tap a timer on the stage to see what it is for, add time, or cancel it. An important reminder works like a timer: at its time the alarm card rings (with the ring video, if any) and Nova says it, until Done or Snooze, or for 10 minutes. Changes are made by voice as well; the settings page's Reminders and timers card lists them and can cancel one. Calendar events become reminders through the [calendar scan](backend.md#calendar-scan).

- Stored in `data/reminders.json`, which is readable and can be edited by hand; a hand edit shows up on the stages within a minute. A broken file is reported on the settings page and never overwritten.
- One stage speaks a reminder: the last used tablet app stage, else the tablet that connected last; a browser stage speaks only when no tablet app is connected. Every stage shows the reminder card. A reminder waits until a running conversation ends and its reply has finished playing. A timer rings at once, even if the LLM is down; its fixed line follows once the stage is free. The ring pauses while you talk and while a reply plays.
- Confirming a reminder: tap Got it or anywhere on the card on any stage, any time while the card shows. On the speaking stage, saying anything after the wake word, replying in the follow-up window (sound without words does not count), or tapping to stop Nova while she tells it also confirms, from the start of the turn until 2 minutes after it ends. Snooze 10 min snoozes it instead.
- Not confirmed (normal reminders): Nova tries again every 5 minutes, 4 tries in all (at 0, 5, 10 and 15 minutes). After the 4th, a phone notification is sent through Home Assistant. The reminder then counts as told. If the phone notification cannot be sent (no Home Assistant, not connected, a failure), the reminder keeps trying every 5 minutes.
- An important reminder or a timer whose alarm rings 10 minutes without Done or Snooze also sends the phone notification once.
- Phone notification settings are in the Home Assistant section: Phone notification picks the notify service (the list comes from Home Assistant), the checkboxes under "Sound through Do Not Disturb (high priority) for" choose which notifications get high priority (Important reminders and Timers are on by default, Other reminders off), and Send test notification sends one normal and one high priority notification.
- Reminder pictures: upload GIF, WebP, PNG, JPG, MP4 or WebM files (up to 50 MB each) under Reminder pictures on the settings page. They are stored in `data/reminder-media/` and one is picked at random for each reminder card; videos are muted and looped. With none uploaded, the card has no picture.
- Every stage shows an alarm card with Done and Snooze 10 min. An alarm stops by itself after 10 minutes.
- Ring sounds and videos: upload MP3, OGG, WAV, M4A, MP4 or WebM files (up to 50 MB each) under Ring sounds and videos on the settings page. They are stored in `data/alarm-media/` and one is picked at random for each ring. With none uploaded, a built-in beep plays.

## Quiet mode

For meetings: while quiet mode is on, Nova does not speak up on her own. Swipe left from the right edge of the stage (or click the thin handle on a browser stage) to open Quick settings, then turn on Quiet mode for 30 minutes, 1 or 2 hours, or until you turn it off. You can also ask Nova ("quiet until 3", "quiet for an hour", "you can talk again"). A moon pill at the top of the stage shows it is on and until when; tap it to open Quick settings.

- Reminders still show their card, without speech, and the tablet screen turns on for it. Tap it to confirm as usual. Not confirmed, it goes to the phone on the same schedule as above.
- Timers and important reminders show the alarm card with one soft chime instead of the ring (a ring video plays muted). Nova does not say timers or important reminders. A ring nobody stops still goes to the phone after 10 minutes.
- Talking to Nova works as usual, with spoken replies.
- When quiet mode ends, Nova briefly says what went to the phone meanwhile, if anything.
- Stored in `data/quiet.json` (on, end time, and what went to the phone); a hand edit shows up within a minute.

## Camera

Ask "what's this?" or "look at what I'm holding": Nova calls the `look` tool, the stage shows "Hold it up to the camera" with a 3 second countdown and a glow around the screen edge, and the tablet takes one photo with the front camera and one with the back. Small Front and Back thumbnails show while she answers.

- Only for turns from the tablet app with the Camera switch on in the tablet settings (default on). Browser pages never get the camera.
- Photos are never written to disk on the tablet or the server, and are removed from the conversation after the turn.
- The model must accept images. If it does not, Nova says her current model cannot see images, and `look` is not offered again for the rest of the session.
- The app asks for the camera permission once. If it was denied, the settings sheet says so under the Camera switch; allow it in Android settings for Companion.
