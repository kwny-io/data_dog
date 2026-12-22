"""Pack the vendored Go2 OBJ meshes, rig transforms and license for the browser."""
from __future__ import annotations

import json
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parents[1]
MODEL = BASE / "third_party/mujoco_menagerie/unitree_go2"


def pack() -> None:
    xml = ET.parse(MODEL / "go2.xml")
    meshes = {}
    binary = bytearray()
    for obj in sorted((MODEL / "assets").glob("*.obj")):
        vertices, normals, triangles = [], [], []
        for line in obj.read_text(encoding="utf-8").splitlines():
            if line.startswith("v "):
                vertices.append(list(map(float, line.split()[1:4])))
            elif line.startswith("vn "):
                normals.append(list(map(float, line.split()[1:4])))
            elif line.startswith("f "):
                corners = [v.split("/") for v in line.split()[1:]]
                for j in range(1, len(corners) - 1):
                    triangles.extend((int(v[0]) - 1, int(v[-1]) - 1)
                                     for v in (corners[0], corners[j], corners[j + 1]))
        pairs, indices = np.unique(np.array(triangles), axis=0, return_inverse=True)
        xyz = np.array(vertices)[pairs[:, 0]]
        normal = np.array(normals)[pairs[:, 1]]
        packed = np.column_stack([xyz, normal])
        packed[:, :3] *= 1e5
        packed[:, 3:] *= 32767
        offset = len(binary)
        binary.extend(np.rint(packed).clip(-32767, 32767).astype("<i2").tobytes())
        meshes[obj.stem] = [offset, len(binary), indices.size]
        binary.extend(indices.astype("<u4").tobytes())

    bones = []

    def vec(v):
        return [float(x) for x in v.split()]

    def bone(node, parent):
        name = node.attrib["name"]
        bones.append({"name": name, "parent": parent,
                      "pos": vec(node.attrib["pos"]) if parent else [0, 0, 0],
                      "geoms": [{"key": geom.attrib["mesh"], "color": geom.attrib["material"],
                                 "q": vec(geom.get("quat", "1 0 0 0")),
                                 "p": vec(geom.get("pos", "0 0 0"))}
                                for geom in node.findall("geom[@mesh]")]})
        for child in node.findall("body"):
            bone(child, name)

    bone(xml.find("worldbody/body"), "")
    license_text = (MODEL / "LICENSE").read_text(encoding="utf-8")
    header = json.dumps({"license": license_text, "bones": bones, "meshes": meshes}).encode()
    header += b" " * (-len(header) % 4)
    out = BASE / "web/public"
    (out / "go2.bin").write_bytes(struct.pack("<I", len(header)) + header + binary)
    (out / "go2-LICENSE.txt").write_text(license_text, encoding="utf-8")


if __name__ == "__main__":
    pack()
