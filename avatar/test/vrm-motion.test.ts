import type { VRMHumanBoneName } from "@pixiv/three-vrm";
import { type AnimationClip, Euler, Quaternion } from "three";
import { describe, expect, it } from "vitest";
import { ARM_BONES } from "../src/renderers/vrm-clips";
import { BUILTIN_EMOTIONS, builtinClips } from "../src/renderers/vrm-motion";

const everyBone = (bone: VRMHumanBoneName) => bone;
const STATES = ["idle", "listening", "thinking", "working", "speaking"] as const;

function allClips(set: ReturnType<typeof builtinClips>): AnimationClip[] {
  return [...Object.values(set.states).flat(), ...Object.values(set.emotions).flat()];
}

function firstKey(clip: AnimationClip, node: string): Quaternion {
  const track = clip.tracks.find((t) => t.name === `${node}.quaternion`);
  if (!track) throw new Error(`no track for ${node}`);
  return new Quaternion().fromArray(track.values, 0);
}

describe("builtinClips", () => {
  const set = builtinClips(everyBone, false);

  it("has clips for every state, with several idle variants", () => {
    for (const state of STATES) expect(set.states[state].length).toBeGreaterThan(0);
    expect(set.states.idle.length).toBeGreaterThanOrEqual(3);
  });

  it("has a clip for every built-in emotion", () => {
    for (const emotion of BUILTIN_EMOTIONS) {
      expect(set.emotions[emotion].length).toBeGreaterThan(0);
    }
  });

  it("makes clips of rotations with a positive duration", () => {
    for (const clip of allClips(set)) {
      expect(clip.duration).toBeGreaterThan(0);
      for (const track of clip.tracks) expect(track.name.endsWith(".quaternion")).toBe(true);
    }
  });

  it("ends every state clip where it starts, so loops are seamless", () => {
    for (const clip of Object.values(set.states).flat()) {
      for (const track of clip.tracks) {
        const v = track.values;
        const n = v.length;
        const first = new Quaternion().fromArray(v, 0);
        const last = new Quaternion().fromArray(v, n - 4);
        expect(Math.abs(first.dot(last))).toBeCloseTo(1, 5);
      }
    }
  });

  it("starts from a rest pose with the arms lowered to the sides", () => {
    const idle = set.states.idle[0] as AnimationClip;
    const left = new Euler().setFromQuaternion(firstKey(idle, "leftUpperArm"));
    const right = new Euler().setFromQuaternion(firstKey(idle, "rightUpperArm"));
    // In VRM 1.0 space the left arm points along +X, so lowering it is a negative z turn.
    expect(left.z).toBeLessThan(-1);
    expect(right.z).toBeCloseTo(-left.z, 5);
  });

  it("mirrors rotations for VRM 0.x models", () => {
    const vrm0 = builtinClips(everyBone, true);
    const one = firstKey(set.states.idle[0] as AnimationClip, "leftUpperArm");
    const zero = firstKey(vrm0.states.idle[0] as AnimationClip, "leftUpperArm");
    expect(zero.x).toBeCloseTo(-one.x, 6);
    expect(zero.y).toBeCloseTo(one.y, 6);
    expect(zero.z).toBeCloseTo(-one.z, 6);
    expect(zero.w).toBeCloseTo(one.w, 6);
  });

  it("leaves out bones the model lacks", () => {
    const arms = new Set<string>(ARM_BONES);
    const noArms = builtinClips((bone) => (arms.has(bone) ? null : bone), false);
    for (const clip of allClips(noArms)) {
      for (const track of clip.tracks) expect(arms.has(track.name.split(".")[0] ?? "")).toBe(false);
    }
  });

  it("names tracks after the model's nodes", () => {
    const named = builtinClips((bone) => `Normalized_${bone}`, false);
    const names = (named.states.idle[0] as AnimationClip).tracks.map((t) => t.name);
    expect(names).toContain("Normalized_head.quaternion");
  });
});
