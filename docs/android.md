# Android app

The app in `android/` turns an Android tablet (Android 14 or newer) into the voice stage. It listens for the wake phrase on the tablet, streams what you say to the backend, and shows the stage page full screen. It runs as a foreground service with a "Nova is listening" notification, also while another app is open.

Signed release APKs are attached to each [release](https://github.com/mintypack/assist-companion/releases). A debug build from source and a release APK have different signatures, so switching between them needs one uninstall.

## Build from source

Needs a JDK (17 or newer) and the Android SDK, with `android/local.properties` holding `sdk.dir=<path to the SDK>`.

1. Fetch the native library and models (checked by SHA-256): `android/scripts/fetch-native.sh`
2. Pair the tablet once (below).
3. Build and install: `cd android && ./gradlew installDebug`

## Pair the tablet (once)

1. On the tablet: Settings > About tablet > Software information, tap "Build number" 7 times (enter the PIN if asked) to unlock Developer options.
2. Settings > Developer options: turn on "Wireless debugging". The tablet and the PC must be on the same Wi-Fi.
3. Tap "Wireless debugging" > "Pair device with pairing code". It shows an IP:port and a 6-digit code. On the PC run `adb pair <IP:port> <code>`.
4. Close the pairing dialog. The Wireless debugging screen shows another IP:port under "IP address and port". On the PC run `adb connect <that IP:port>`. `adb devices` now lists the tablet.

After a tablet restart, Wireless debugging may need to be turned on again and `adb connect` run again (the port changes); pairing is kept.

## First run

1. Open Companion on the tablet. Enter the backend address, for example `http://192.168.1.20:8765`, and tap Check. It fetches `/api/stage/character` and shows the error if that fails.
2. Allow the permissions it asks for (see below).
3. When Android opens "Display over other apps", turn the switch on for Companion, then go back.
4. The stage opens full screen.

A wrong address is fixed later in the long-press settings sheet (Tablet section). If the stage page cannot load at all, the screen says so; long-press that message to change the address.

## Permissions

| Permission | Why |
|---|---|
| Microphone | Hears the wake phrase and your request. Audio leaves the tablet only after a wake phrase or double tap (or in the follow-up window once you speak). |
| Notifications | Shows the "Nova is listening" notification and the alert when the stage cannot be opened. The app works without it. |
| Display over other apps | Lets the wake phrase bring the stage to the front from another app or a dark screen, and lets kiosk mode open the stage after boot. Without it, the app hears you but posts a notification instead of starting a turn. |
| Camera | Takes the photos for the `look` tool. Asked once by the stage; the app works without it. |
| Ignore battery optimization | Asked only when kiosk mode is turned on, so Android does not stop the listening service. |

Network access, the foreground service, starting on boot, the screen wake lock and the audio mode switch are granted automatically at install.

The backend is reached over plain `http` on the home network, so the app allows unencrypted traffic. The stage WebView only shows pages from the configured backend address.

## Using it

1. Say the wake phrase (for example "hey Nova"), then your request; one breath is fine. Or double-tap the stage and speak.
2. After the reply, a follow-up window takes another request without the wake phrase.
3. A short tap on the stage stops a reply, or closes the follow-up window (the sound bars after a reply). A tap right after the wake phrase cancels that request. A double tap always means "stop whatever is happening, then listen".
4. A long press opens the settings sheet.

A short chime plays when the wake phrase is heard and the tablet starts listening (not in the follow-up window): the built-in soft two-tone chime, or the custom one from the settings page (see [Wake chime](characters.md#wake-chime)). It plays on the media stream, so it also sounds during Do Not Disturb, at the media volume. The microphone may pick up the chime, so a faint artifact can reach the transcript.

The notification says "No wake phrase set" when the backend sends no wake phrases; then only taps and the follow-up window start turns.

## Tablet settings

The Tablet section of the settings sheet.

| Setting | Default |
|---|---|
| Backend address | empty, set at first run |
| Access token | empty |
| Follow-up window | 6 s |
| Longest request | 15 s |
| Pause that ends a request | 1 s |
| Wake sensitivity | normal |
| Chime when listening | on |
| Camera | on |
| Screen off after | never (the stage keeps the screen on) |
| Kiosk mode | off |
| Listen while talking (experimental) | off |

Longest request and Pause that ends a request set how long the tablet listens:

- A request ends after a pause of that length (0.3 to 3 s). A longer pause gives you time to think mid-sentence, but every reply starts that much later.
- A request is cut off at the longest request length, counted from when you start speaking (5 to 50 s). What you said up to then is sent and answered; the rest is lost.
- If nothing is said within 5 seconds of the wake phrase, the tablet stops listening.
- A change applies from the next request.

Listen while talking keeps listening for the wake phrase during a reply, so the wake phrase interrupts it. From the start of a reply until the follow-up window ends, the app records through the echo canceller and puts the tablet in call audio mode, then restores the earlier audio mode. Replies may sound quieter or thinner, and the recorder restarts briefly when the reply starts playing and again when the turn is over. Turned off mid-turn, it stays in effect until that turn is over.

## Screen

While the stage is in front the screen stays on. With "Screen off after" set, the app stops holding the screen on after that many minutes without a turn, and Android's own screen timeout then turns the screen off. Set Settings > Display > Screen timeout short (for example 30 seconds) so this happens soon after. The wake phrase turns the screen back on and brings the stage up, also over the lock screen.

## Kiosk mode

Off by default. When on, the stage opens after the tablet boots (this needs "Display over other apps"), and the app asks to be left out of battery optimization; accept it. The home button still works and the app does not pull itself back, except when it hears the wake phrase. There is no lock-task mode.

## Test results

Tablet: Galaxy Tab A9+, Android 16.

Verified:

- Wake phrase detection
- Wake chime, also during Do Not Disturb
- A question in one breath after the wake phrase
- Follow-up window
- Tap to stop a reply
- Tap to close the follow-up window
- Tap or silence after the wake phrase ends listening
- Listen while talking: "hey Nova" during a reply stops her and listens
- Reboot with kiosk mode on: the stage opens by itself

Not yet verified:

- Listen while talking: whether she ever interrupts herself over several long replies
- With the TV on in the room
- Waking from a dark screen and from another app
- Speaking from 3 to 4 m away
- Idle overnight
- Reminders, a timer while the screen is off: the screen wakes, the card rings and the line is spoken
- Reminders while the stage app is in the background
- "Snooze it" answered in the follow-up window after a reminder
- Done on the alarm card
- Backend restart while an alarm rings: it still rings after reconnecting
- Whether the screen timeout turns the screen off while an alarm rings
- Whether a ring video plays with sound in the WebView (autoplay needs a user gesture) or falls back to the beep
- Done pressed while the tablet is offline: it silences at once and is sent on reconnect
- Reminder card readable and tappable from 3 to 4 m
- Reminder picture as GIF and as video plays in the WebView (video muted and looped)
- Reminder confirmed by words after the wake word, and by a reply in the follow-up window, on the speaking stage
- TV or radio sound in the follow-up window after a reminder does not confirm it
- Reminder confirmed by tapping to stop Nova during the reminder
- Phone notification, normal vs high priority, with phone Do Not Disturb on
- Reminder card shown on a second stage while the tablet speaks
- Quiet mode: edge swipe opens Quick settings (and does not open the tablet settings or skip a song), a reminder shows silently and wakes the screen, a timer chimes once, the summary after a phone send

## Debugging

- Logs: `adb logcat -s CompanionWake CompanionService CompanionAudio StageActivity`. Each wake phrase detection is logged with the tag `CompanionWake`.
- In debug builds the stage page can be inspected from Chrome on the PC at `chrome://inspect`.
- In debug builds the level of the audio the wake word engine hears is logged once a second with the tag `CompanionAudio`. To save the last 10 s of it (it can be saved again, the audio is kept), use the adb shell, which holds the DUMP permission the broadcast requires: `adb shell am broadcast -a io.github.mintypack.companion.DUMP_AUDIO -p io.github.mintypack.companion`, then `adb exec-out run-as io.github.mintypack.companion cat cache/mic-dump.wav > mic-dump.wav`.
