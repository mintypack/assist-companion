import {
  type VRM,
  VRMHumanBoneList,
  type VRMHumanBoneName,
  VRMLoaderPlugin,
  VRMUtils,
} from "@pixiv/three-vrm";
import {
  createVRMAnimationHumanoidTracks,
  type VRMAnimation,
  VRMAnimationLoaderPlugin,
} from "@pixiv/three-vrm-animation";
import {
  AmbientLight,
  type AnimationAction,
  AnimationClip,
  AnimationMixer,
  DirectionalLight,
  LoopOnce,
  LoopRepeat,
  Mesh,
  Object3D,
  PerspectiveCamera,
  Scene,
  SkinnedMesh,
  Vector3,
  WebGLRenderer,
} from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import type { VisualState, VrmAction, VrmAvatar } from "../protocol";
import type { Area, CharacterInfo, Framing, Renderer } from "./types";
import { ARM_BONES, armsUsed, faceForward, withoutTracks } from "./vrm-clips";
import { IdleFace, MOUTH_SHAPES, MouthShapes } from "./vrm-face";
import {
  animationsFor,
  BlinkTimer,
  cameraFit,
  chooseClip,
  cutLines,
  cyclesFor,
  expressionFor,
  extents,
  framingSpans,
  type ModelExtents,
  mouthWeights,
  nextAnimation,
  smooth,
} from "./vrm-logic";
import { builtinClips } from "./vrm-motion";

const FOV_DEG = 20;
const MAX_PIXEL_RATIO = 1.5;
const FRAME_MS = 1000 / 30;
const EASE_MS = 300;
const EXPRESSION_HALF_LIFE_MS = 60;
const MOUTH_HALF_LIFE_MS = 30;
const NOD = 0.06;
const GLANCE_HALF_LIFE_MS = 120;
const CROSSFADE_S = 0.25;

interface Shot {
  x: number;
  y: number;
  distance: number;
  area: Area;
}

function easeOut(t: number): number {
  return 1 - (1 - t) ** 3;
}

function mixShot(from: Shot, to: Shot, t: number): Shot {
  const mix = (a: number, b: number) => a + (b - a) * t;
  return {
    x: mix(from.x, to.x),
    y: mix(from.y, to.y),
    distance: mix(from.distance, to.distance),
    area: {
      x: mix(from.area.x, to.area.x),
      y: mix(from.area.y, to.area.y),
      width: mix(from.area.width, to.area.width),
      height: mix(from.area.height, to.area.height),
    },
  };
}

// Whether a vertex mostly follows one of the given bones; a mesh without skinning follows
// the bones it hangs under.
function followsBones(mesh: Mesh, v: number, bones: Set<Object3D>): boolean {
  if (!(mesh instanceof SkinnedMesh)) {
    for (let node: Object3D | null = mesh; node; node = node.parent) {
      if (bones.has(node)) return true;
    }
    return false;
  }
  const index = mesh.geometry.attributes.skinIndex;
  const weight = mesh.geometry.attributes.skinWeight;
  if (!index || !weight) return false;
  let best = 0;
  for (let k = 1; k < 4; k++) {
    if (weight.getComponent(v, k) > weight.getComponent(v, best)) best = k;
  }
  const bone = mesh.skeleton.bones[index.getComponent(v, best)];
  return bone !== undefined && bones.has(bone);
}

