import type { VRMHumanBoneName } from "@pixiv/three-vrm";
import { AnimationClip, Euler, Quaternion, QuaternionKeyframeTrack } from "three";
import type { VisualState } from "../protocol";

// Built-in motion for VRM characters without animation files: clips of normalized bone
// rotations, written in VRM 1.0 space (the model faces +Z, its left arm points along +X).
// For a VRM 0.x model the rotations are mirrored the same way three-vrm mirrors clips.

export const BUILTIN_EMOTIONS = ["joy", "surprise", "sad", "angry", "embarrassed"] as const;
export type BuiltinEmotion = (typeof BUILTIN_EMOTIONS)[number];

export interface BuiltinClips {
  states: Record<VisualState, AnimationClip[]>;
  emotions: Record<BuiltinEmotion, AnimationClip[]>;
}

type Rotation = readonly [number, number, number];
type Pose = Partial<Record<VRMHumanBoneName, Rotation>>;
interface Key {
  t: number;
  pose: Pose;
}

// Keyframes are resampled at this rate with easing between the authored keys.
const SAMPLE_FPS = 15;

const FINGERS = ["Index", "Middle", "Ring", "Little"] as const;
const JOINTS = ["Proximal", "Intermediate", "Distal"] as const;
const JOINT_SHARE = [0.7, 1, 0.8];

// Finger curl about z, from the knuckle to the tip; little and ring fingers curl more.
function fingers(curl: number): Pose {
  const pose: Pose = {};
  for (const finger of FINGERS) {
    const extra = finger === "Ring" || finger === "Little" ? 1.25 : 1;
    JOINTS.forEach((joint, i) => {
      pose[`left${finger}${joint}`] = [0, 0, -curl * extra * (JOINT_SHARE[i] ?? 1)];
    });
  }
  pose.leftThumbProximal = [0, -0.3 * Math.min(1, curl / 0.25), 0];
  return pose;
}

// Arms near the sides with soft elbows, hands relaxed, fingers lightly curled.
const REST: Pose = {
  hips: [0, 0, 0],
  spine: [0, 0, 0],
  chest: [0, 0, 0],
  neck: [0, 0, 0],
  head: [0, 0, 0],
  leftUpperArm: [0, 0, -1.38],
  leftLowerArm: [0, -0.3, 0],
  leftHand: [0, 0, -0.1],
  ...fingers(0.25),
};

// Copy every left-side rotation to the right side, mirrored across the body.
function mirrored(pose: Pose): Pose {
  const result: Pose = { ...pose };
  for (const [bone, rotation] of Object.entries(pose) as [VRMHumanBoneName, Rotation][]) {
    if (!bone.startsWith("left")) continue;
    const right = `right${bone.slice(4)}` as VRMHumanBoneName;
    if (!(right in pose)) result[right] = [rotation[0], -rotation[1], -rotation[2]];
  }
  return result;
}

// A key at time t: the rest pose with the given bones changed, both sides unless the
// right side is given on its own.
function key(t: number, pose: Pose = {}): Key {
  return { t, pose: mirrored({ ...REST, ...pose }) };
}

function smoothstep(u: number): number {
  return u * u * (3 - 2 * u);
}

function clipFrom(
  name: string,
  keys: Key[],
  nodeName: (bone: VRMHumanBoneName) => string | null,
  vrm0: boolean,
): AnimationClip {
  const duration = keys.at(-1)?.t ?? 0;
  const bones = new Set<VRMHumanBoneName>();
  for (const k of keys) for (const bone of Object.keys(k.pose)) bones.add(bone as VRMHumanBoneName);
  const samples = Math.max(1, Math.ceil(duration * SAMPLE_FPS));
  const times = Array.from({ length: samples + 1 }, (_, i) => Math.min(duration, i / SAMPLE_FPS));
  const euler = new Euler();
  const a = new Quaternion();
  const b = new Quaternion();
  const tracks: QuaternionKeyframeTrack[] = [];
  for (const bone of bones) {
    const node = nodeName(bone);
    if (node === null) continue;
    const rotationAt = (k: Key, out: Quaternion) => {
      const r = k.pose[bone] ?? REST[bone] ?? [0, 0, 0];
      return out.setFromEuler(euler.set(r[0], r[1], r[2]));
    };
    const values: number[] = [];
    let segment = 0;
    for (const t of times) {
      while (segment < keys.length - 2 && t > (keys[segment + 1]?.t ?? duration)) segment++;
      const from = keys[segment] ?? keys[0];
      if (!from) break;
      const to = keys[segment + 1] ?? from;
      const span = to.t - from.t;
      const u = span > 0 ? smoothstep(Math.min(1, Math.max(0, (t - from.t) / span))) : 0;
      rotationAt(from, a).slerp(rotationAt(to, b), u);
      if (vrm0) a.set(-a.x, a.y, -a.z, a.w);
      values.push(a.x, a.y, a.z, a.w);
    }
    tracks.push(new QuaternionKeyframeTrack(`${node}.quaternion`, times, values));
  }
  return new AnimationClip(name, duration, tracks);
}

