#!/usr/bin/env python3
"""
Build the remade museum (app key musheavy): Virtual-Reality-Museum with
higher-resolution P2 exhibits and texture-aware chunks for the paintings.

Exhibits (P2), geometry / placement / priority unchanged:
  paintings  acropolis, good_samaritan, moonlight: 2-triangle quads; base-color
             texture 1024 -> --painting-size (default 4096)
  statues    the other six: base-color texture 1024 -> --statue-size (2048)
Textures are upscaled with Lanczos (more pixels, no new detail) and stored as
JPEG quality 90 unless they have real transparency.

Chunks:
  paintings  A painting's cost is its texture upload, which one draw cannot
             split. A painting is chunked into k strips along its longer side;
             each strip is a quad with its own crop of the texture, so every
             chunk uploads 1/k of the pixels. k = ceil(upload time of the full
             texture / frame budget) per profile, the rule of
             visualize/analyze_profile_for_chunking.py (budget = 16.7 ms minus
             the profile's safety margin: 4g_20 -> 20 %, 4g_30 -> 30 %, 4g_50 -> 50 %).
  statues    the original chunk plan of mus (geometry chunks sharing a texture),
             re-textured.
The chunk reports are written to model-splitter/results/musheavy/.

The variant lives in realCase/Virtual-Reality-Museum-heavy; unchanged files are
symlinks to the original application, which is never modified.

Usage: python3 experiment/make_heavy_mus.py --upload-ms MS [--force]
  MS: main-thread time to upload one --painting-size texture on the target phone
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import shutil
import struct
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "realCase" / "Virtual-Reality-Museum-master"
DST = ROOT / "realCase" / "Virtual-Reality-Museum-heavy"
REPORTS_SRC = ROOT / "model-splitter" / "results" / "mus"
REPORTS_DST = ROOT / "model-splitter" / "results" / "musheavy"
PAINTINGS = ["acropolis", "good_samaritan", "moonlight"]
STATUES = ["david", "lion", "greek_bust", "old_man", "nefertiti", "david_bike_hall_3"]
PROFILES = {"4g_20": 0.2, "4g_30": 0.3, "4g_50": 0.5}
FRAME_MS = 1000 / 60
GENERATED = (".exp-", "exp-measure.js", "exp-stages.js")
CLAMP = 33071


def link(src: Path, dst: Path) -> None:
    dst.symlink_to(os.path.relpath(src, dst.parent))


def encode(image: Image.Image) -> tuple[bytes, str]:
    out = io.BytesIO()
    if image.mode in ("RGBA", "LA") and image.getchannel("A").getextrema()[0] < 255:
        image.convert("RGBA").save(out, "PNG", optimize=True)
        return out.getvalue(), "image/png"
    image.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue(), "image/jpeg"


class Upscaler:
    """Upscale each distinct image once, so chunks and models share identical bytes."""

    def __init__(self):
        self.cache: dict[tuple[str, int], Image.Image] = {}

    def image(self, data: bytes, size: int) -> Image.Image:
        key = (hashlib.sha1(data).hexdigest(), size)
        if key not in self.cache:
            image = Image.open(io.BytesIO(data))
            image.load()
            scale = size / max(image.size)
            self.cache[key] = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
        return self.cache[key]

    def __call__(self, data: bytes, size: int) -> tuple[bytes, str]:
        return encode(self.image(data, size))


def read_glb(path: Path):
    raw = path.read_bytes()
    magic, version, _ = struct.unpack("<4sII", raw[:12])
    json_len, json_type = struct.unpack("<I4s", raw[12:20])
    if magic != b"glTF" or version != 2 or json_type != b"JSON":
        raise SystemExit(f"[error] not a glTF 2 binary: {path}")
    gltf = json.loads(raw[20:20 + json_len])
    start = 20 + json_len
    bin_len, bin_type = struct.unpack("<I4s", raw[start:start + 8])
    if bin_type != b"BIN\x00" or len(gltf.get("buffers", [])) != 1:
        raise SystemExit(f"[error] unexpected buffer layout: {path}")
    return gltf, raw[start + 8:start + 8 + bin_len]


def view_bytes(gltf, binary, index):
    view = gltf["bufferViews"][index]
    start = view.get("byteOffset", 0)
    return binary[start:start + view["byteLength"]]


def write_glb(path: Path, gltf, binary: bytes) -> None:
    text = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    binary += b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(text) + 8 + len(binary)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", len(text), b"JSON") + text +
                     struct.pack("<I4s", len(binary), b"BIN\x00") + binary)


def rewrite_glb(src: Path, dst: Path, upscale: Upscaler, size: int) -> None:
    """Same model with its images upscaled to `size`."""
    gltf, old_bin = read_glb(src)
    replacement = {}
    for image in gltf.get("images", []):
        data, mime = upscale(view_bytes(gltf, old_bin, image["bufferView"]), size)
        replacement[image["bufferView"]] = data
        image["mimeType"] = mime
    new_bin = bytearray()
    for index, view in enumerate(gltf["bufferViews"]):
        data = replacement.get(index, view_bytes(gltf, old_bin, index))
        new_bin.extend(b"\x00" * (-len(new_bin) % 4))
        view["byteOffset"] = len(new_bin)
        view["byteLength"] = len(data)
        new_bin.extend(data)
    new_bin.extend(b"\x00" * (-len(new_bin) % 4))
    gltf["buffers"][0]["byteLength"] = len(new_bin)
    write_glb(dst, gltf, bytes(new_bin))


def rewrite_chunk_dir(src: Path, dst: Path, upscale: Upscaler, size: int) -> None:
    """Geometry chunks of the original plan, with their shared image upscaled."""
    dst.mkdir()
    written = {}
    for gltf_path in sorted(src.glob("*.gltf")):
        gltf = json.loads(gltf_path.read_text(encoding="utf-8"))
        for image in gltf.get("images", []):
            uri = image["uri"]
            if uri not in written:
                data, mime = upscale((src / uri).read_bytes(), size)
                new_uri = str(Path(uri).with_suffix(".png" if mime == "image/png" else ".jpg"))
                (dst / new_uri).parent.mkdir(parents=True, exist_ok=True)
                (dst / new_uri).write_bytes(data)
                written[uri] = (new_uri, mime)
            image["uri"], mime = written[uri]
            if "mimeType" in image:
                image["mimeType"] = mime
        (dst / gltf_path.name).write_text(json.dumps(gltf), encoding="utf-8")
    for bin_path in src.glob("*.bin"):
        link(bin_path, dst / bin_path.name)


def floats(data: bytes, count: int, width: int):
    values = struct.unpack(f"<{count * width}f", data[:count * width * 4])
    return [values[i * width:(i + 1) * width] for i in range(count)]


def painting_quad(gltf, binary):
    """Corners of a single-quad painting: uv corner -> (position, normal)."""
    if len(gltf["meshes"]) != 1 or len(gltf["meshes"][0]["primitives"]) != 1:
        raise SystemExit("[error] painting is not a single primitive")
    prim = gltf["meshes"][0]["primitives"][0]
    attrs = {}
    for name, width in (("POSITION", 3), ("NORMAL", 3), ("TEXCOORD_0", 2)):
        acc = gltf["accessors"][prim["attributes"][name]]
        attrs[name] = floats(view_bytes(gltf, binary, acc["bufferView"])[acc.get("byteOffset", 0):], acc["count"], width)
    corners = {}
    for pos, nor, uv in zip(attrs["POSITION"], attrs["NORMAL"], attrs["TEXCOORD_0"]):
        key = (round(uv[0]), round(uv[1]))
        if abs(uv[0] - key[0]) > 1e-4 or abs(uv[1] - key[1]) > 1e-4:
            raise SystemExit("[error] painting UVs are not the unit square")
        corners[key] = (pos, nor)
    if len(corners) != 4:
        raise SystemExit("[error] painting is not a quad")
    return corners, prim


def lerp(a, b, t):
    return [x + (y - x) * t for x, y in zip(a, b)]


def bilinear(corners, u, v, which):
    bottom = lerp(corners[(0, 0)][which], corners[(1, 0)][which], u)
    top = lerp(corners[(0, 1)][which], corners[(1, 1)][which], u)
    return lerp(bottom, top, v)


def write_painting_chunks(src_glb: Path, dst: Path, k: int, image: Image.Image) -> None:
    """Split a painting into k strips, each with its own texture crop."""
    gltf, binary = read_glb(src_glb)
    corners, prim = painting_quad(gltf, binary)
    length = lambda a, b: math.dist(corners[a][0], corners[b][0])
    along_u = length((0, 0), (1, 0)) >= length((0, 0), (0, 1))
    pixels = image.width if along_u else image.height
    cuts = [round(i * pixels / k) for i in range(k + 1)]
    normal = corners[(0, 0)][1]
    material = json.loads(json.dumps(gltf["materials"][prim["material"]]))
    material["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0, "texCoord": 0}
    sampler = dict(gltf["samplers"][gltf["textures"][0].get("sampler", 0)]) if gltf.get("samplers") else {}
    sampler.update(wrapS=CLAMP, wrapT=CLAMP)
    name = src_glb.stem
    tex_dir = f"{name}_textures"
    (dst / tex_dir).mkdir(parents=True)

    for i in range(k):
        t0, t1 = cuts[i] / pixels, cuts[i + 1] / pixels
        box = (cuts[i], 0, cuts[i + 1], image.height) if along_u else (0, cuts[i], image.width, cuts[i + 1])
        data, mime = encode(image.crop(box))
        uri = f"{tex_dir}/tile_{i + 1}.{'png' if mime == 'image/png' else 'jpg'}"
        (dst / uri).write_bytes(data)
        quad = [(0, 0), (1, 0), (1, 1), (0, 1)]
        pos, uvs = [], []
        for a, b in quad:
            u, v = (t0 + (t1 - t0) * a, b) if along_u else (a, t0 + (t1 - t0) * b)
            pos.append(bilinear(corners, u, v, 0))
            uvs.append((a, b))
        tri = [0, 1, 2, 0, 2, 3]
        e1 = [p - q for p, q in zip(pos[1], pos[0])]
        e2 = [p - q for p, q in zip(pos[2], pos[0])]
        face = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]]
        if sum(f * n for f, n in zip(face, normal)) < 0:
            tri = [0, 2, 1, 0, 3, 2]
        blob = (struct.pack("<12f", *[c for p in pos for c in p]) + struct.pack("<12f", *(normal * 4)) +
                struct.pack("<8f", *[c for uv in uvs for c in uv]) + struct.pack("<6H", *tri) + b"\x00\x00")
        chunk = {
            "asset": {"version": "2.0", "generator": "make_heavy_mus.py"},
            "scenes": [{"nodes": [0]}], "scene": 0,
            "nodes": [{"name": f"{name}_chunk{i + 1}", "mesh": 0}],
            "meshes": [{"primitives": [{"mode": 4, "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2},
                                        "indices": 3, "material": 0}]}],
            "materials": [material], "textures": [{"sampler": 0, "source": 0}], "samplers": [sampler],
            "images": [{"uri": uri, "mimeType": mime}],
            "buffers": [{"byteLength": len(blob), "uri": f"model_chunk_{i + 1}.bin"}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": 48, "target": 34962, "byteStride": 12},
                {"buffer": 0, "byteOffset": 48, "byteLength": 48, "target": 34962, "byteStride": 12},
                {"buffer": 0, "byteOffset": 96, "byteLength": 32, "target": 34962, "byteStride": 8},
                {"buffer": 0, "byteOffset": 128, "byteLength": 12, "target": 34963}],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3",
                 "min": [min(p[j] for p in pos) for j in range(3)], "max": [max(p[j] for p in pos) for j in range(3)]},
                {"bufferView": 1, "componentType": 5126, "count": 4, "type": "VEC3"},
                {"bufferView": 2, "componentType": 5126, "count": 4, "type": "VEC2"},
                {"bufferView": 3, "componentType": 5123, "count": 6, "type": "SCALAR"}],
        }
        (dst / f"model_chunk_{i + 1}.bin").write_bytes(blob)
        (dst / f"model_chunk_{i + 1}.gltf").write_text(json.dumps(chunk), encoding="utf-8")


def original_statue_plan() -> dict[str, dict[str, int]]:
    plan = {}
    for profile in PROFILES:
        rows = json.loads((REPORTS_SRC / f"chunk_report_{profile}.json").read_text(encoding="utf-8"))
        plan[profile] = {row["模型"]: row["实际"] for row in rows
                         if isinstance(row.get("实际"), int) and row["实际"] >= 2 and Path(row["模型"]).stem in STATUES}
    return plan


def main(argv) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--upload-ms", type=float, required=True,
                        help="main-thread upload time of one painting texture on the target phone")
    parser.add_argument("--painting-size", type=int, default=4096)
    parser.add_argument("--statue-size", type=int, default=2048)
    parser.add_argument("--max-k", type=int, default=16)
    parser.add_argument("--force", action="store_true", help="rebuild an existing variant directory")
    args = parser.parse_args(argv)

    if DST.exists():
        if not args.force:
            raise SystemExit(f"[error] {DST} exists; use --force to rebuild it")
        shutil.rmtree(DST)  # removes symlinks themselves, never their targets
    DST.mkdir()
    upscale = Upscaler()

    painting_k = {p: min(args.max_k, max(2, math.ceil(args.upload_ms / (FRAME_MS * (1 - m)))))
                  for p, m in PROFILES.items()}
    statue_plan = original_statue_plan()
    reports, chunk_dirs = {}, {}
    for profile, k in painting_k.items():
        rows = [{"模型": f"models/{name}.glb", "要求分成几块": k, "实际": k} for name in PAINTINGS]
        rows += [{"模型": src, "要求分成几块": n, "实际": n} for src, n in statue_plan[profile].items()]
        reports[profile] = rows
        for row in rows:
            chunk_dirs[f"{Path(row['模型']).name}_split_{profile}_{row['实际']}chunks"] = Path(row["模型"]).stem

    for entry in SRC.iterdir():
        if entry.name.startswith(".git") or any(mark in entry.name for mark in GENERATED) or \
                entry.name in ("models", "mylib", "index.html"):
            continue
        link(entry, DST / entry.name)
    shutil.copy2(SRC / "index.html", DST / "index.html")
    (DST / "mylib").mkdir()
    for entry in (SRC / "mylib").iterdir():
        if not entry.name.startswith("my-aframe-"):
            link(entry, DST / "mylib" / entry.name)

    models = SRC / "models"
    (DST / "models").mkdir()
    size_of = {**{n: args.painting_size for n in PAINTINGS}, **{n: args.statue_size for n in STATUES}}
    for entry in models.iterdir():
        target = DST / "models" / entry.name
        owner = entry.name.split(".glb")[0]
        if entry.name.endswith(".glb") and entry.stem in size_of:
            rewrite_glb(entry, target, upscale, size_of[entry.stem])
        elif "_split_" in entry.name and owner in PAINTINGS:
            continue  # replaced by texture-aware chunks below
        elif entry.name in chunk_dirs:
            rewrite_chunk_dir(entry, target, upscale, size_of[owner])
        else:
            link(entry, target)
    for dir_name, owner in chunk_dirs.items():
        if owner in PAINTINGS:
            gltf, binary = read_glb(models / f"{owner}.glb")
            image = upscale.image(view_bytes(gltf, binary, gltf["images"][0]["bufferView"]), args.painting_size)
            write_painting_chunks(models / f"{owner}.glb", DST / "models" / dir_name, int(dir_name.split("_")[-1][:-6]), image)

    REPORTS_DST.mkdir(parents=True, exist_ok=True)
    for profile, rows in reports.items():
        (REPORTS_DST / f"chunk_report_{profile}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
                                                                  encoding="utf-8")
    print(f"[done] paintings {args.painting_size}px, statues {args.statue_size}px; painting chunks per profile {painting_k}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