// World x, y pairs of every mesh vertex in its current pose (skinning and morphs applied),
// the pairs of the vertices that follow the given bones, how many vertices follow the arm
// bones, and the middle of the model's depth.
function posedPoints(
  root: Object3D,
  bones: Set<Object3D>,
  arms: Set<Object3D>,
): { points: Float32Array; body: number[]; armVertices: number; z: number } {
  const meshes: Mesh[] = [];
  let count = 0;
  root.traverse((object) => {
    if (object instanceof Mesh) {
      meshes.push(object);
      count += object.geometry.attributes.position?.count ?? 0;
    }
  });
  const points = new Float32Array(count * 2);
  const body: number[] = [];
  let armVertices = 0;
  const vertex = new Vector3();
  let minZ = Infinity;
  let maxZ = -Infinity;
  let i = 0;
  for (const mesh of meshes) {
    const total = mesh.geometry.attributes.position?.count ?? 0;
    for (let v = 0; v < total; v++) {
      mesh.getVertexPosition(v, vertex).applyMatrix4(mesh.matrixWorld);
      points[i++] = vertex.x;
      points[i++] = vertex.y;
      if (followsBones(mesh, v, bones)) body.push(vertex.x, vertex.y);
      if (followsBones(mesh, v, arms)) armVertices++;
      minZ = Math.min(minZ, vertex.z);
      maxZ = Math.max(maxZ, vertex.z);
    }
  }
  return {
    points: points.subarray(0, i),
    body,
    armVertices,
    z: Number.isFinite(minZ) ? (minZ + maxZ) / 2 : 0,
  };
}

// The model's humanoid bone nodes, or only the named ones.
function humanoidBones(
  vrm: VRM,
  names: readonly VRMHumanBoneName[] = VRMHumanBoneList,
): Set<Object3D> {
  const nodes = new Set<Object3D>();
  for (const name of names) {
    const node = vrm.humanoid.getRawBoneNode(name);
    if (node) nodes.add(node);
  }
  return nodes;
}

export class VrmRenderer implements Renderer {
  private readonly renderer: WebGLRenderer;
  private readonly scene = new Scene();
  private readonly camera = new PerspectiveCamera(FOV_DEG, 1, 0.01, 1000);
  private readonly lookTarget = new Object3D();
  private readonly blink = new BlinkTimer(Math.random);

  private vrm: VRM | null = null;
  private avatar: VrmAvatar | null = null;
  private model: ModelExtents = {
    top: 0,
    bottom: 0,
    spans: {
      full: { minX: 0, maxX: 0 },
      knees: { minX: 0, maxX: 0 },
      bust: { minX: 0, maxX: 0 },
    },
  };
  private modelZ = 0;
  private cuts: { knees: number; bust: number } | null = null;

  private state: VisualState = "idle";
  private emotion = "neutral";
  private mouth = 0;
  private mouthShown = 0;
  private weights = new Map<string, number>();
  private readonly mouthShapes = new MouthShapes(Math.random);
  private readonly shapes = new Map<string, number>();
  private readonly idleFace = new IdleFace(Math.random);
  private lookAside = false;
  private glance = { x: 0, y: 0 };
  private glanceTarget = { x: 0, y: 0 };
  private nextGlance = 0;

  private area: Area = { x: 0, y: 0, width: 0, height: 0 };
  private framing: Framing = "full";
  private hasFrame = false;
  private from: Shot | null = null;
  private to: Shot | null = null;
  private easeStart = 0;

  private mixer: AnimationMixer | null = null;
  private readonly clips = new Map<string, Promise<AnimationClip | null>>();
  private playing: { url: string; action: AnimationAction } | null = null;
  private stateClip: string | null = null;
  private emotionClip: string | null = null;
  private emotionDone = false;
  private readonly broken = new Set<string>();
  private hips: { name: string; x: number; z: number } | null = null;
  private skipped = new Set<string>();
  private readonly builtin = new Map<string, AnimationClip>();
  private builtinStates: Partial<Record<string, string[]>> = {};
  private builtinEmotions: Partial<Record<string, string[]>> = {};

  private frame = 0;
  private lastDraw = 0;
  private destroyed = false;

  constructor(private readonly host: HTMLElement) {
    this.renderer = new WebGLRenderer({ alpha: true, antialias: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO));
    this.renderer.setClearColor(0x000000, 0);
    const canvas = this.renderer.domElement;
    canvas.style.position = "absolute";
    canvas.style.inset = "0";
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    host.appendChild(canvas);
    const light = new DirectionalLight(0xffffff, Math.PI);
    light.position.set(1, 1, 1).normalize();
    this.scene.add(light, new AmbientLight(0xffffff, 0.4), this.lookTarget);
  }

