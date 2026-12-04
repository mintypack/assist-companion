import type { VRMHumanBoneName } from "@pixiv/three-vrm";
import {
  type AnimationAction,
  type AnimationActionLoopStyles,
  type AnimationClip,
  type AnimationMixer,
  type Object3D,
  Quaternion,
} from "three";

// Share of the mesh that must mainly follow the arm bones for arm motion to show.
const ARM_SHARE = 0.02;

const FINGERS = ["Thumb", "Index", "Middle", "Ring", "Little"] as const;
const JOINTS = {
  Thumb: ["Metacarpal", "Proximal", "Distal"],
  Index: ["Proximal", "Intermediate", "Distal"],
  Middle: ["Proximal", "Intermediate", "Distal"],
  Ring: ["Proximal", "Intermediate", "Distal"],
  Little: ["Proximal", "Intermediate", "Distal"],
} as const;

// Shoulders, arms, hands and fingers on both sides.
export const ARM_BONES: readonly VRMHumanBoneName[] = (["left", "right"] as const).flatMap(
  (side) => [
    `${side}Shoulder` as const,
    `${side}UpperArm` as const,
    `${side}LowerArm` as const,
    `${side}Hand` as const,
    ...FINGERS.flatMap((finger) =>
      JOINTS[finger].map((joint) => `${side}${finger}${joint}` as VRMHumanBoneName),
    ),
  ],
);

// Whether enough of the mesh follows the arm bones for arm motion to look right.
export function armsUsed(armVertices: number, totalVertices: number): boolean {
  return totalVertices > 0 && armVertices / totalVertices >= ARM_SHARE;
}

function trackNode(name: string): string {
  return name.slice(0, name.lastIndexOf("."));
}

// A copy of the clip that keeps the character facing forward and in place: the hips
// lose their turn about the vertical axis, and their horizontal position is held at rest.
export function faceForward(
  clip: AnimationClip,
  hips: string,
  rest: { x: number; z: number },
): AnimationClip {
  const result = clip.clone();
  const q = new Quaternion();
  const twist = new Quaternion();
  for (const track of result.tracks) {
    if (track.name === `${hips}.quaternion`) {
      const values = track.values;
      for (let i = 0; i + 3 < values.length; i += 4) {
        q.fromArray(values, i);
        // Swing-twist: the twist about Y is (0, y, 0, w) normalized; the swing remains.
        twist.set(0, q.y, 0, q.w);
        if (twist.lengthSq() < 1e-12) continue;
        twist.normalize().invert();
        q.multiply(twist).toArray(values, i);
      }
    } else if (track.name === `${hips}.position`) {
      const values = track.values;
      for (let i = 0; i + 2 < values.length; i += 3) {
        values[i] = rest.x;
        values[i + 2] = rest.z;
      }
    }
  }
  return result;
}

// A copy of the clip without the tracks of the given nodes.
export function withoutTracks(clip: AnimationClip, nodes: ReadonlySet<string>): AnimationClip {
  const result = clip.clone();
  result.tracks = result.tracks.filter((track) => !nodes.has(trackNode(track.name)));
  return result;
}

// Puts each bone the clip rotates in the clip's first pose, without a mixer, so the
// pose stays when nothing is playing yet.
export function poseFromStart(clip: AnimationClip, root: Object3D): void {
  for (const track of clip.tracks) {
    if (!track.name.endsWith(".quaternion")) continue;
    root.getObjectByName(trackNode(track.name))?.quaternion.fromArray(track.values, 0);
  }
}

// Starts a clip fading in. A finished clip holds its last frame, so the next clip fades
// from that pose rather than snapping to the model's original pose first.
export function startAction(
  mixer: AnimationMixer,
  clip: AnimationClip,
  loop: AnimationActionLoopStyles,
  repetitions: number,
  fadeS: number,
): AnimationAction {
  const action = mixer.clipAction(clip);
  action.reset();
  action.setLoop(loop, repetitions);
  action.clampWhenFinished = true;
  return action.fadeIn(fadeS).play();
}
