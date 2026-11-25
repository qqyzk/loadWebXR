"""Minimal glTF 2.0 reader/writer (.glb and .gltf with external buffers/images)."""
from __future__ import annotations
import io, json, struct
from pathlib import Path
import numpy as np
from PIL import Image

COMP = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


class Gltf:
    def __init__(self, path: Path):
        self.path = Path(path)
        raw = self.path.read_bytes()
        if raw[:4] == b"glTF":
            jl = struct.unpack("<I", raw[12:16])[0]
            self.json = json.loads(raw[20:20 + jl])
            s = 20 + jl
            bl = struct.unpack("<I", raw[s:s + 4])[0]
            self.buffers = [raw[s + 8:s + 8 + bl]]
        else:
            self.json = json.loads(raw)
            self.buffers = [(self.path.parent / b["uri"]).read_bytes() for b in self.json.get("buffers", [])]

    def view(self, i) -> bytes:
        v = self.json["bufferViews"][i]
        s = v.get("byteOffset", 0)
        return self.buffers[v["buffer"]][s:s + v["byteLength"]]

    def accessor(self, i, raw: bool = False) -> np.ndarray:
        """Accessor values; normalized integers are mapped to [0, 1] unless raw."""
        a = self.json["accessors"][i]
        dt = np.dtype(COMP[a["componentType"]]); w = WIDTH[a["type"]]
        v = self.json["bufferViews"][a["bufferView"]]
        stride = v.get("byteStride") or dt.itemsize * w
        data = self.view(a["bufferView"])
        off = a.get("byteOffset", 0)
        out = np.ndarray((a["count"], w), dt, buffer=data, offset=off, strides=(stride, dt.itemsize)).copy()
        if not raw and a.get("normalized") and dt != np.float32:
            out = out.astype(np.float32) / np.iinfo(dt).max
        return out

    def image(self, i) -> tuple[Image.Image, bytes]:
        im = self.json["images"][i]
        data = self.view(im["bufferView"]) if "bufferView" in im else (self.path.parent / im["uri"]).read_bytes()
        pil = Image.open(io.BytesIO(data)); pil.load()
        return pil, data
