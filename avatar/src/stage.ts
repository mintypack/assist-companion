import { WebAudioOut } from "./audio-out";
import type { LookEvent } from "./bridge";
import { el } from "./dom";
import { characterArea, effectiveFraming, orientation } from "./layout";
import { SegmentPlayer } from "./player";
import type {
  CharacterInfo,
  MediaAction,
  QuietSet,
  ReminderAction,
  Segment,
  ServerMessage,
  ServerState,
} from "./protocol";
import { createRenderer } from "./renderers/index";
import type { Area, Renderer } from "./renderers/types";
import { Ring } from "./ring";
import { Captions } from "./ui/captions";
import { CardHost } from "./ui/cards";
import { Effects } from "./ui/effects";
import { type LookActions, LookOverlay } from "./ui/look";
import { MusicPanel } from "./ui/music";
import { QuietPanel } from "./ui/quiet";
import { ReminderBoard } from "./ui/reminders";
import type { DeviceSettings } from "./ui/settings";
import { visualState } from "./visual-state";

export interface StageOptions {
  // Sends a client message, for the alarm card's Done and Snooze, the music widget and the
  // quiet mode switch.
  send?: (message: ReminderAction | MediaAction | QuietSet) => void;
  // Tells the Android app where the camera preview goes and about the Switch and Cancel taps.
  look?: LookActions;
}

const TICK_MS = 1000;

// The character with its captions, state effects and cards, driven by server messages.
export class Stage {
  private readonly out = new WebAudioOut();
  private readonly player: SegmentPlayer;
  private readonly captions = new Captions();
  private readonly effects = new Effects();
  private readonly cards: CardHost;
  private readonly ring = new Ring(this.out);
  private readonly reminders: ReminderBoard;
  private readonly music: MusicPanel;
  private readonly quiet: QuietPanel;
  private readonly look: LookOverlay;
  private readonly characterHost = el("div", { class: "character" });
  private readonly overlay = el("div", { class: "overlay" });
  private readonly cardArea = el("div", { class: "card-area" });
  private renderer: Renderer | null = null;
  private server: ServerState = "idle";
  private emotion = "neutral";
  private lipSyncFrame = 0;
  private playbackActive = false;
  private ringPaused = false;
  // The native app sends a mic level while it listens, also in the follow-up window after a reply.
  private micLevelShown = false;
  private playbackListener: ((event: "started" | "drained") => void) | null = null;

  constructor(
    private readonly host: HTMLElement,
    info: CharacterInfo,
    private settings: DeviceSettings,
    options: StageOptions = {},
  ) {
    this.player = new SegmentPlayer(this.out, {
      onStart: (seg) => this.onSegmentStart(seg),
      onDrained: () => this.onDrained(),
    });
    this.cards = new CardHost(this.cardArea, () => this.resize());
    this.look = new LookOverlay(
      options.look ?? { rect: () => {}, switch: () => {}, cancel: () => {} },
    );
    host.classList.add("stage");
    this.overlay.append(this.effects.element, this.captions.element);
    this.music = new MusicPanel({ send: options.send ?? (() => {}) });
    host.append(this.characterHost, this.overlay, this.music.element, this.cardArea);
    this.reminders = new ReminderBoard(host, {
      send: options.send ?? (() => {}),
      ring: this.ring,
      onAlarmChange: () => this.resize(),
    });
    this.quiet = new QuietPanel({ send: options.send ?? (() => {}) });
    host.append(this.quiet.element, this.look.element);
    setInterval(() => {
      this.reminders.tick();
      this.music.tick();
    }, TICK_MS);
    new ResizeObserver(() => this.resize()).observe(host);
    this.updateVisual();
    void this.loadRenderer(info);
  }

  // Browsers keep audio suspended until a user gesture calls this.
  resumeAudio(): Promise<void> {
    return this.out.resume();
  }

  setSettings(settings: DeviceSettings): void {
    this.settings = settings;
    this.resize();
  }

  // Stop local playback as a server stop does when the turn is busy or audio is playing.
  // While listening with the mic level shown (the follow-up window, or right after the wake phrase)
  // the bars go at once; the app closes the window or cancels that utterance.
  // Returns whether there was anything to interrupt.
  interrupt(): boolean {
    if (this.server !== "idle" || this.playbackActive) {
      this.handle({ type: "stop" });
      return true;
    }
    if (this.micLevelShown) {
      this.setMicLevel(null);
      return true;
    }
    return false;
  }

  // Reports "started" when each segment starts playing and "drained" each time the queue empties.
  onPlayback(listener: (event: "started" | "drained") => void): void {
    this.playbackListener = listener;
  }

  // Mic level for the listening bars, or null when no mic is running.
  setMicLevel(level: number | null): void {
    this.micLevelShown = level !== null;
    this.effects.setMicLevel(level);
    this.syncMusic();
    this.syncRing();
  }

  handle(m: ServerMessage): void {
    switch (m.type) {
      case "state":
        if (this.server === "idle" && (m.state === "listening" || m.state === "thinking")) {
          this.newTurn();
        }
        this.server = m.state;
        if (m.state === "idle") this.look.clear();
        break;
      case "tool":
        if (m.status === "start") this.effects.setTool(m.name);
        break;
      case "card":
        this.cards.add(m);
        break;
      case "segment":
        this.player.segment(m);
        break;
      case "segment_end":
        this.player.segmentEnd(m.id);
        break;
      case "transcript":
        this.captions.transcript(m.text);
        break;
      case "stop":
        this.stopPlayback();
        break;
      case "error":
        this.captions.error(m.message);
        break;
      case "notice":
        this.captions.notice(m.message);
        break;
      case "reminders":
        this.reminders.update(m);
        break;
      case "media":
        this.music.update(m);
        break;
      case "quiet":
        this.ring.setQuiet(m.on);
        this.quiet.update(m);
        break;
      case "stand_down":
        this.stopPlayer();
        this.server = "idle";
        break;
    }
    this.updateVisual();
  }