// A looping clip: the keys plus a closing key that returns to the first pose.
function loop(duration: number, ...keys: Key[]): Key[] {
  return [...keys, { t: duration, pose: keys[0]?.pose ?? REST }];
}

const BREATHE = loop(
  4,
  key(0),
  key(2, {
    spine: [0.01, 0, 0],
    chest: [0.025, 0, 0],
    head: [-0.015, 0, 0],
    leftUpperArm: [0, 0, -1.35],
  }),
);

const SWAY = loop(
  6,
  key(0),
  key(1.5, { spine: [0, 0, 0.02], chest: [0, 0, 0.01], neck: [0, 0.05, 0], head: [0, 0, -0.025] }),
  key(4.5, {
    spine: [0, 0, -0.02],
    chest: [0, 0, -0.01],
    neck: [0, -0.05, 0],
    head: [0, 0, 0.025],
  }),
);

const SHIFTED: Pose = {
  hips: [0, 0, 0.03],
  leftUpperLeg: [0, 0, -0.03],
  rightUpperLeg: [-0.04, 0, -0.03],
  rightLowerLeg: [0.08, 0, 0],
  spine: [0, 0, -0.04],
  head: [0, 0, 0.02],
};

const WEIGHT_SHIFT = loop(
  8,
  key(0),
  key(1.5, SHIFTED),
  key(4, { ...SHIFTED, chest: [0.02, 0, 0] }),
  key(5.5, SHIFTED),
  key(7),
);

const LOOK_AROUND = loop(
  6,
  key(0),
  key(1, { neck: [0, 0.1, 0], head: [0, 0.3, 0] }),
  key(2.2, { neck: [0, 0.1, 0], head: [0.03, 0.32, 0] }),
  key(3.2, { neck: [0, -0.08, 0], head: [0.05, -0.25, 0] }),
  key(4.3, { neck: [0, -0.08, 0], head: [0.05, -0.27, 0] }),
  key(5.3),
);

const LEAN: Pose = { spine: [0.06, 0, 0], head: [0.06, 0, 0] };

const LISTEN = loop(
  2.4,
  key(0, LEAN),
  key(0.5, { ...LEAN, head: [0.15, 0, 0] }),
  key(0.9, LEAN),
  key(1.6, { ...LEAN, head: [0.08, 0, 0.03] }),
);

// One hand toward the chin, the other arm across the waist, head tilted and looking up.
const THINK: Pose = {
  spine: [0.02, 0, 0],
  head: [-0.05, 0.15, -0.1],
  leftUpperArm: [0, -0.7, -1.25],
  leftLowerArm: [0, -2.5, 0],
  leftHand: [0, 0, 0.2],
  rightUpperArm: [0, 0.2, 1.3],
  rightLowerArm: [0, 1.2, 0],
};

const THINKING = loop(4, key(0, THINK), key(2, { ...THINK, head: [-0.04, 0.2, -0.13] }));

const GESTURE_ONE = loop(
  3,
  key(0),
  key(0.7, {
    head: [0.04, 0, 0],
    leftUpperArm: [0, -0.6, -1.15],
    leftLowerArm: [0, -1.5, 0],
    rightUpperArm: [0, 0, 1.38],
  }),
  key(1.8, {
    head: [-0.02, 0, 0.02],
    leftUpperArm: [0, -0.5, -1.2],
    leftLowerArm: [0, -1.3, 0],
    rightUpperArm: [0, 0, 1.38],
  }),
);

