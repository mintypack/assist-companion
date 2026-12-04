import {
  AnimationClip,
  AnimationMixer,
  Euler,
  Group,
  LoopOnce,
  Object3D,
  Quaternion,
  QuaternionKeyframeTrack,
  VectorKeyframeTrack,
} from "three";
import { describe, expect, it } from "vitest";
import {
  ARM_BONES,
  armsUsed,
  faceForward,
  poseFromStart,
  startAction,
  withoutTracks,
} from "../src/renderers/vrm-clips";

function quaternionTrack(name: string, ...rotations: Quaternion[]): QuaternionKeyframeTrack {
  return new QuaternionKeyframeTrack(
    `${name}.quaternion`,
    rotations.map((_, i) => i),
    rotations.flatMap((q) => q.toArray()),
  );
}

// Keyframe values are stored as 32-bit floats, so compare them approximately.
function close(values: number[]): unknown[] {
  return values.map((v) => expect.closeTo(v, 6));
}

describe("faceForward", () => {
  const rest = { x: 0.01, z: -0.02 };

  it("removes the hips turn but keeps the tilt", () => {
    const turned = new Quaternion().setFromEuler(new Euler(0.349, Math.PI / 2, 0, "XYZ"));
    const clip = new AnimationClip("c", 1, [quaternionTrack("hips", turned, turned)]);
    const values = faceForward(clip, "hips", rest).tracks[0]?.values ?? [];
    const expected = new Quaternion().setFromEuler(new Euler(0.349, 0, 0));
    const got = new Quaternion().fromArray(values, 0);
    expect(Math.abs(got.dot(expected))).toBeCloseTo(1, 6);
  });

  it("holds the hips over the rest spot and keeps the height", () => {
    const position = new VectorKeyframeTrack("hips.position", [0], [0.3, 0.9, -0.2]);
    const clip = new AnimationClip("c", 1, [position]);
    expect(Array.from(faceForward(clip, "hips", rest).tracks[0]?.values ?? [])).toEqual(
      close([rest.x, 0.9, rest.z]),
    );
  });

  it("leaves a clip without hips tracks unchanged", () => {
    const head = new Quaternion().setFromEuler(new Euler(0.1, 0.8, 0));
    const clip = new AnimationClip("c", 1, [quaternionTrack("head", head)]);
    const result = faceForward(clip, "hips", rest);
    expect(Array.from(result.tracks[0]?.values ?? [])).toEqual(close(head.toArray()));
  });

  it("does not change the clip it was given", () => {
    const turned = new Quaternion().setFromEuler(new Euler(0, 1, 0));
    const clip = new AnimationClip("c", 1, [quaternionTrack("hips", turned)]);
    faceForward(clip, "hips", rest);
    expect(Array.from(clip.tracks[0]?.values ?? [])).toEqual(close(turned.toArray()));
  });
});

describe("armsUsed", () => {
  it("needs at least two percent of the vertices on arm bones", () => {
    expect(armsUsed(1, 100)).toBe(false);
    expect(armsUsed(5, 100)).toBe(true);
    expect(armsUsed(0, 0)).toBe(false);
  });

  it("covers the arms, hands and fingers but not the body", () => {
    expect(ARM_BONES).toContain("leftUpperArm");
    expect(ARM_BONES).toContain("rightHand");
    expect(ARM_BONES).toContain("leftLittleDistal");
    expect(ARM_BONES).not.toContain("chest");
  });
});

describe("withoutTracks", () => {
  it("drops only the named nodes and keeps the duration", () => {
    const q = new Quaternion();
    const clip = new AnimationClip("c", 3, [quaternionTrack("arm", q), quaternionTrack("head", q)]);
    const result = withoutTracks(clip, new Set(["arm"]));
    expect(result.tracks.map((t) => t.name)).toEqual(["head.quaternion"]);
    expect(result.duration).toBe(3);
  });
});

function rig(): { root: Group; head: Object3D } {
  const root = new Group();
  const head = new Object3D();
  head.name = "head";
  root.add(head);
  return { root, head };
}

const TILT = new Quaternion().setFromEuler(new Euler(0.5, 0, 0));

describe("poseFromStart", () => {
  it("leaves each bone in its clip's first pose", () => {
    const { root, head } = rig();
    const clip = new AnimationClip("c", 1, [quaternionTrack("head", TILT, new Quaternion())]);
    poseFromStart(clip, root);
    expect(head.quaternion.toArray()).toEqual(close(TILT.toArray()));
  });
});

describe("startAction", () => {
  it("holds the last frame when a clip that plays once ends", () => {
    const { root, head } = rig();
    const clip = new AnimationClip("c", 1, [quaternionTrack("head", new Quaternion(), TILT)]);
    const mixer = new AnimationMixer(root);
    startAction(mixer, clip, LoopOnce, 1, 0);
    mixer.update(0.5);
    mixer.update(1);
    expect(head.quaternion.toArray()).toEqual(close(TILT.toArray()));
  });
});
