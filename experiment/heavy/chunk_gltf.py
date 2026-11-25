"""
Hierarchy-preserving, texture-aware chunker for glTF models with skins and
animations (model-splitter/split-by-plan.js flattens the node hierarchy and
drops animations, so animated models chunked by it no longer move).

Every chunk keeps the full node hierarchy and the skins; chunk 1 also carries the
animations. Each node's mesh is cut into pieces: triangles are ordered by UV
centroid along the wider UV axis, so every piece covers one band of the texture,
and a primitive is cut into enough pieces that each covers at most ~1/k of the
texture area. Pieces are spread over k chunks. The loader (a-assets-prism.js
combineChunks) attaches each mesh of chunks 2..k to the node of the same name in
chunk 1 and rebinds skinned meshes to chunk 1's bones.

Output: <dst>/model_chunk_<i>.gltf/.bin, images referenced from the source
directory; crop_chunk() then gives each piece its own texture crop.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from gltfio import COMP, WIDTH, Gltf

ARRAY, ELEMENTS = 34962, 34963


def triangles(g: Gltf, prim: dict) -> np.ndarray:
    if prim.get("mode", 4) != 4:
        raise SystemExit("[error] only triangle lists are supported")
    if "indices" in prim:
        return g.accessor(prim["indices"]).reshape(-1, 3).astype(np.int64)
    n = g.json["accessors"][prim["attributes"]["POSITION"]]["count"]
    return np.arange(n, dtype=np.int64).reshape(-1, 3)


def cut_primitive(g: Gltf, prim: dict, k: int, total_tris: int) -> list[np.ndarray]:
    """Triangle index sets of the pieces of one primitive."""
    tris = triangles(g, prim)
    if "TEXCOORD_0" in prim["attributes"]:
        uv = g.accessor(prim["attributes"]["TEXCOORD_0"]).astype(np.float64)
        cent = uv[tris].mean(axis=1)
        spread = np.ptp(uv, axis=0)
        order = np.argsort(cent[:, 0] if spread[0] >= spread[1] else cent[:, 1], kind="stable")
        area = float(min(1.0, spread[0] * spread[1]))
    else:
        order, area = np.arange(len(tris)), 0.0
    pieces = max(1, math.ceil(area * k - 1e-9), math.ceil(len(tris) * k / max(total_tris, 1) - 1e-9))
    pieces = min(pieces, len(tris))
    return [order[i * len(order) // pieces:(i + 1) * len(order) // pieces] for i in range(pieces)]


class Writer:
    """Builds one chunk's buffer."""

    def __init__(self):
        self.data = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add_view(self, raw: bytes, target: int | None = None, stride: int | None = None) -> int:
        self.data.extend(b"\x00" * (-len(self.data) % 4))
        view = {"buffer": 0, "byteOffset": len(self.data), "byteLength": len(raw)}
        if target:
            view["target"] = target
        if stride:
            view["byteStride"] = stride
        self.data.extend(raw)
        self.views.append(view)
        return len(self.views) - 1

    def add_array(self, arr: np.ndarray, template: dict, target: int | None) -> int:
        dt = np.dtype(COMP[template["componentType"]])
        arr = np.ascontiguousarray(arr.astype(dt))
        acc = {k: v for k, v in template.items() if k not in ("bufferView", "byteOffset", "count", "min", "max", "sparse")}
        acc["bufferView"] = self.add_view(arr.tobytes(), target)
        acc["count"] = int(arr.shape[0])
        self.accessors.append(acc)
        return len(self.accessors) - 1

    def copy_accessor(self, g: Gltf, index: int) -> int:
        src = g.json["accessors"][index]
        arr = g.accessor(index, raw=True)
        new = self.add_array(arr, src, None)
        for key in ("min", "max"):
            if key in src:
                self.accessors[new][key] = src[key]
        return new


