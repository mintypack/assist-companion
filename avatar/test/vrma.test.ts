import { type VRMAnimation, VRMAnimationLoaderPlugin } from "@pixiv/three-vrm-animation";
import {
  AnimationClip,
  Bone,
  Euler,
  Group,
  type Object3D,
  Quaternion,
  QuaternionKeyframeTrack,
  VectorKeyframeTrack,
} from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { describe, expect, it } from "vitest";
import { MIXAMO_BONES, toVrma } from "../scripts/vrma";

// A small Mixamo skeleton in centimetres, as FBXLoader gives it.
function skeleton(headRest = new Quaternion()): Group {
  const root = new Group();
  const bone = (name: string, parent: Object3D, x: number, y: number) => {
    const b = new Bone();
    b.name = `mixamorig${name}`;
    b.position.set(x, y, 0);
    parent.add(b);
    return b;
  };
  const hips = bone("Hips", root, 0, 100);
  const spine = bone("Spine", hips, 0, 10);
  const spine1 = bone("Spine1", spine, 0, 10);
  const spine2 = bone("Spine2", spine1, 0, 10);
  const neck = bone("Neck", spine2, 0, 15);
  const head = bone("Head", neck, 0, 10);
  head.quaternion.copy(headRest);
  bone("HeadTop_End", head, 0, 20);
  for (const [side, x] of [
    ["Left", 1],
    ["Right", -1],
  ] as const) {
    const arm = bone(`${side}Arm`, spine2, x * 15, 10);
    const forearm = bone(`${side}ForeArm`, arm, x * 25, 0);
    bone(`${side}Hand`, forearm, x * 25, 0);
  }
  root.updateMatrixWorld(true);
  return root;
}

const TURN = new Quaternion().setFromEuler(new Euler(0, Math.PI / 6, 0));

function headClip(...keys: Quaternion[]): AnimationClip {
  const times = keys.map((_, i) => (i * 2) / Math.max(1, keys.length - 1));
  return new AnimationClip("turn", 2, [
    new QuaternionKeyframeTrack(
      "mixamorigHead.quaternion",
      times,
      keys.flatMap((q) => q.toArray()),
    ),
    new QuaternionKeyframeTrack("mixamorigHeadTop_End.quaternion", [0], [0, 0, 0, 1]),
    new VectorKeyframeTrack("mixamorigHips.position", [0, 2], [0, 100, 0, 0, 102, 0]),
  ]);
}

async function load(bytes: Uint8Array): Promise<VRMAnimation> {
  const loader = new GLTFLoader();
  loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
  const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  const gltf = await loader.parseAsync(buffer as ArrayBuffer, "");
  const animation = (gltf.userData.vrmAnimations as VRMAnimation[] | undefined)?.[0];
  if (!animation) throw new Error("no VRM animation");
  return animation;
}

// The glTF JSON chunk of a GLB file.
function gltfJson(bytes: Uint8Array): { nodes: { name: string }[] } {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const length = view.getUint32(12, true);
  return JSON.parse(new TextDecoder().decode(bytes.subarray(20, 20 + length)));
}

function lastKey(track: { values: ArrayLike<number> } | undefined): Quaternion {
  if (!track) throw new Error("missing track");
  return new Quaternion().fromArray(Array.from(track.values), track.values.length - 4);
}

describe("toVrma", () => {
  it("writes a VRM animation with the clip's duration and head turn", async () => {
    const animation = await load(toVrma(skeleton(), headClip(new Quaternion(), TURN)));
    expect(animation.duration).toBeCloseTo(2, 5);
    const head = lastKey(animation.humanoidTracks.rotation.get("head"));
    expect(Math.abs(head.dot(TURN))).toBeCloseTo(1, 5);
  });

  it("converts centimetres to metres", async () => {
    const animation = await load(toVrma(skeleton(), headClip(new Quaternion(), TURN)));
    expect(animation.restHipsPosition.y).toBeCloseTo(1, 5);
    const hips = animation.humanoidTracks.translation.get("hips");
    expect(Array.from(hips?.values ?? []).slice(-3)).toEqual([
      expect.closeTo(0, 5),
      expect.closeTo(1.02, 5),
      expect.closeTo(0, 5),
    ]);
  });

  it("turns a key equal to the rest rotation into no rotation", async () => {
    const rest = new Quaternion().setFromEuler(new Euler(Math.PI / 2, 0, 0));
    const animation = await load(toVrma(skeleton(rest), headClip(rest, rest)));
    const head = lastKey(animation.humanoidTracks.rotation.get("head"));
    expect(Math.abs(head.dot(new Quaternion()))).toBeCloseTo(1, 5);
  });

  it("keeps only the mapped bones", () => {
    const bytes = toVrma(skeleton(), headClip(new Quaternion(), TURN));
    const names = gltfJson(bytes).nodes.map((node) => node.name);
    expect(names).toContain("head");
    expect(names).toContain("leftUpperArm");
    expect(names).not.toContain("HeadTop_End");
    expect(names).toHaveLength(12);
  });
});

describe("MIXAMO_BONES", () => {
  it("maps the spine, arms and fingers to VRM bones", () => {
    expect(MIXAMO_BONES.Spine1).toBe("chest");
    expect(MIXAMO_BONES.Spine2).toBe("upperChest");
    expect(MIXAMO_BONES.LeftHandPinky1).toBe("leftLittleProximal");
    expect(MIXAMO_BONES.RightHandThumb1).toBe("rightThumbMetacarpal");
  });
});
