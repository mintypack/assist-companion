# Characters

Character packs, the three avatar kinds, per-character settings, wake phrases and the wake chime.

## Character packs

A character pack is a folder `characters/<id>/` with `character.yaml`, `persona.md`, and an `avatar/` folder for art; only `avatar/` is served over HTTP. The config's `character` picks the active pack. `character.yaml` holds:

- `name`, `voice` (the TTS voice for this character, optional) and `wake_phrases`.
- `emotions`: emotion tags the model may use, for example `[joy, surprise, sad, embarrassed]`. `neutral` is implied.
- `avatar.kind`: `sprites`, `live2d` or `vrm`, with the fields below.
- `avatar.framing`: the default framing per orientation (`landscape`, `portrait`: `full`, `knees` or `bust`). Sprites and Live2D also set the cut points `knees` and `bust`, as fractions of the model's height from the top; VRM takes them from the model's bones.

The repo ships one pack, the pixel-art Nova (`examples/characters/default`).

## Sprites

`avatar.sheet` is the path, inside `avatar/`, to an Aseprite JSON export (array or hash form, with frame tags), with its image next to it.

- Tags name states: `idle` (plus `idle-*` variants, picked at random), `listening`, `thinking`, `working`, `speaking`. `speaking` has three frames in order, mouth closed, half and open, picked from the audio level.
- Emotion variants are `<state>.<emotion>`, for example `speaking.joy`.
- Fallbacks: `<state>.<emotion>`, then `<state>`, then `working` to `thinking`, then `idle`. A pack with only `idle` and `speaking` works.
- `cd avatar && npm run sprite-preview` opens a preview page for checking a sheet's states and emotions.

## Live2D

`avatar.model` is the path, inside `avatar/`, to a Cubism 4 `*.model3.json`.

- `avatar.states` and `avatar.emotions` map a state or emotion to a `motion` group (a random motion of the group plays) and/or an `expression` name. The `idle` motion group becomes the model's idle rotation; `working` falls back to `thinking`. An emotion's expression wins over the state's; `neutral` (or an emotion without an expression) falls back to the state's expression, and the expression is reset when the state has none.
- Cubism Core is loaded at runtime from Live2D's server, never bundled, so a Live2D stage needs internet access on first load.
- No Live2D model ships with this repo. Bring your own, under its license.

## VRM

`avatar.model` is the path, inside `avatar/`, to a `.vrm` file (VRM 0.x or 1.0).

- The character always moves: breathing, sway, blinking, glances, idle faces, a lean while listening, a thoughtful pose while thinking, small gestures and varied mouth shapes while speaking, and a short body reaction per emotion (joy, sad, surprise, angry, embarrassed). Models without some bones still work; those bones are skipped.
- `avatar.states` and `avatar.emotions` optionally map a state or emotion to `expression` (a VRM expression name such as `happy`, `sad`, `relaxed`, `surprised`, `angry`, or a custom one in the model) and `animations` (a list of `.vrma` files inside `avatar/`). A state with several animations cycles through them at random; an emotion plays one once, then returns to the state's motion. Without animations, the built-in motion is used.
- Emotions map to expressions by default (joy to happy, surprise to surprised, sad to sad, angry to angry, embarrassed to relaxed). `expression: neutral` turns one off.
- Framing is fitted to the model's own size and bones, so chibi and small models frame like full-size ones.
- `cd avatar && npm run fbx2vrma -- <in.fbx or folder> <out folder>` converts Mixamo animations (exported "Without Skin") to `.vrma`. Mixamo files must stay private: do not commit or share them.
- No VRM model ships with this repo. Bring your own, under its license.

## Per-character settings and switching

- The settings page's Characters section has a card per installed pack with Voice, Wake phrases and Personality. Each is an optional override saved under `characters.<id>` in the config; empty means the pack's value. Pack files are never edited, so updating a pack keeps your changes.
- Voice resolves as the character's override, then the pack's `voice`, then `tts.voice`.
- Say "switch to Hiyori": the switch happens after the current reply, and the new character continues the same conversation. All tablets and stages change character. A broken pack or one without wake phrases cannot be switched to, and a failed switch falls back to the previous character.
- Memory is shared by all characters.

## Wake phrases

The tablet listens for the active character's wake phrases: the pack's `wake_phrases`, or the ones set for that character in the settings page's Characters section. Up to 5 per character.

- Each phrase is 1 to 4 words of letters a to z and apostrophes, lowercased on load. Duplicates are rejected.
- The backend converts each phrase to keyword spotter tokens and sends them with the character at `GET /api/stage/character`, so the tablet needs no tokenizer.
- Tablets pick up a change within a minute, and at once after a character switch.
- The wake word model only knows English words. Made-up names may not be spotted in any spelling; use a phrase made of common words if detection fails.

## Wake chime

The settings page's General section has a Wake chime card for replacing the tablet's built-in two-tone chime with your own sound: WAV, MP3 or OGG, up to 2 seconds and 1 MB. One sound serves every tablet. It is stored in `data/` and applies at once, without Save. Tablets download it within a minute, keep it cached, and fall back to the built-in chime if they cannot get or play it. Use built-in removes the custom sound.
