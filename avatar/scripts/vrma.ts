// Converts a Mixamo skeleton and clip, as FBXLoader gives them, into a VRM animation
// (.vrma): a glTF binary whose nodes are the VRM humanoid bones with no rest rotation.
import type { VRMHumanBoneName } from "@pixiv/three-vrm";
import { type AnimationClip, type Object3D, Quaternion, Vector3 } from "three";

// Mixamo bone names (without the mixamorig prefix) and the VRM bones they drive.
export const MIXAMO_BONES: Record<string, VRMHumanBoneName> = {
  Hips: "hips",
  Spine: "spine",
  Spine1: "chest",
  Spine2: "upperChest",
  Neck: "neck",
  Head: "head",
};
for (const [mixamo, vrm] of [
  ["Left", "left"],
  ["Right", "right"],
] as const) {
  const side = (name: string) => `${vrm}${name}` as VRMHumanBoneName;
  Object.assign(MIXAMO_BONES, {
    [`${mixamo}Shoulder`]: side("Shoulder"),
    [`${mixamo}Arm`]: side("UpperArm"),
    [`${mixamo}ForeArm`]: side("LowerArm"),
    [`${mixamo}Hand`]: side("Hand"),
    [`${mixamo}UpLeg`]: side("UpperLeg"),
    [`${mixamo}Leg`]: side("LowerLeg"),
    [`${mixamo}Foot`]: side("Foot"),
    [`${mixamo}ToeBase`]: side("Toes"),
    [`${mixamo}HandThumb1`]: side("ThumbMetacarpal"),
    [`${mixamo}HandThumb2`]: side("ThumbProximal"),
    [`${mixamo}HandThumb3`]: side("ThumbDistal"),
  });
  for (const [finger, name] of [
    ["Index", "Index"],
    ["Middle", "Middle"],
    ["Ring", "Ring"],
    ["Pinky", "Little"],
  ]) {
    MIXAMO_BONES[`${mixamo}Hand${finger}1`] = side(`${name}Proximal`);
    MIXAMO_BONES[`${mixamo}Hand${finger}2`] = side(`${name}Intermediate`);
    MIXAMO_BONES[`${mixamo}Hand${finger}3`] = side(`${name}Distal`);
  }
}

// Mixamo files are in centimetres; VRM uses metres.
const UNIT = 0.01;

function vrmBone(objectName: string): VRMHumanBoneName | undefined {
  return MIXAMO_BONES[objectName.replace(/^mixamorig\d*:?/, "")];
}

interface GltfNode {
  name: string;
  translation: number[];
  children?: number[];
}

// Accessors and buffer views over one binary buffer.
class BinaryBuffer {
  readonly chunks: Uint8Array[] = [];
  readonly bufferViews: { buffer: number; byteOffset: number; byteLength: number }[] = [];
  readonly accessors: Record<string, unknown>[] = [];
  byteLength = 0;

  add(array: Float32Array, type: "SCALAR" | "VEC3" | "VEC4", withRange = false): number {
    const bytes = new Uint8Array(array.buffer, array.byteOffset, array.byteLength);
    this.bufferViews.push({ buffer: 0, byteOffset: this.byteLength, byteLength: bytes.length });
    this.chunks.push(bytes);
    this.byteLength += bytes.length;
    const size = { SCALAR: 1, VEC3: 3, VEC4: 4 }[type];
    const accessor: Record<string, unknown> = {
      bufferView: this.bufferViews.length - 1,
      componentType: 5126,
      count: array.length / size,
      type,
    };
    if (withRange) {
      accessor.min = [Math.min(...array)];
      accessor.max = [Math.max(...array)];
    }
    this.accessors.push(accessor);
    return this.accessors.length - 1;
  }
}