  async load(pack: CharacterInfo): Promise<{ width: number; height: number }> {
    const avatar = pack.avatar;
    if (avatar?.kind !== "vrm") throw new Error("Character has no VRM avatar");
    const url = new URL(avatar.model, document.baseURI).href;
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));
    let vrm: VRM | undefined;
    try {
      const gltf = await loader.loadAsync(url);
      vrm = gltf.userData.vrm as VRM | undefined;
      if (!vrm) {
        VRMUtils.deepDispose(gltf.scene);
        throw new Error("not a VRM file");
      }
    } catch (error) {
      console.error(error);
      throw new Error(`VRM model failed to load: ${url}`);
    }
    if (this.destroyed) {
      VRMUtils.deepDispose(vrm.scene);
      throw new Error("Renderer was destroyed");
    }
    VRMUtils.removeUnnecessaryVertices(vrm.scene);
    VRMUtils.combineSkeletons(vrm.scene);
    VRMUtils.rotateVRM0(vrm);
    // Skinned meshes move outside their bind-pose bounds, so culling would hide parts.
    vrm.scene.traverse((object) => {
      object.frustumCulled = false;
    });
    this.scene.add(vrm.scene);
    if (vrm.lookAt) vrm.lookAt.target = this.lookTarget;
    // Measure and start hair and clothes physics in the rest pose, not the T-pose, so the
    // arms do not count toward the width or sweep through the hair on the first frames.
    const vrm0 = vrm.meta.metaVersion === "0";
    const nodeName = (bone: VRMHumanBoneName) =>
      vrm.humanoid.getNormalizedBoneNode(bone)?.name ?? null;
    const builtin = builtinClips(nodeName, vrm0);
    const posing = new AnimationMixer(vrm.scene);
    posing.clipAction(builtin.states.idle[0] as AnimationClip).play();
    posing.update(0);
    posing.stopAllAction();
    vrm.humanoid.update();
    vrm.scene.updateMatrixWorld(true);
    vrm.springBoneManager?.reset();

    const lines = {
      knee: this.boneHeight(vrm, "leftLowerLeg"),
      chest: this.boneHeight(vrm, "upperChest") ?? this.boneHeight(vrm, "chest"),
    };
    const { points, body, armVertices, z } = posedPoints(
      vrm.scene,
      humanoidBones(vrm),
      humanoidBones(vrm, ARM_BONES),
    );
    // Clips keep the hips over their rest spot, and skip the arms when the mesh barely
    // follows them, as with a mascot whose arms are hidden inside its body.
    const hips = vrm.humanoid.getNormalizedBoneNode("hips");
    this.hips = hips ? { name: hips.name, x: hips.position.x, z: hips.position.z } : null;
    this.skipped = new Set<string>();
    if (!armsUsed(armVertices, points.length / 2)) {
      for (const name of ARM_BONES) {
        const node = vrm.humanoid.getNormalizedBoneNode(name);
        if (node) this.skipped.add(node.name);
      }
    }
    const mesh = extents(points, lines);
    this.cuts = cutLines(mesh, lines);
    const spans = this.cuts ? framingSpans(mesh, extents(body, lines)) : mesh.spans;
    this.model = { ...mesh, spans };
    this.modelZ = z;

    // Built-in clips play wherever the pack lists none, under keys of their own.
    this.builtin.clear();
    const register = (group: string, name: string, clips: AnimationClip[]) =>
      clips.map((clip, i) => {
        const key = `builtin:${group}:${name}:${i}`;
        this.builtin.set(key, this.prepare(clip));
        return key;
      });
    this.builtinStates = Object.fromEntries(
      Object.entries(builtin.states).map(([state, clips]) => [
        state,
        register("state", state, clips),
      ]),
    );
    this.builtinEmotions = Object.fromEntries(
      Object.entries(builtin.emotions).map(([emotion, clips]) => [
        emotion,
        register("emotion", emotion, clips),
      ]),
    );

    this.vrm = vrm;
    this.avatar = avatar;
    this.mixer = new AnimationMixer(vrm.scene);
    this.mixer.addEventListener("finished", (event) => {
      if (this.playing?.action !== event.action) return;
      if (this.playing.url === this.emotionClip && !this.emotionDone) {
        this.emotionDone = true;
      } else {
        this.chooseStateClip();
        if (this.stateClip === this.playing.url) {
          // The rotation landed on the clip that just ended, so it plays on.
          const loops =
            this.stateChoices().length > 1 ? cyclesFor(event.action.getClip().duration) : Infinity;
          event.action.reset().setLoop(LoopRepeat, loops).play();
          return;
        }
      }
      this.updateAnimation();
    });
    this.chooseStateClip();
    this.chooseEmotionClip();
    this.updateAnimation();
    if (this.hasFrame) this.setFrame(this.area, this.framing);
    this.lastDraw = 0;
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(this.tick);
    return {
      width: this.model.spans.full.maxX - this.model.spans.full.minX,
      height: this.model.top - this.model.bottom,
    };
  }

  setState(s: VisualState): void {
    if (s === this.state) return;
    this.state = s;
    this.chooseStateClip();
    this.updateAnimation();
  }

  setEmotion(e: string): void {
    if (e === this.emotion) return;
    this.emotion = e;
    this.chooseEmotionClip();
    this.emotionDone = false;
    this.updateAnimation();
  }

  setMouth(level: number): void {
    this.mouth = level;
  }

  setFrame(area: Area, framing: Framing): void {
    this.area = area;
    this.framing = framing;
    this.hasFrame = true;
    if (!this.vrm) return;
    const view = { width: this.host.clientWidth, height: this.host.clientHeight };
    if (view.width === 0 || view.height === 0) return;
    this.renderer.setSize(view.width, view.height, false);
    this.camera.aspect = view.width / view.height;
    this.camera.updateProjectionMatrix();
    const fit = cameraFit(area, framing, this.cuts, this.model, view, FOV_DEG);
    const target: Shot = { ...fit, area };
    const now = performance.now();
    this.from = this.to ? this.currentShot(now) : target;
    this.to = target;
    this.easeStart = now;
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    cancelAnimationFrame(this.frame);
    this.mixer?.stopAllAction();
    this.mixer = null;
    if (this.vrm) {
      this.scene.remove(this.vrm.scene);
      VRMUtils.deepDispose(this.vrm.scene);
    }
    this.vrm = null;
    this.avatar = null;
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    this.renderer.domElement.remove();
  }

  // The pack's clips for a slot that have not failed to load, else the built-in ones.
  private choices(
    map: Partial<Record<string, VrmAction>>,
    key: string,
    builtin: Partial<Record<string, string[]>>,
  ): string[] {
    const pack = animationsFor(map, key).filter((url) => !this.broken.has(url));
    return pack.length > 0 ? pack : (builtin[key] ?? []);
  }

  private stateChoices(): string[] {
    if (!this.avatar) return [];
    return this.choices(this.avatar.states, this.state, this.builtinStates);
  }

  private chooseStateClip(): void {
    this.stateClip = chooseClip(this.stateChoices(), this.stateClip, Math.random);
  }

  private chooseEmotionClip(): void {
    const avatar = this.avatar;
    const choices =
      avatar && this.emotion !== "neutral"
        ? this.choices(avatar.emotions, this.emotion, this.builtinEmotions)
        : [];
    this.emotionClip = chooseClip(choices, null, Math.random);
  }

  // Crossfade to the clip that the state and emotion call for, loading it on first use.
  // A state clip with others to rotate to plays whole cycles for a while, then the
  // finished event picks the next one; a lone state clip loops for as long as it lasts.
  private updateAnimation(): void {
    const mixer = this.mixer;
    if (!this.avatar || !mixer) return;
    const want = nextAnimation(this.stateClip, this.emotionClip, this.emotionDone);
    if (want.clip === (this.playing?.url ?? null)) return;
    if (want.clip === null) {
      this.playing?.action.fadeOut(CROSSFADE_S);
      this.playing = null;
      return;
    }
    const url = want.clip;
    void this.clip(url).then((clip) => {
      if (this.mixer !== mixer || this.destroyed) return;
      if (clip === null) {
        // A clip that fails to load is dropped and another from its slot is chosen.
        this.broken.add(url);
        if (url === this.emotionClip) this.chooseEmotionClip();
        if (url === this.stateClip) this.chooseStateClip();
        this.updateAnimation();
        return;
      }
      const still = nextAnimation(this.stateClip, this.emotionClip, this.emotionDone);
      if (still.clip !== url || this.playing?.url === url) return;
      const action = mixer.clipAction(clip);
      action.reset();
      if (!still.loop) {
        action.setLoop(LoopOnce, 1);
      } else if (this.stateChoices().length > 1) {
        action.setLoop(LoopRepeat, cyclesFor(clip.duration));
      } else {
        action.setLoop(LoopRepeat, Infinity);
      }
      action.clampWhenFinished = false;
      action.fadeIn(CROSSFADE_S).play();
      this.playing?.action.fadeOut(CROSSFADE_S);
      this.playing = { url, action };
    });
  }

  // Load a .vrma file as a clip of humanoid bone tracks only; look-at and expression
  // tracks are left out so blinking, emotions and eye contact keep working.
  private clip(url: string): Promise<AnimationClip | null> {
    const builtin = this.builtin.get(url);
    if (builtin) return Promise.resolve(builtin);
    const cached = this.clips.get(url);
    if (cached) return cached;
    const vrm = this.vrm;
    if (!vrm) return Promise.resolve(null);
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
    const pending = loader
      .loadAsync(new URL(url, document.baseURI).href)
      .then((gltf) => {
        const animation = (gltf.userData.vrmAnimations as VRMAnimation[] | undefined)?.[0];
        if (!animation) throw new Error("no VRM animation in file");
        const version = vrm.meta.metaVersion === "0" ? "0" : "1";
        const tracks = createVRMAnimationHumanoidTracks(animation, vrm.humanoid, version);
        return this.prepare(
          new AnimationClip(url, animation.duration, [
            ...tracks.translation.values(),
            ...tracks.rotation.values(),
          ]),
        );
      })
      .catch((error: unknown) => {
        console.warn(`VRM animation skipped: ${url}`, error);
        return null;
      });
    this.clips.set(url, pending);
    return pending;
  }

  // Keep the character facing forward in place, and drop arm tracks the model cannot show.
  private prepare(clip: AnimationClip): AnimationClip {
    const forward = this.hips ? faceForward(clip, this.hips.name, this.hips) : clip;
    return this.skipped.size > 0 ? withoutTracks(forward, this.skipped) : forward;
  }

  // World height of a bone in the rest pose, or null when the model lacks it.
  private boneHeight(vrm: VRM, name: "leftLowerLeg" | "chest" | "upperChest"): number | null {
    const node = vrm.humanoid.getNormalizedBoneNode(name);
    return node ? node.getWorldPosition(new Vector3()).y : null;
  }

  private currentShot(now: number): Shot {
    const from = this.from;
    const to = this.to;
    if (!from || !to) throw new Error("No framing yet");
    return mixShot(from, to, easeOut(Math.min(1, (now - this.easeStart) / EASE_MS)));
  }

  private tick = (now: number): void => {
    if (this.destroyed) return;
    this.frame = requestAnimationFrame(this.tick);
    if (document.hidden) {
      this.lastDraw = 0;
      return;
    }
    if (this.lastDraw !== 0 && now - this.lastDraw < FRAME_MS) return;
    const dtMs = this.lastDraw === 0 ? FRAME_MS : Math.min(now - this.lastDraw, 100);
    this.lastDraw = now;
    const vrm = this.vrm;
    if (!vrm || !this.to) return;

    this.mixer?.update(dtMs / 1000);
    this.nod(vrm);
    this.moveEyes(now, dtMs);
    this.showFace(vrm, now, dtMs);
    vrm.update(dtMs / 1000);

    const shot = this.currentShot(now);
    this.camera.position.set(shot.x, shot.y, this.modelZ + shot.distance);
    this.camera.lookAt(shot.x, shot.y, this.modelZ);
    const view = this.host.clientHeight;
    this.renderer.setScissorTest(true);
    this.renderer.setScissor(
      shot.area.x,
      view - shot.area.y - shot.area.height,
      shot.area.width,
      shot.area.height,
    );
    this.renderer.render(this.scene, this.camera);
  };

  // A small nod with the voice while speaking, on top of the playing clip.
  private nod(vrm: VRM): void {
    if (this.state !== "speaking") return;
    const sign = vrm.meta.metaVersion === "0" ? -1 : 1;
    vrm.humanoid.getNormalizedBoneNode("head")?.rotateX(sign * this.mouthShown * NOD);
  }

  // Eyes on the camera with small random glances; thinking looks up and to the side.
  private moveEyes(now: number, dtMs: number): void {
    const height = this.model.top - this.model.bottom;
    if (this.state === "thinking" || this.state === "working") {
      this.glanceTarget = { x: 0.35 * height, y: 0.3 * height };
      this.nextGlance = 0;
    } else if (this.lookAside) {
      this.glanceTarget = { x: 0.45 * height, y: -0.05 * height };
      this.nextGlance = 0;
    } else if (this.state === "listening") {
      this.glanceTarget = { x: 0, y: 0 };
      this.nextGlance = 0;
    } else if (now >= this.nextGlance) {
      const centred = this.nextGlance !== 0 && Math.random() < 0.5;
      this.glanceTarget = centred
        ? { x: 0, y: 0 }
        : { x: (Math.random() - 0.5) * 0.3 * height, y: (Math.random() - 0.5) * 0.1 * height };
      this.nextGlance = now + 1500 + Math.random() * 2500;
    }
    this.glance.x = smooth(this.glance.x, this.glanceTarget.x, dtMs, GLANCE_HALF_LIFE_MS);
    this.glance.y = smooth(this.glance.y, this.glanceTarget.y, dtMs, GLANCE_HALF_LIFE_MS);
    const cam = this.camera.position;
    this.lookTarget.position.set(cam.x + this.glance.x, cam.y + this.glance.y, cam.z);
  }

  // Emotion or state expression, idle face events, blinking and the talking mouth.
  private showFace(vrm: VRM, now: number, dtMs: number): void {
    const manager = vrm.expressionManager;
    const avatar = this.avatar;
    if (!manager || !avatar) return;
    const wanted = expressionFor(avatar, this.state, this.emotion);
    let target = wanted && manager.getExpression(wanted.name) ? wanted : null;
    const idle = this.idleFace.next(now, this.state === "idle" && this.emotion === "neutral");
    this.lookAside = idle !== null && "lookAside" in idle;
    if (!target && idle && "expression" in idle && manager.getExpression(idle.expression)) {
      target = { name: idle.expression, weight: idle.weight };
    }
    if (target && !this.weights.has(target.name)) this.weights.set(target.name, 0);
    this.mouthShown = smooth(this.mouthShown, this.mouth, dtMs, MOUTH_HALF_LIFE_MS);
    for (const [name, weight] of this.weights) {
      const goal = name === target?.name ? target.weight : 0;
      const next = smooth(weight, goal, dtMs, EXPRESSION_HALF_LIFE_MS);
      const overrides = manager.getExpression(name)?.overrideMouth !== "none";
      const shown = mouthWeights(this.mouthShown, next, overrides).emotion;
      manager.setValue(name, shown);
      if (next < 0.001 && goal === 0) {
        manager.setValue(name, 0);
        this.weights.delete(name);
      } else {
        this.weights.set(name, next);
      }
    }
    // Each opening of the mouth takes a new shape; a shape the model lacks falls back to aa.
    const picked = this.mouthShapes.next(this.mouthShown);
    const shape = manager.getExpression(picked) ? picked : "aa";
    for (const name of MOUTH_SHAPES) {
      if (!manager.getExpression(name)) continue;
      const goal = name === shape ? this.mouthShown : 0;
      const next = smooth(this.shapes.get(name) ?? 0, goal, dtMs, MOUTH_HALF_LIFE_MS);
      this.shapes.set(name, next);
      manager.setValue(name, next);
    }
    manager.setValue("blink", this.blink.next(now));
  }
}