  // The app's camera look changed: countdown, photo taken, or ended.
  lookEvent(event: LookEvent): void {
    this.look.update(event);
  }

  // The socket dropped: no segment_end or idle will arrive for the current turn.
  disconnected(): void {
    this.reminders.disconnected();
    this.music.disconnected();
    this.quiet.disconnected();
    this.look.clear();
    this.stopPlayback();
    this.server = "idle";
    this.updateVisual();
  }

  binary(data: ArrayBuffer): void {
    this.player.audio(data);
  }

  // Recompute the character area from the host size and the card on screen.
  resize(): void {
    const width = this.host.clientWidth;
    const height = this.host.clientHeight;
    if (width === 0 || height === 0) return;
    const orient = orientation(width, height);
    // The alarm card takes the card's place and hides any info card behind it.
    const alarm = this.reminders.alarmShown;
    const card = this.cards.visible || alarm;
    const area = characterArea({ width, height }, card);
    const framing = effectiveFraming(orient, card, this.settings.framing[orient]);
    this.host.classList.toggle("portrait", orient === "portrait");
    this.host.classList.toggle("landscape", orient === "landscape");
    this.host.classList.toggle("with-card", card);
    this.host.classList.toggle("with-alarm", alarm);
    placeOverlay(this.overlay, area);
    this.renderer?.setFrame(area, framing);
  }

  private async loadRenderer(info: CharacterInfo): Promise<void> {
    if (info.avatar === null) {
      this.showError(`${info.name} has no avatar`);
      return;
    }
    let renderer: Renderer;
    try {
      renderer = await createRenderer(info.avatar.kind, this.characterHost);
    } catch (error) {
      this.showError(errorText(error));
      return;
    }
    try {
      await renderer.load(info);
    } catch (error) {
      renderer.destroy();
      this.showError(errorText(error));
      return;
    }
    this.renderer = renderer;
    renderer.setEmotion(this.emotion);
    this.updateVisual();
    this.resize();
  }

  private showError(text: string): void {
    this.host.append(el("div", { class: "stage-error", text }));
  }

  private stopPlayback(): void {
    // No drain follows a stop, so the card timeout starts here; with nothing
    // playing the drain already started it, or no card is shown.
    const wasPlaying = this.player.playing;
    this.stopPlayer();
    this.captions.clear();
    if (wasPlaying) this.cards.scheduleTimeout(this.settings.cardTimeout);
    this.setEmotion("neutral");
  }

  private newTurn(): void {
    this.stopPlayer();
    this.cards.clear();
    this.captions.clear();
    this.setEmotion("neutral");
  }

  // Stop the player; no drain follows, so report one if playback was active.
  private stopPlayer(): void {
    this.player.stop();
    this.endPlayback();
  }

  private endPlayback(): void {
    if (!this.playbackActive) return;
    this.playbackActive = false;
    this.syncRing();
    this.playbackListener?.("drained");
  }

  private onSegmentStart(seg: Segment): void {
    this.playbackActive = true;
    this.syncRing();
    this.playbackListener?.("started");
    this.setEmotion(seg.emotion);
    this.captions.show(seg.text);
    this.cards.reveal(seg.cards);
    this.updateVisual();
  }

  private onDrained(): void {
    this.endPlayback();
    this.captions.drained();
    this.cards.scheduleTimeout(this.settings.cardTimeout);
    this.updateVisual();
  }

  // The ring is quiet while a turn runs (the owner talking included) and while a reply is
  // queued or plays.
  private syncRing(): void {
    // Paused while a turn runs, a reply plays, or the mic listens (the ring's sound would reach
    // the mic and be transcribed as words).
    const paused =
      this.server !== "idle" || this.playbackActive || this.player.pending || this.micLevelShown;
    if (paused === this.ringPaused) return;
    this.ringPaused = paused;
    this.ring.pause(paused);
  }

  private setEmotion(emotion: string): void {
    this.emotion = emotion;
    this.renderer?.setEmotion(emotion);
  }

  private updateVisual(): void {
    this.syncRing();
    const state = visualState(this.server, this.player.playing);
    this.renderer?.setState(state);
    this.effects.setState(state);
    this.syncMusic();
    if (this.player.playing && this.lipSyncFrame === 0) {
      this.lipSyncFrame = requestAnimationFrame(this.lipSync);
    }
  }

  // The music widget shrinks to its pill while the stage is not idle or the mic level shows.
  private syncMusic(): void {
    const state = visualState(this.server, this.player.playing);
    this.music.setBusy(state !== "idle" || this.micLevelShown);
  }

  // Drive the mouth from the output level every frame while reply audio plays.
  private lipSync = (): void => {
    if (!this.player.playing) {
      this.lipSyncFrame = 0;
      this.renderer?.setMouth(0);
      return;
    }
    this.renderer?.setMouth(this.out.level());
    this.lipSyncFrame = requestAnimationFrame(this.lipSync);
  };
}

function placeOverlay(overlay: HTMLElement, area: Area): void {
  overlay.style.left = `${area.x}px`;
  overlay.style.top = `${area.y}px`;
  overlay.style.width = `${area.width}px`;
  overlay.style.height = `${area.height}px`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
