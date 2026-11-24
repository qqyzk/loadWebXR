#!/usr/bin/env python3
"""
Build the mus-heavy workload: Virtual-Reality-Museum with heavier P2 textures.

The nine P2 exhibits keep their geometry, position, priority and chunk plan; only
their base-color texture is upscaled from 1024 to 2048 pixels (Lanczos, so no new
detail is added; JPEG quality 90 unless the image has real transparency). This is
a controlled workload for studying the scheduler under heavier P2 GPU work, not
the original application, and must be reported as such.

The variant lives in realCase/Virtual-Reality-Museum-heavy. Unchanged files are
symlinks to the original application, which is never modified.

Usage: python3 experiment/make_heavy_mus.py [--size 2048] [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import struct
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "realCase" / "Virtual-Reality-Museum-master"
DST = ROOT / "realCase" / "Virtual-Reality-Museum-heavy"
P2 = ["acropolis", "good_samaritan", "moonlight", "david", "lion", "greek_bust", "old_man", "nefertiti",
      "david_bike_hall_3"]
PROFILES = ["4g_20", "4g_30", "4g_50"]
GENERATED = (".exp-", "exp-measure.js", "exp-stages.js")


def link(src: Path, dst: Path) -> None:
    dst.symlink_to(os.path.relpath(src, dst.parent))


class Upscaler:
    """Upscale each distinct image once, so chunks and models share identical bytes."""

    def __init__(self, size: int):
        self.size = size
        self.cache: dict[str, tuple[bytes, str]] = {}

    def __call__(self, data: bytes) -> tuple[bytes, str]:
        key = hashlib.sha1(data).hexdigest()
        if key not in self.cache:
            image = Image.open(io.BytesIO(data))
            image.load()
            has_alpha = image.mode in ("RGBA", "LA") and image.getchannel("A").getextrema()[0] < 255
            scale = self.size / max(image.size)
            target = (round(image.width * scale), round(image.height * scale))
            out = io.BytesIO()
            if has_alpha:
                image.convert("RGBA").resize(target, Image.LANCZOS).save(out, "PNG", optimize=True)
                self.cache[key] = (out.getvalue(), "image/png")
            else:
                image.convert("RGB").resize(target, Image.LANCZOS).save(out, "JPEG", quality=90, optimize=True)
                self.cache[key] = (out.getvalue(), "image/jpeg")
        return self.cache[key]


def rewrite_glb(src: Path, dst: Path, upscale: Upscaler) -> None:
    raw = src.read_bytes()
    magic, version, _ = struct.unpack("<4sII", raw[:12])
    if magic != b"glTF" or version != 2:
        raise SystemExit(f"[error] not a glTF 2 binary: {src}")
    json_len, json_type = struct.unpack("<I4s", raw[12:20])
    if json_type != b"JSON":
        raise SystemExit(f"[error] first chunk is not JSON: {src}")
    gltf = json.loads(raw[20:20 + json_len])
    bin_start = 20 + json_len
    bin_len, bin_type = struct.unpack("<I4s", raw[bin_start:bin_start + 8])
    if bin_type != b"BIN\x00" or len(gltf.get("buffers", [])) != 1:
        raise SystemExit(f"[error] unexpected buffer layout: {src}")
    old_bin = raw[bin_start + 8:bin_start + 8 + bin_len]

    replacement = {}
    for image in gltf.get("images", []):
        view = gltf["bufferViews"][image["bufferView"]]
        start = view.get("byteOffset", 0)
        data, mime = upscale(old_bin[start:start + view["byteLength"]])
        replacement[image["bufferView"]] = data
        image["mimeType"] = mime

    new_bin = bytearray()
    for index, view in enumerate(gltf["bufferViews"]):
        start = view.get("byteOffset", 0)
        data = replacement.get(index, old_bin[start:start + view["byteLength"]])
        new_bin.extend(b"\x00" * (-len(new_bin) % 4))
        view["byteOffset"] = len(new_bin)
        view["byteLength"] = len(data)
        new_bin.extend(data)
    new_bin.extend(b"\x00" * (-len(new_bin) % 4))
    gltf["buffers"][0]["byteLength"] = len(new_bin)

    text = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + len(new_bin)
    dst.write_bytes(struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", len(text), b"JSON") + text +
                    struct.pack("<I4s", len(new_bin), b"BIN\x00") + bytes(new_bin))


def rewrite_chunk_dir(src: Path, dst: Path, upscale: Upscaler) -> None:
    dst.mkdir()
    written = {}
    for gltf_path in sorted(src.glob("*.gltf")):
        gltf = json.loads(gltf_path.read_text(encoding="utf-8"))
        for image in gltf.get("images", []):
            uri = image["uri"]
            if uri not in written:
                data, mime = upscale((src / uri).read_bytes())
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


def needed_chunk_dirs() -> set[str]:
    names = set()
    for profile in PROFILES:
        report = ROOT / "model-splitter" / "results" / "mus" / f"chunk_report_{profile}.json"
        for row in json.loads(report.read_text(encoding="utf-8")):
            src, count = row.get("模型"), row.get("实际")
            if isinstance(src, str) and isinstance(count, int) and count >= 2:
                names.add(f"{Path(src).name}_split_{profile}_{count}chunks")
    return names


def main(argv) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--size", type=int, default=2048)
    parser.add_argument("--force", action="store_true", help="rebuild an existing variant directory")
    args = parser.parse_args(argv)

    if DST.exists():
        if not args.force:
            raise SystemExit(f"[error] {DST} exists; use --force to rebuild it")
        shutil.rmtree(DST)  # removes symlinks themselves, never their targets
    DST.mkdir()
    upscale = Upscaler(args.size)
    chunk_dirs = needed_chunk_dirs()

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

    (DST / "models").mkdir()
    heavy_glbs = {f"{name}.glb" for name in P2}
    for entry in (SRC / "models").iterdir():
        target = DST / "models" / entry.name
        if entry.name in heavy_glbs:
            rewrite_glb(entry, target, upscale)
        elif entry.name in chunk_dirs:
            rewrite_chunk_dir(entry, target, upscale)
        else:
            link(entry, target)

    before = sum((SRC / "models" / f"{name}.glb").stat().st_size for name in P2)
    after = sum((DST / "models" / f"{name}.glb").stat().st_size for name in P2)
    print(f"[done] {len(P2)} P2 models, {len(chunk_dirs)} chunk directories, {len(upscale.cache)} distinct images")
    print(f"[size] P2 models {before / 1e6:.1f} MB -> {after / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
