import { Application, Graphics, Ticker } from "pixi.js";
import type { Live2DModel, MotionPriority } from "pixi-live2d-display/cubism4";
import { placement, type Span } from "../layout";
import type { Live2DAction, Live2DAvatar, VisualState } from "../protocol";
import type { Area, CharacterInfo, Framing, Renderer } from "./types";

const CUBISM_CORE_URL = "https://cubism.live2d.com/sdk-web/cubismcore/live2dcubismcore.min.js";
const EASE_MS = 300;

let coreLoading: Promise<void> | null = null;

// Inject the Cubism Core script once. A failed load clears the cache so a later load can retry.
export function loadCubismCore(): Promise<void> {
  if ("Live2DCubismCore" in window) return Promise.resolve();
  if (coreLoading) return coreLoading;
  coreLoading = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = CUBISM_CORE_URL;
    script.onload = () => resolve();
    script.onerror = () => {
      script.remove();
      coreLoading = null;
      reject(new Error("Live2D needs internet access on first load"));
    };
    document.head.appendChild(script);
  });
  return coreLoading;
}

// The pack's action for a state or emotion; working falls back to thinking.
export function actionFor(map: Record<string, Live2DAction>, key: string): Live2DAction | null {
  return map[key] ?? (key === "working" ? map.thinking : undefined) ?? null;
}

// The horizontal extent of all drawables, as fractions of the canvas width.
export function horizontalSpan(bounds: { x: number; width: number }[], canvasWidth: number): Span {
  if (bounds.length === 0 || canvasWidth <= 0) return { left: 0, right: 1 };
  let left = Infinity;
  let right = -Infinity;
  for (const b of bounds) {
    left = Math.min(left, b.x);
    right = Math.max(right, b.x + b.width);
  }
  return { left: left / canvasWidth, right: right / canvasWidth };
}

interface Pose {
  x: number;
  y: number;
  scale: number;
  clip: Area;
}

function easeOut(t: number): number {
  return 1 - (1 - t) ** 3;
}

export class Live2DRenderer implements Renderer {
  private readonly app: Application;
  private readonly mask = new Graphics();
  private model: Live2DModel | null = null;
  private avatar: Live2DAvatar | null = null;
  private size = { width: 0, height: 0 };
  private content: Span = { left: 0, right: 1 };
  private forcePriority: MotionPriority | undefined;

  private state: VisualState = "idle";
  private emotion = "neutral";
  private mouth = 0;

  private area: Area = { x: 0, y: 0, width: 0, height: 0 };
  private framing: Framing = "full";
  private hasFrame = false;
  private destroyed = false;

  private from: Pose | null = null;
  private to: Pose | null = null;
  private easeStart = 0;

  constructor(host: HTMLElement) {
    this.app = new Application({
      backgroundAlpha: 0,
      antialias: true,
      autoDensity: true,
      resolution: window.devicePixelRatio || 1,
      resizeTo: host,
    });
    this.app.view.style.position = "absolute";
    this.app.view.style.inset = "0";
    host.appendChild(this.app.view);
  }

  async load(pack: CharacterInfo): Promise<{ width: number; height: number }> {
    const avatar = pack.avatar;
    if (avatar?.kind !== "live2d") throw new Error("Character has no Live2D avatar");
    await loadCubismCore();
    if (this.destroyed) throw new Error("Renderer was destroyed");
    // The library checks for Cubism Core when it is evaluated, so it is imported only now.
    const lib = await import("pixi-live2d-display/cubism4");
    if (this.destroyed) throw new Error("Renderer was destroyed");
    lib.Live2DModel.registerTicker(Ticker);

    const url = new URL(avatar.model, document.baseURI).href;
    let model: Live2DModel;
    try {
      model = await lib.Live2DModel.from(url, {
        autoInteract: false,
        idleMotionGroup: avatar.states.idle?.motion ?? undefined,
      });
    } catch (error) {
      console.error(error);
      throw new Error(`Live2D model failed to load: ${url}`);
    }
    if (this.destroyed) {
      model.destroy();
      throw new Error("Renderer was destroyed");
    }
    const internal = model.internalModel;
    if (!(internal instanceof lib.Cubism4InternalModel)) {
      model.destroy();
      throw new Error("Live2D model is not a Cubism 4 model");
    }
    internal.on("beforeModelUpdate", () => {
      internal.coreModel.setParameterValueById("ParamMouthOpenY", this.mouth);
    });

    // Bounds at scale 1, before any framing is applied.
    this.size = { width: model.width, height: model.height };
    // Model canvases often have empty space at the sides, so framing uses the drawn width.
    const bounds = internal.getDrawableIDs().map((_, i) => internal.getDrawableBounds(i));
    this.content = horizontalSpan(bounds, internal.originalWidth);
    model.mask = this.mask;
    this.app.stage.addChild(model, this.mask);
    this.model = model;
    this.avatar = avatar;
    this.forcePriority = lib.MotionPriority.FORCE;
    this.playStateMotion();
    this.applyExpression();
    if (this.hasFrame) this.setFrame(this.area, this.framing);
    this.app.ticker.remove(this.tick);
    this.app.ticker.add(this.tick);
    return this.size;
  }

