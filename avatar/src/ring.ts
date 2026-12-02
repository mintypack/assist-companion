export interface RingControl {
  // chime: in quiet mode, play the quiet chime once; ignored otherwise.
  start(chime?: boolean): void;
  stop(): void;
  // Pauses the ring while a turn runs or a reply plays; it resumes after pause(false) if it still runs.
  pause(paused: boolean): void;
  // The looping ring video once it shows a frame, for the alarm card to show.
  videoElement(): HTMLVideoElement | null;
  // Quiet mode: no ring sound, the media plays muted.
  setQuiet(quiet: boolean): void;
}

// What the built-in beep needs from the audio output.
export interface ToneOut {
  now(): number;
  tone(frequency: number, at: number, duration: number, gain?: number): void;
}

const MEDIA_LIST_URL = "/api/stage/alarm-media";
const VIDEO_FILE = /\.(mp4|webm)$/i;
// A 1x1 transparent GIF; without a poster Android WebView draws a play icon until the first frame.
const BLANK_POSTER =
  "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
const BEEP_FREQUENCY = 880;
const BEEP_SECONDS = 0.15;
const BEEP_GAP_SECONDS = 0.1;
const BEEP_PERIOD_MS = 1000;
// Two soft falling tones; the wake chime rises, so the two are not confused.
const QUIET_CHIME = [784, 523];
const CHIME_SECONDS = 0.2;
const CHIME_GAP_SECONDS = 0.05;
// Half the beep's level.
const CHIME_GAIN = 0.15;

export async function fetchMediaList(url: string = MEDIA_LIST_URL): Promise<string[]> {
  try {
    const response = await fetch(url);
    if (!response.ok) return [];
    const body = (await response.json()) as { files?: unknown };
    if (!Array.isArray(body.files)) return [];
    return body.files.filter((file): file is string => typeof file === "string");
  } catch {
    return [];
  }
}

// Loops a random file from the alarm media folder, or a beep pattern when there is none
// or it cannot play (for example autoplay blocked before a user gesture).
export class Ring implements RingControl {
  private running = false;
  private paused = false;
  // Bumped on each start and stop so a late media list from an earlier start is dropped.
  private generation = 0;
  private media: HTMLMediaElement | null = null;
  // Set once the media has started playing, so the card never shows an empty video box.
  private mediaPlaying = false;
  private beepTimer: ReturnType<typeof setInterval> | null = null;
  // The ring beeps (no media, or the media failed), whether or not quiet mode silences it.
  private beeping = false;
  private quiet = false;

  constructor(
    private readonly out: ToneOut,
    private readonly listMedia: () => Promise<string[]> = () => fetchMediaList(),
  ) {}

  start(chime = false): void {
    if (this.running) return;
    this.running = true;
    if (this.quiet && chime) this.chime();
    const generation = ++this.generation;
    void this.listMedia().then((files) => {
      if (generation !== this.generation) return;
      const file = files[Math.floor(Math.random() * files.length)];
      if (file === undefined) this.useBeep();
      else this.startMedia(file);
    });
  }

  stop(): void {
    this.running = false;
    this.generation++;
    this.beeping = false;
    this.stopMedia();
    this.stopBeep();
  }

  setQuiet(quiet: boolean): void {
    if (quiet === this.quiet) return;
    this.quiet = quiet;
    if (this.media !== null) this.media.muted = quiet;
    if (quiet) this.stopBeep();
    else if (this.beeping) this.startBeep();
  }

  pause(paused: boolean): void {
    if (paused === this.paused) return;
    this.paused = paused;
    if (this.media === null) return;
    if (paused) this.media.pause();
    else this.playMedia();
  }

  videoElement(): HTMLVideoElement | null {
    if (!this.mediaPlaying) return null;
    return this.media instanceof HTMLVideoElement ? this.media : null;
  }

  private startMedia(file: string): void {
    const media = VIDEO_FILE.test(file)
      ? Object.assign(document.createElement("video"), { playsInline: true, poster: BLANK_POSTER })
      : document.createElement("audio");
    media.loop = true;
    media.muted = this.quiet;
    media.src = file;
    media.addEventListener("error", () => this.fallBack(media));
    media.addEventListener("playing", () => {
      if (media === this.media) this.mediaPlaying = true;
    });
    this.media = media;
    if (!this.paused) this.playMedia();
  }

  private playMedia(): void {
    const media = this.media;
    if (media === null) return;
    media.play().catch(() => this.fallBack(media));
  }

  // The media failed to load or play: beep instead, unless that media is already gone.
  private fallBack(media: HTMLMediaElement): void {
    if (media !== this.media) return;
    this.stopMedia();
    this.useBeep();
  }

  // Ring with the beep from now on; it sounds only outside quiet mode.
  private useBeep(): void {
    this.beeping = true;
    if (!this.quiet) this.startBeep();
  }

  private chime(): void {
    const at = this.out.now();
    QUIET_CHIME.forEach((frequency, index) => {
      const start = at + index * (CHIME_SECONDS + CHIME_GAP_SECONDS);
      this.out.tone(frequency, start, CHIME_SECONDS, CHIME_GAIN);
    });
  }

  private stopMedia(): void {
    const media = this.media;
    if (media === null) return;
    this.media = null;
    this.mediaPlaying = false;
    media.pause();
    media.removeAttribute("src");
    media.load();
    media.remove();
  }

  private startBeep(): void {
    if (this.beepTimer !== null) return;
    this.beep();
    this.beepTimer = setInterval(() => this.beep(), BEEP_PERIOD_MS);
  }

  private stopBeep(): void {
    if (this.beepTimer !== null) clearInterval(this.beepTimer);
    this.beepTimer = null;
  }

  // Two short tones, skipped while paused.
  private beep(): void {
    if (this.paused) return;
    const at = this.out.now();
    this.out.tone(BEEP_FREQUENCY, at, BEEP_SECONDS);
    this.out.tone(BEEP_FREQUENCY, at + BEEP_SECONDS + BEEP_GAP_SECONDS, BEEP_SECONDS);
  }
}