def chunk(src: Path, dst: Path, k: int) -> int:
    """Write ~k chunks of `src` into `dst`; returns the number written."""
    g = Gltf(src)
    j = g.json
    if any("targets" in p for m in j.get("meshes", []) for p in m["primitives"]):
        raise SystemExit(f"[error] morph targets are not supported: {src}")
    total = sum(len(triangles(g, p)) for m in j.get("meshes", []) for p in m["primitives"])
    pieces = []  # (mesh index, primitive index, triangle ids, size)
    for mi, mesh in enumerate(j.get("meshes", [])):
        for pi, prim in enumerate(mesh["primitives"]):
            for ids in cut_primitive(g, prim, k, total):
                pieces.append((mi, pi, ids))
    n_chunks = min(k, len(pieces))
    if n_chunks < 2:
        return 1
    # balance triangles over chunks (largest piece first)
    load = [0] * n_chunks
    assign: list[list] = [[] for _ in range(n_chunks)]
    for piece in sorted(pieces, key=lambda p: -len(p[2])):
        c = load.index(min(load))
        assign[c].append(piece)
        load[c] += len(piece[2])

    dst.mkdir(parents=True, exist_ok=True)
    rel_images = []
    for i, im in enumerate(j.get("images", [])):
        if "uri" in im:  # external image next to the source file
            rel_images.append({**im, "uri": str(Path("..") / im["uri"])})
        else:  # embedded (.glb): write it next to the chunks
            pil, data = g.image(i)
            name = f"{src.stem}_textures/{i}{'.jpg' if pil.format == 'JPEG' else '.png'}"
            (dst / name).parent.mkdir(parents=True, exist_ok=True)
            (dst / name).write_bytes(data)
            rel_images.append({"uri": name, "mimeType": "image/jpeg" if pil.format == "JPEG" else "image/png"})
    for c, own in enumerate(assign, start=1):
        w = Writer()
        out = {k2: json.loads(json.dumps(v)) for k2, v in j.items()
               if k2 not in ("buffers", "bufferViews", "accessors", "meshes", "animations", "images")}
        out["images"] = rel_images
        # skins
        for skin in out.get("skins", []):
            if "inverseBindMatrices" in skin:
                skin["inverseBindMatrices"] = w.copy_accessor(g, skin["inverseBindMatrices"])
        # meshes: one per source mesh that has pieces in this chunk
        by_mesh: dict[int, list] = {}
        for mi, pi, ids in own:
            by_mesh.setdefault(mi, []).append((pi, ids))
        meshes, mesh_map = [], {}
        for mi, parts in sorted(by_mesh.items()):
            prims = []
            for pi, ids in parts:
                prim = j["meshes"][mi]["primitives"][pi]
                tris = triangles(g, prim)[ids]
                used, inverse = np.unique(tris.ravel(), return_inverse=True)
                attrs = {}
                for name, acc_index in prim["attributes"].items():
                    arr = g.accessor(acc_index, raw=True)[used]
                    tmpl = j["accessors"][acc_index]
                    new = w.add_array(arr, tmpl, ARRAY)
                    if name == "POSITION":
                        w.accessors[new]["min"] = arr.min(0).tolist()
                        w.accessors[new]["max"] = arr.max(0).tolist()
                    attrs[name] = new
                idx_type = 5123 if len(used) < 65536 else 5125
                idx = w.add_array(inverse.reshape(-1, 1), {"componentType": idx_type, "type": "SCALAR"}, ELEMENTS)
                new_prim = {k2: v for k2, v in prim.items() if k2 not in ("attributes", "indices")}
                new_prim.update(attributes=attrs, indices=idx)
                prims.append(new_prim)
            mesh = {k2: v for k2, v in j["meshes"][mi].items() if k2 != "primitives"}
            mesh["primitives"] = prims
            mesh_map[mi] = len(meshes)
            meshes.append(mesh)
        out["meshes"] = meshes
        for node in out.get("nodes", []):
            if "mesh" in node:
                if node["mesh"] in mesh_map:
                    node["mesh"] = mesh_map[node["mesh"]]
                else:
                    del node["mesh"]
                    node.pop("skin", None)
        # animations only in chunk 1
        if c == 1 and j.get("animations"):
            anims = json.loads(json.dumps(j["animations"]))
            for anim in anims:
                for sampler in anim["samplers"]:
                    sampler["input"] = w.copy_accessor(g, sampler["input"])
                    sampler["output"] = w.copy_accessor(g, sampler["output"])
            out["animations"] = anims
        w.data.extend(b"\x00" * (-len(w.data) % 4))
        out["buffers"] = [{"byteLength": len(w.data), "uri": f"model_chunk_{c}.bin"}]
        out["bufferViews"] = w.views
        out["accessors"] = w.accessors
        (dst / f"model_chunk_{c}.bin").write_bytes(bytes(w.data))
        (dst / f"model_chunk_{c}.gltf").write_text(json.dumps(out), encoding="utf-8")
    return n_chunks
