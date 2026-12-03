// Mirrors docs/protocol.md. Update both together.

export type ServerState = "idle" | "listening" | "thinking" | "working";
export type VisualState = ServerState | "speaking";
export type FramingName = "full" | "knees" | "bust";

export interface Hello {
  type: "hello";
  device?: string;
  stage?: boolean;
  app?: boolean;
  token?: string;
}

export interface TextMessage {
  type: "text";
  text: string;
}

export interface Cancel {
  type: "cancel";
}

export interface AudioStart {
  type: "audio_start";
  sample_rate: 16000;
}

export interface AudioEnd {
  type: "audio_end";
}

// Done and snooze answer a ringing item; cancel and add_time change a running one; seen confirms
// a delivering reminder, which snooze also answers.
export type ReminderAction =
  | { type: "reminder_action"; id: string; action: "done" | "snooze" | "cancel" | "seen" }
  | { type: "reminder_action"; id: string; action: "add_time"; minutes: number };

// A touch on the music widget, for the player of the last media message.
export type MediaAction =
  | { type: "media_action"; action: "play_pause" | "next" | "previous" }
  | { type: "media_action"; action: "volume"; level: number };

// The quick settings switch: quiet mode on for minutes (absent: until turned off), or off.
export interface QuietSet {
  type: "quiet_set";
  on: boolean;
  minutes?: number;
}

export type ClientMessage =
  | QuietSet
  | Hello
  | TextMessage
  | Cancel
  | AudioStart
  | AudioEnd
  | ReminderAction
  | MediaAction;

export interface StateMessage {
  type: "state";
  state: ServerState;
}

export interface ReplyText {
  type: "reply_text";
  delta: string;
}

export interface ToolMessage {
  type: "tool";
  name: string;
  status: "start" | "done" | "error";
}

export interface TableData {
  columns: string[];
  rows: (string | number)[][];
  highlight?: number[];
}

export interface ListItem {
  text: string;
  detail?: string | null;
  done?: boolean | null;
}

export interface ListData {
  items: ListItem[];
}

interface CardBase {
  type: "card";
  id: string;
  title: string;
  subtitle: string | null;
  text: string;
}

export interface TableCard extends CardBase {
  card_type: "table";
  data: TableData;
}

export interface ListCard extends CardBase {
  card_type: "list";
  data: ListData;
}

export type CardMessage = TableCard | ListCard;

export interface ErrorMessage {
  type: "error";
  message: string;
}

// A setup hint (for example voice not configured), shown calmly rather than as an error.
export interface NoticeMessage {
  type: "notice";
  message: string;
}

export interface Segment {
  type: "segment";
  id: number;
  text: string;
  emotion: string;
  cards: string[];
  sample_rate: number;
  audio: boolean;
}

export interface SegmentEnd {
  type: "segment_end";
  id: number;
}

export interface Stop {
  type: "stop";
}

export interface StandDown {
  type: "stand_down";
}

export interface Timing {
  type: "timing";
  stt_ms: number | null;
  first_token_ms: number | null;
  first_audio_ms: number | null;
  total_ms: number | null;
}

export interface Transcript {
  type: "transcript";
  text: string;
}

export interface RepeatInfo {
  times: string[];
  days: string[];
}

export interface ReminderItem {
  id: string;
  kind: "reminder" | "timer";
  text: string;
  due: string;
  repeat: RepeatInfo | null;
  important: boolean;
  status: "pending" | "snoozed" | "ringing";
  // When the item was made; a timer's progress runs from here to due.
  created: string;
  // The backend is telling this reminder and waits for a confirmation or the phone step.
  delivering: boolean;
}

export interface RemindersMessage {
  type: "reminders";
  now: string;
  items: ReminderItem[];
}

export interface AlarmMessage {
  type: "alarm";
  id: string;
}

export interface CharacterMessage {
  type: "character";
  id: string;
}

export interface MediaCan {
  pause: boolean;
  next: boolean;
  previous: boolean;
  volume: boolean;
}

// The now-playing state of the shown Home Assistant media player.
export interface MediaPlayer {
  type: "media";
  state: "playing" | "paused";
  entity: string;
  title: string | null;
  artist: string | null;
  album: string | null;
  art: string | null;
  duration: number | null;
  position: number | null;
  position_at: string | null;
  volume: number | null;
  source: string | null;
  // Only when paused.
  paused_since?: string;
  can: MediaCan;
}

// Nothing to show; no other fields.
export interface MediaNone {
  type: "media";
  state: "none";
}

export type MediaMessage = MediaPlayer | MediaNone;

// Quiet mode: Nova does not speak up on her own. until is null without an end time.
export interface QuietMessage {
  type: "quiet";
  on: boolean;
  until: string | null;
}

// The app is about to take photos: the page counts down so the owner can hold something up.
export interface LookMessage {
  type: "look";
  id: string;
  countdown_s: number;
}

// The look was cancelled or timed out; the page drops the countdown.
export interface LookCancel {
  type: "look_cancel";
  id: string;
}

// A reminder card is shown without speech; only the Android app acts on it.
export interface ShowStageMessage {
  type: "show_stage";
}

export type ServerMessage =
  | StateMessage
  | ReplyText
  | ToolMessage
  | CardMessage
  | ErrorMessage
  | NoticeMessage
  | Segment
  | SegmentEnd
  | Stop
  | StandDown
  | Timing
  | Transcript
  | RemindersMessage
  | AlarmMessage
  | CharacterMessage
  | MediaMessage
  | QuietMessage
  | LookMessage
  | LookCancel
  | ShowStageMessage;

export interface Framing {
  landscape: FramingName;
  portrait: FramingName;
  knees: number;
  bust: number;
}

export interface Live2DAction {
  motion: string | null;
  expression: string | null;
}

export interface SpriteAvatar {
  kind: "sprites";
  sheet: string;
  framing: Framing;
}

export interface Live2DAvatar {
  kind: "live2d";
  model: string;
  states: Partial<Record<VisualState, Live2DAction>>;
  emotions: Record<string, Live2DAction>;
  framing: Framing;
}

export interface VrmAction {
  expression: string | null;
  animation: string | null;
}

// Cut lines come from the model's bones, so only the choice per orientation is set.
export interface VrmFraming {
  landscape: FramingName;
  portrait: FramingName;
}

export interface VrmAvatar {
  kind: "vrm";
  model: string;
  states: Partial<Record<VisualState, VrmAction>>;
  emotions: Record<string, VrmAction>;
  framing: VrmFraming;
}

export type AvatarInfo = SpriteAvatar | Live2DAvatar | VrmAvatar;

// Payload of GET /api/stage/character
export interface CharacterInfo {
  id: string;
  name: string;
  emotions: string[];
  avatar: AvatarInfo | null;
  wake: { text: string; tokens: string }[];
}
