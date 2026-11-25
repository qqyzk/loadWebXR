#!/usr/bin/env python3
"""
Build a remade variant of tale or hallo: heavier textures on selected models and
texture-aware chunks.

For each selected model the textures are upscaled (Lanczos; more pixels, no new
detail; JPEG 90 unless real transparency). Models whose texture upload exceeds
the frame budget are chunked by chunk_gltf.py (hierarchy, skins and animations
kept; pieces are bands of the texture), and every piece then carries only the
crop of each texture its UVs cover.

Chunk count per profile follows visualize/analyze_profile_for_chunking.py:
k = ceil(upload time / budget), budget = 16.7 ms x (1 - margin), margin 20/30/50 %
for 4g_20/30/50. Upload time = UPLOAD_MS_PER_MPX x texture megapixels (Pixel 6:
4096^2 texture, max of 5 uploads 89.5 ms).

The variant directory mirrors the application with symlinks; directories into
which gen_pages.py writes and the models directory are real directories, so the
original application is never modified.

Usage: python3 experiment/heavy/build_variant.py tale|hallo [--force]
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

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gltfio import Gltf  # noqa: E402
import chunk_gltf  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REALCASE = ROOT / "realCase"
UPLOAD_MS_PER_MPX = 89.5 / (4096 * 4096 / 1e6)
PROFILES = {"4g_20": 0.2, "4g_30": 0.3, "4g_50": 0.5}
FRAME_MS = 1000 / 60
MAX_K = 16
CLAMP = 33071
PAD = 4

APPS = {
    "tale": {
        "src": "EllieTale-WebXR-main", "dst": "EllieTale-WebXR-heavy", "models": "item",
        "real_dirs": ["html", "lib"], "copy": ["index.html"], "lib": "lib",
        # model -> scale factor of its textures
        # characters: only their 2048 px atlas is upscaled (small secondary textures stay)
        "min_side": {"Elly_2k_03.glb": 2048, "Noah_hunter_v1.01.glb": 2048},
        "scale": {"Elly_2k_03.glb": 2, "Noah_hunter_v1.01.glb": 2, "Beach_prop_fishingRod_01.glb": 2,
                  "Beach_prop_sharky_01.glb": 2, "Beach_prop_octopus_01.glb": 2, "Beach_prop_shrimp_01.glb": 2,
                  "Beach_prop_whale_01.glb": 2, "Beach_prop_ship_01.glb": 2, "Beach_prop_ball_01.glb": 2},
        # node-animated props are not chunked (chunks would rename the animated nodes)
        "no_chunk": {"Beach_prop_fishingRod_01.glb", "Beach_prop_sharky_01.glb", "Beach_prop_octopus_01.glb",
                     "Beach_prop_shrimp_01.glb", "Beach_prop_whale_01.glb", "Beach_prop_ship_01.glb",
                     "Beach_prop_ball_01.glb"},
    },
    "hallo": {
        "src": "hallovreen-master", "dst": "hallovreen-heavy", "models": "models",
        "real_dirs": ["mylib"], "copy": ["index.html"], "lib": "mylib",
        "scale": {f"{n}.gltf": 4 for n in ("skeleton", "witch", "vampire", "pumpkin_happy", "pumpkin_evil", "hand", "feet")},
        "no_chunk": set(),
    },
}


def link(src: Path, dst: Path) -> None:
    dst.symlink_to(os.path.relpath(src, dst.parent))


def encode(image: Image.Image) -> tuple[bytes, str]:
    out = io.BytesIO()
    if image.mode in ("RGBA", "LA", "P") and image.convert("RGBA").getchannel("A").getextrema()[0] < 255:
        image.convert("RGBA").save(out, "PNG", optimize=True)
        return out.getvalue(), "image/png"
    image.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue(), "image/jpeg"


def ext(mime: str) -> str:
    return ".png" if mime == "image/png" else ".jpg"


def upscale(image: Image.Image, factor: int) -> Image.Image:
    return image.resize((image.width * factor, image.height * factor), Image.LANCZOS)


# ------------------------------------------------------------ heavy sources

def write_glb(path: Path, gltf: dict, binary: bytes) -> None:
    text = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    binary += b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(text) + 8 + len(binary)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", len(text), b"JSON") + text +
                     struct.pack("<I4s", len(binary), b"BIN\x00") + binary)


def heavy_model(src: Path, dst: Path, factor: int, min_side: int = 0) -> float:
    """Write `src` with its images (those with a side >= min_side) upscaled to
    `dst`; returns texture megapixels."""
    g = Gltf(src)
    j = json.loads(json.dumps(g.json))
    mpx = 0.0
    if src.suffix == ".glb":
        replace = {}
        for i, im in enumerate(j.get("images", [])):
            pil, raw = g.image(i)
            big = upscale(pil, factor) if max(pil.size) >= min_side else pil
            mpx += big.width * big.height / 1e6
            data, mime = encode(big) if big is not pil else (raw, im.get("mimeType", "image/png"))
            replace[im["bufferView"]] = data
            im["mimeType"] = mime
        out = bytearray()
        for k, view in enumerate(j["bufferViews"]):
            data = replace.get(k, g.view(k))
            out.extend(b"\x00" * (-len(out) % 4))
            view["byteOffset"] = len(out)
            view["byteLength"] = len(data)
            out.extend(data)
        j["buffers"][0]["byteLength"] = len(out) + (-len(out) % 4)
        write_glb(dst, j, bytes(out))
    else:
        for i, im in enumerate(j.get("images", [])):
            pil, _ = g.image(i)
            big = upscale(pil, factor)
            mpx += big.width * big.height / 1e6
            data, mime = encode(big)
            uri = f"{Path(im['uri']).stem}.heavy{ext(mime)}"
            (dst.parent / uri).write_bytes(data)
            im["uri"], im["mimeType"] = uri, mime
        dst.write_text(json.dumps(j), encoding="utf-8")
    return mpx


# ------------------------------------------------------------ texture crops

def crop_chunk(chunk_path: Path) -> tuple[int, int]:
    """Give every primitive of a chunk its own crop of each of its textures,
    limited to the UV region the primitive uses (primitives that share a UV
    accessor are cropped together). Returns (pixels before, pixels after)."""
    g = Gltf(chunk_path)
    j = g.json
    buf = bytearray(g.buffers[0])
    groups: dict[int, list] = {}
    for mesh in j.get("meshes", []):
        for prim in mesh["primitives"]:
            uv = prim["attributes"].get("TEXCOORD_0")
            if uv is not None and prim.get("material") is not None:
                groups.setdefault(uv, []).append(prim)
    j.setdefault("samplers", [])
    before = after = 0
    cache: dict[tuple, int] = {}
    for n, (acc_index, prims) in enumerate(groups.items()):
        uv = g.accessor(acc_index)
        lo, hi = uv.min(0), uv.max(0)
        if lo.min() < -1e-4 or hi.max() > 1 + 1e-4:
            continue
        def texture_refs(mat):
            return [(mat, k) for k in mat if k.endswith("Texture")] + \
                   [(mat["pbrMetallicRoughness"], k) for k in mat.get("pbrMetallicRoughness", {}) if k.endswith("Texture")]
        if any(holder[k].get("texCoord", 0) != 0 or "extensions" in holder[k]
               for prim in prims for holder, k in texture_refs(j["materials"][prim["material"]])):
            continue  # other UV sets or texture transforms: keep the full textures
        u0 = v0 = 0.0
        u1 = v1 = 1.0
        first = True
        new_mat_for = {}
        for prim in prims:
            m_index = prim["material"]
            if m_index in new_mat_for:
                prim["material"] = new_mat_for[m_index]
                continue
            mat = json.loads(json.dumps(j["materials"][m_index]))
            refs = [(mat, k) for k in mat if k.endswith("Texture")] + \
                   [(mat["pbrMetallicRoughness"], k) for k in mat.get("pbrMetallicRoughness", {}) if k.endswith("Texture")]
            for holder, key in refs:
                tex = j["textures"][holder[key]["index"]]
                pil, _ = g.image(tex["source"])
                w, h = pil.size
                before += w * h
                if first:
                    box = (max(0, math.floor(lo[0] * w) - PAD), max(0, math.floor(lo[1] * h) - PAD),
                           min(w, math.ceil(hi[0] * w) + PAD), min(h, math.ceil(hi[1] * h) + PAD))
                    u0, v0, u1, v1 = box[0] / w, box[1] / h, box[2] / w, box[3] / h
                    first = False
                box = (round(u0 * w), round(v0 * h), round(u1 * w), round(v1 * h))
                key_ = (tex["source"], box)
                if key_ not in cache:
                    data, mime = encode(pil.crop(box))
                    uri = f"{chunk_path.stem}_g{n}_i{tex['source']}{ext(mime)}"
                    (chunk_path.parent / uri).write_bytes(data)
                    j["images"].append({"uri": uri, "mimeType": mime})
                    sampler = dict(j["samplers"][tex["sampler"]]) if "sampler" in tex else {}
                    sampler.update(wrapS=CLAMP, wrapT=CLAMP)
                    j["samplers"].append(sampler)
                    j["textures"].append({"source": len(j["images"]) - 1, "sampler": len(j["samplers"]) - 1})
                    cache[key_] = len(j["textures"]) - 1
                    after += (box[2] - box[0]) * (box[3] - box[1])
                holder[key] = {**holder[key], "index": cache[key_]}
            j["materials"].append(mat)
            new_mat_for[m_index] = prim["material"] = len(j["materials"]) - 1
        if first:
            continue  # no textures
        acc = j["accessors"][acc_index]
        if acc["componentType"] != 5126:
            raise SystemExit(f"[error] non-float UVs in {chunk_path}")
        view = j["bufferViews"][acc["bufferView"]]
        stride = view.get("byteStride", 8)
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        uv[:, 0] = (uv[:, 0] - u0) / (u1 - u0)
        uv[:, 1] = (uv[:, 1] - v0) / (v1 - v0)
        for i, (x, y) in enumerate(uv):
            struct.pack_into("<2f", buf, start + i * stride, float(x), float(y))
        acc["min"], acc["max"] = uv.min(0).tolist(), uv.max(0).tolist()
    # drop materials, textures and images nothing refers to any more
    used_mats = sorted({p["material"] for m in j.get("meshes", []) for p in m["primitives"] if "material" in p})
    mat_map = {o: i for i, o in enumerate(used_mats)}
    j["materials"] = [j["materials"][o] for o in used_mats]
    for m in j.get("meshes", []):
        for p in m["primitives"]:
            if "material" in p:
                p["material"] = mat_map[p["material"]]
    refs = [(h, k) for mat in j["materials"] for h in (mat, mat.get("pbrMetallicRoughness", {})) for k in h if k.endswith("Texture")]
    used_tex = sorted({h[k]["index"] for h, k in refs})
    tex_map = {o: i for i, o in enumerate(used_tex)}
    j["textures"] = [j["textures"][o] for o in used_tex]
    for h, k in refs:
        h[k]["index"] = tex_map[h[k]["index"]]
    used_img = sorted({t["source"] for t in j["textures"]})
    img_map = {o: i for i, o in enumerate(used_img)}
    j["images"] = [j["images"][o] for o in used_img]
    for t in j["textures"]:
        t["source"] = img_map[t["source"]]
    (chunk_path.parent / j["buffers"][0]["uri"]).write_bytes(bytes(buf))
    chunk_path.write_text(json.dumps(j), encoding="utf-8")
    return before, after


# ------------------------------------------------------------ chunking

def chunk_model(app_root: Path, rel: str, k: int, profile: str) -> int:
    """Split `rel` (relative to app_root) into ~k chunks (chunk_gltf.py), then give
    every piece its own texture crop; returns the chunk count."""
    tmp = app_root / f"{rel}_split_{profile}_tmp"
    n = chunk_gltf.chunk(app_root / rel, tmp, k)
    if n < 2:
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    dst = app_root / f"{rel}_split_{profile}_{n}chunks"
    tmp.rename(dst)
    pixels = [crop_chunk(dst / f"model_chunk_{i}.gltf") for i in range(1, n + 1)]
    used = {im["uri"] for c in dst.glob("model_chunk_*.gltf")
            for im in json.loads(c.read_text(encoding="utf-8")).get("images", [])}
    for f in dst.rglob("*"):
        if f.is_file() and f.suffix in (".jpg", ".png") and str(f.relative_to(dst)) not in used:
            f.unlink()
    print(f"   {rel} {profile}: {n} chunks, texture pixels {sum(p[1] for p in pixels) / 1e6:.1f} Mpx in chunks")
    return n


def main(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app", choices=sorted(APPS))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    cfg = APPS[args.app]
    src, dst = REALCASE / cfg["src"], REALCASE / cfg["dst"]
    if dst.exists():
        if not args.force:
            raise SystemExit(f"[error] {dst} exists; use --force")
        shutil.rmtree(dst)
    dst.mkdir()
    generated = (".exp-", "exp-measure.js", "exp-stages.js", "my-aframe-")
    special = set(cfg["real_dirs"]) | set(cfg["copy"]) | {cfg["models"]}
    for entry in src.iterdir():
        if entry.name.startswith(".git") or any(g in entry.name for g in generated) or entry.name in special:
            continue
        link(entry, dst / entry.name)
    for name in cfg["copy"]:
        shutil.copy2(src / name, dst / name)
    for d in cfg["real_dirs"]:
        (dst / d).mkdir()
        for entry in (src / d).iterdir():
            if any(g in entry.name for g in generated):
                continue
            if d != cfg["lib"] and entry.is_file():
                shutil.copy2(entry, dst / d / entry.name)  # scene html files are rewritten by gen_pages
            else:
                link(entry, dst / d / entry.name)

    models_src, models_dst = src / cfg["models"], dst / cfg["models"]
    models_dst.mkdir()
    for entry in models_src.iterdir():
        if entry.name in cfg["scale"] or "_split_" in entry.name:
            continue
        link(entry, models_dst / entry.name)

    reports = {p: [] for p in PROFILES}
    for name, factor in cfg["scale"].items():
        mpx = heavy_model(models_src / name, models_dst / name, factor, cfg.get("min_side", {}).get(name, 0))
        ms = UPLOAD_MS_PER_MPX * mpx
        print(f"[model] {name}: {mpx:.1f} Mpx, upload ~{ms:.0f} ms")
        if name in cfg["no_chunk"]:
            continue
        for profile, margin in PROFILES.items():
            k = min(MAX_K, math.ceil(ms / (FRAME_MS * (1 - margin))))
            if k < 2:
                continue
            n = chunk_model(dst, f"{cfg['models']}/{name}", k, profile)
            if n >= 2:
                reports[profile].append({"模型": f"{cfg['models']}/{name}", "要求分成几块": k, "实际": n})

    out = ROOT / "model-splitter" / "results" / f"{args.app}heavy"
    out.mkdir(parents=True, exist_ok=True)
    for profile, rows in reports.items():
        (out / f"chunk_report_{profile}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
                                                          encoding="utf-8")
    print(f"[done] {dst.relative_to(ROOT)}; reports in {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