  setState(s: VisualState): void {
    if (s === this.state) return;
    this.state = s;
    this.playStateMotion();
    this.applyExpression();
  }

  setEmotion(e: string): void {
    if (e === this.emotion) return;
    this.emotion = e;
    if (this.avatar && e !== "neutral") this.playMotion(actionFor(this.avatar.emotions, e));
    this.applyExpression();
  }

  setMouth(level: number): void {
    this.mouth = level;
  }

  setFrame(area: Area, framing: Framing): void {
    this.area = area;
    this.framing = framing;
    this.hasFrame = true;
    const target = this.targetPose();
    if (!target) return;
    this.from = this.to ? this.currentPose(performance.now()) : target;
    this.to = target;
    this.easeStart = performance.now();
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    this.app.ticker.remove(this.tick);
    // Destroys the model and the mask along with the stage.
    this.app.destroy(true, { children: true });
    this.model = null;
    this.avatar = null;
  }

  // Idle motions come from the library's own idle rotation, so idle plays nothing here.
  private playStateMotion(): void {
    if (!this.avatar || this.state === "idle") return;
    this.playMotion(actionFor(this.avatar.states, this.state));
  }

  // Play a random motion from the action's group, replacing the current one.
  private playMotion(action: Live2DAction | null): void {
    if (!this.model || !action?.motion) return;
    void this.model.motion(action.motion, undefined, this.forcePriority);
  }

  // The emotion's expression wins over the state's; without either the expression is reset.
  private applyExpression(): void {
    const model = this.model;
    const avatar = this.avatar;
    if (!model || !avatar) return;
    const emotion = this.emotion === "neutral" ? null : actionFor(avatar.emotions, this.emotion);
    const expression =
      emotion?.expression ?? actionFor(avatar.states, this.state)?.expression ?? null;
    if (expression === null) {
      model.internalModel.motionManager.expressionManager?.resetExpression();
    } else {
      void model.expression(expression);
    }
  }

  private targetPose(): Pose | null {
    if (!this.model || !this.avatar) return null;
    const pose = placement(this.area, this.framing, this.avatar.framing, this.size, this.content);
    return { ...pose, clip: this.area };
  }

  private currentPose(now: number): Pose {
    const to = this.to;
    const from = this.from;
    if (!to || !from) return { x: 0, y: 0, scale: 1, clip: this.area };
    const t = easeOut(Math.min(1, (now - this.easeStart) / EASE_MS));
    const mix = (a: number, b: number) => a + (b - a) * t;
    return {
      x: mix(from.x, to.x),
      y: mix(from.y, to.y),
      scale: mix(from.scale, to.scale),
      clip: {
        x: mix(from.clip.x, to.clip.x),
        y: mix(from.clip.y, to.clip.y),
        width: mix(from.clip.width, to.clip.width),
        height: mix(from.clip.height, to.clip.height),
      },
    };
  }

  private tick = (): void => {
    const model = this.model;
    if (!model || !this.to) return;
    const pose = this.currentPose(performance.now());
    model.position.set(pose.x, pose.y);
    model.scale.set(pose.scale);
    this.mask.clear();
    this.mask.beginFill(0xffffff);
    this.mask.drawRect(pose.clip.x, pose.clip.y, pose.clip.width, pose.clip.height);
    this.mask.endFill();
  };
}