const GESTURE_BOTH = loop(
  3.5,
  key(0),
  key(1, { head: [0.04, 0, 0.03], leftUpperArm: [0, -0.5, -1.2], leftLowerArm: [0, -1.4, 0] }),
  key(2.2, {
    head: [-0.02, 0, -0.03],
    leftUpperArm: [0, -0.45, -1.25],
    leftLowerArm: [0, -1.2, 0],
  }),
);

const CROUCH: Pose = {
  leftUpperLeg: [-0.15, 0, 0],
  leftLowerLeg: [0.3, 0, 0],
  leftFoot: [-0.15, 0, 0],
};

const JOY = [
  key(0),
  key(0.25, { ...CROUCH, leftUpperArm: [0, 0, -1.3], leftLowerArm: [0, -0.6, 0] }),
  key(0.55, {
    spine: [-0.05, 0, 0],
    head: [-0.1, 0, 0],
    leftUpperArm: [0, 0, -0.75],
    leftLowerArm: [0, -0.4, 0],
  }),
  key(0.85, { ...CROUCH, leftUpperArm: [0, 0, -1.2] }),
  key(1.4),
];

const STARTLED: Pose = {
  spine: [-0.12, 0, 0],
  head: [-0.12, 0, 0],
  leftUpperArm: [0, -0.3, -0.95],
  leftLowerArm: [0, -1.3, 0],
  ...fingers(0),
};

const SURPRISE = [key(0), key(0.15, STARTLED), key(0.7, STARTLED), key(1.2)];

const SLUMP: Pose = {
  spine: [0.12, 0, 0],
  chest: [0.08, 0, 0],
  head: [0.3, 0, 0.05],
  leftShoulder: [0, 0, -0.08],
  leftUpperArm: [0, 0, -1.35],
};

const SAD = [key(0), key(0.8, SLUMP), key(2, SLUMP), key(2.6)];

const TENSE: Pose = {
  spine: [0.05, 0, 0],
  head: [0.12, 0, 0],
  leftShoulder: [0, 0, 0.05],
  leftUpperArm: [0, 0.1, -1.4],
  leftLowerArm: [0, -0.5, 0],
  ...fingers(1),
};

const ANGRY = [
  key(0),
  key(0.2, TENSE),
  key(0.6, { ...TENSE, head: [0.12, 0.12, 0] }),
  key(0.9, { ...TENSE, head: [0.12, -0.12, 0] }),
  key(1.2, TENSE),
  key(1.8),
];

const SHY: Pose = {
  spine: [0.05, 0, 0],
  head: [0.25, 0.2, -0.12],
  leftUpperArm: [0, -0.25, -1.35],
  leftLowerArm: [0, -1.0, 0],
};

const EMBARRASSED = [key(0), key(0.5, SHY), key(1.9, SHY), key(2.4)];

// Every built-in clip for a model; bones it lacks are left out.
export function builtinClips(
  nodeName: (bone: VRMHumanBoneName) => string | null,
  vrm0: boolean,
): BuiltinClips {
  const make = (name: string, keys: Key[]) => clipFrom(name, keys, nodeName, vrm0);
  const thinking = [make("thinking", THINKING)];
  return {
    states: {
      idle: [
        make("idle-breathe", BREATHE),
        make("idle-sway", SWAY),
        make("idle-weight-shift", WEIGHT_SHIFT),
        make("idle-look-around", LOOK_AROUND),
      ],
      listening: [make("listening", LISTEN)],
      thinking,
      working: thinking,
      speaking: [make("speaking-one-hand", GESTURE_ONE), make("speaking-both-hands", GESTURE_BOTH)],
    },
    emotions: {
      joy: [make("joy", JOY)],
      surprise: [make("surprise", SURPRISE)],
      sad: [make("sad", SAD)],
      angry: [make("angry", ANGRY)],
      embarrassed: [make("embarrassed", EMBARRASSED)],
    },
  };
}