export function toVrma(root: Object3D, clip: AnimationClip): Uint8Array {
  root.updateMatrixWorld(true);

  // Humanoid nodes in hierarchy order, each placed under its nearest mapped ancestor.
  const nodes: GltfNode[] = [];
  const sources: Object3D[] = [];
  const index = new Map<VRMHumanBoneName, number>();
  const indexOf = new Map<Object3D, number>();
  root.traverse((object) => {
    const bone = vrmBone(object.name);
    if (!bone || index.has(bone)) return;
    let parent = object.parent;
    while (parent && !indexOf.has(parent)) parent = parent.parent;
    const world = object.getWorldPosition(new Vector3());
    const parentWorld = parent ? parent.getWorldPosition(new Vector3()) : new Vector3();
    const i = nodes.length;
    nodes.push({ name: bone, translation: world.sub(parentWorld).multiplyScalar(UNIT).toArray() });
    sources.push(object);
    index.set(bone, i);
    indexOf.set(object, i);
    const parentIndex = parent ? indexOf.get(parent) : undefined;
    const parentNode = parentIndex === undefined ? undefined : nodes[parentIndex];
    if (parentNode) {
      parentNode.children ??= [];
      parentNode.children.push(i);
    }
  });
  const hips = index.get("hips");
  if (hips === undefined) throw new Error("no Mixamo hips bone found");

  const binary = new BinaryBuffer();
  const samplers: { input: number; output: number; interpolation: string }[] = [];
  const channels: { sampler: number; target: { node: number; path: string } }[] = [];
  const q = new Quaternion();
  const v = new Vector3();
  for (const track of clip.tracks) {
    const dot = track.name.lastIndexOf(".");
    const property = track.name.slice(dot + 1);
    const bone = vrmBone(track.name.slice(0, dot));
    const node = bone === undefined ? undefined : index.get(bone);
    const source = node === undefined ? undefined : sources[node];
    if (node === undefined || !source) continue;
    const values = new Float32Array(track.values.length);
    let path: "rotation" | "translation";
    if (property === "quaternion") {
      // Normalized rotation: parent rest world rotation times the key times the bone's
      // rest world rotation inverted, so a key equal to the rest pose becomes identity.
      const restInverse = source.getWorldQuaternion(new Quaternion()).invert();
      const parentRest = source.parent?.getWorldQuaternion(new Quaternion()) ?? new Quaternion();
      for (let i = 0; i + 3 < track.values.length; i += 4) {
        q.fromArray(track.values, i)
          .premultiply(parentRest)
          .multiply(restInverse)
          .toArray(values, i);
      }
      path = "rotation";
    } else if (property === "position" && bone === "hips") {
      const parentMatrix = source.parent?.matrixWorld;
      for (let i = 0; i + 2 < track.values.length; i += 3) {
        v.fromArray(track.values, i);
        if (parentMatrix) v.applyMatrix4(parentMatrix);
        v.multiplyScalar(UNIT).toArray(values, i);
      }
      path = "translation";
    } else {
      continue;
    }
    const input = binary.add(new Float32Array(track.times), "SCALAR", true);
    const output = binary.add(values, path === "rotation" ? "VEC4" : "VEC3");
    samplers.push({ input, output, interpolation: "LINEAR" });
    channels.push({ sampler: samplers.length - 1, target: { node, path } });
  }

  const humanBones = Object.fromEntries([...index].map(([name, node]) => [name, { node }]));
  const gltf = {
    asset: { version: "2.0", generator: "fbx2vrma" },
    extensionsUsed: ["VRMC_vrm_animation"],
    extensions: { VRMC_vrm_animation: { specVersion: "1.0", humanoid: { humanBones } } },
    scene: 0,
    scenes: [{ nodes: [hips] }],
    nodes,
    buffers: [{ byteLength: binary.byteLength }],
    bufferViews: binary.bufferViews,
    accessors: binary.accessors,
    animations: [{ name: clip.name, samplers, channels }],
  };
  return glb(new TextEncoder().encode(JSON.stringify(gltf)), binary.chunks);
}

// A GLB file: header, then the JSON chunk padded with spaces and the binary chunk padded
// with zeros, each to a multiple of four bytes.
function glb(json: Uint8Array, binaryParts: Uint8Array[]): Uint8Array {
  const padded = (length: number) => length + ((4 - (length % 4)) % 4);
  const binaryLength = binaryParts.reduce((sum, part) => sum + part.length, 0);
  const jsonSize = padded(json.length);
  const binarySize = padded(binaryLength);
  const total = 12 + 8 + jsonSize + 8 + binarySize;
  const out = new Uint8Array(total);
  const view = new DataView(out.buffer);
  view.setUint32(0, 0x46546c67, true);
  view.setUint32(4, 2, true);
  view.setUint32(8, total, true);
  view.setUint32(12, jsonSize, true);
  view.setUint32(16, 0x4e4f534a, true);
  out.set(json, 20);
  out.fill(0x20, 20 + json.length, 20 + jsonSize);
  const binaryStart = 20 + jsonSize;
  view.setUint32(binaryStart, binarySize, true);
  view.setUint32(binaryStart + 4, 0x004e4942, true);
  let offset = binaryStart + 8;
  for (const part of binaryParts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}
