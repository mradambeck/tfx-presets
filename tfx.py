#!/usr/bin/env python3
"""Read and write Pro Tools plug-in settings files (.tfx).

A .tfx file is a sequence of AAX plug-in chunks, back to back, with no file header. Each chunk is,
big-endian:

    int32    size of the whole chunk, this header included
    int32    version
    char[4]  manufacturer ID      (the plug-in's AAX manufacturer code)
    char[4]  product ID           (its AAX product code)
    char[4]  plug-in type ID      (the AAX type of the instance it was saved from)
    char[4]  chunk ID
    char[32] name                 (NUL-padded)
    ...      data                 (size - 56 bytes)

Pro Tools writes two chunks for a typical plug-in:

  'elck' "Complete Controls State", version -1: every AAX parameter's value, in the format
         described at `encode_controls`.
  the plug-in's own chunk (for JUCE plug-ins 'juce', version 0, no name): whatever the plug-in
         returns from GetChunk(), for JUCE AudioProcessor::getStateInformation() as is.

Standard library only, Python 3.9+. Use it as a module or from the command line:

    python3 tfx.py inspect <file.tfx> ...
    python3 tfx.py build <spec.json> <out.tfx>
    python3 tfx.py juce-presets <export-dir> <manufacturer> <product> <plug-in name> <out-dir>

See README.md for where Pro Tools looks for these files.
"""

from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Union

__version__ = "0.1.0"

HEADER_SIZE = 56
CONTROLS_CHUNK_ID = "elck"
CONTROLS_CHUNK_NAME = "Complete Controls State"
CONTROLS_CHUNK_VERSION = -1
CONTROLS_FORMAT_VERSION = 0x01010101
JUCE_CHUNK_ID = "juce"

Value = Union[float, int, str]


class TfxError(ValueError):
    """A file or value that doesn't fit the format."""


# ------------------------------------------------------------------------------------------------
# Four-character codes
# ------------------------------------------------------------------------------------------------

def fourcc(code: Union[str, bytes, int]) -> bytes:
    """A four-character code ('Exmp', b'Exmp' or 0x45786D70) as its 4 big-endian bytes."""
    if isinstance(code, int):
        return struct.pack(">I", code & 0xFFFFFFFF)
    raw = code.encode("mac_roman") if isinstance(code, str) else bytes(code)
    if len(raw) != 4:
        raise TfxError(f"{code!r} isn't a four-character code")
    return raw


def fourcc_text(raw: bytes) -> str:
    return raw.decode("mac_roman")


# ------------------------------------------------------------------------------------------------
# Chunks
# ------------------------------------------------------------------------------------------------

@dataclass
class Chunk:
    manufacturer: str
    product: str
    plugin_type: str
    chunk_id: str
    data: bytes
    version: int = 0
    name: str = ""
    # The name field as stored. Some writers leave uninitialised memory after the NUL; kept so a
    # parsed file serialises back to the same bytes.
    raw_name: Optional[bytes] = field(default=None, repr=False)

    def to_bytes(self) -> bytes:
        name = self.raw_name if self.raw_name is not None else self.name.encode("utf-8")
        if len(name) > 32 or (self.raw_name is None and len(name) > 31):
            raise TfxError(f"chunk name {self.name!r} is longer than 31 bytes")
        header = struct.pack(">iI", HEADER_SIZE + len(self.data), self.version & 0xFFFFFFFF)
        header += fourcc(self.manufacturer) + fourcc(self.product) + fourcc(self.plugin_type)
        header += fourcc(self.chunk_id) + name.ljust(32, b"\0")
        return header + self.data


def parse_chunks(data: bytes) -> List[Chunk]:
    chunks, offset = [], 0
    while offset < len(data):
        if len(data) - offset < HEADER_SIZE:
            raise TfxError(f"{len(data) - offset} stray bytes at offset {offset}")
        size, version = struct.unpack(">iI", data[offset:offset + 8])
        if size < HEADER_SIZE or offset + size > len(data):
            raise TfxError(f"chunk at offset {offset} claims {size} bytes")
        codes = [fourcc_text(data[offset + 8 + 4 * i: offset + 12 + 4 * i]) for i in range(4)]
        raw_name = data[offset + 24: offset + 56]
        chunks.append(Chunk(
            manufacturer=codes[0], product=codes[1], plugin_type=codes[2], chunk_id=codes[3],
            data=data[offset + HEADER_SIZE: offset + size],
            version=struct.unpack(">i", struct.pack(">I", version))[0],
            name=raw_name.split(b"\0", 1)[0].decode("utf-8", "replace"),
            raw_name=raw_name,
        ))
        offset += size
    return chunks


# ------------------------------------------------------------------------------------------------
# The "Complete Controls State" ('elck') chunk
# ------------------------------------------------------------------------------------------------

# Type prefix -> (struct format, bytes the value takes up, word aligned).
_NUMERIC = {
    "f": (">f", 4),   # float
    "l": (">i", 4),   # int32
    "d": (">d", 8),   # double
    "s": (">h", 4),   # int16, then 2 bytes of padding
}
_STRING = "r"         # NUL-terminated string, padded to a multiple of 4


@dataclass
class Control:
    """One entry of the controls chunk: a type ('d', 'f', 'l', 's' or 'r'), the AAX parameter ID
    and its value. Pro Tools saves every parameter of an AAX_CEffectParameters plug-in (JUCE's
    included) as 'd', its normalized value (0..1)."""
    type: str
    name: str
    value: Value


def _pad4(raw: bytes) -> bytes:
    return raw.ljust((len(raw) + 3) // 4 * 4, b"\0")


def encode_controls(controls: Sequence[Control]) -> bytes:
    """The controls chunk's data: the format version 01 01 01 01, then per control its name
    ("<type>_<id>", NUL-terminated, padded to a multiple of 4 bytes) and its value (big-endian;
    an int16 is followed by 2 bytes of padding, a string is NUL-terminated and padded to 4)."""
    out = struct.pack(">I", CONTROLS_FORMAT_VERSION)
    for control in controls:
        out += _pad4(f"{control.type}_{control.name}".encode("utf-8") + b"\0")
        if control.type in _NUMERIC:
            fmt, width = _NUMERIC[control.type]
            out += struct.pack(fmt, control.value).ljust(width, b"\0")
        elif control.type == _STRING:
            out += _pad4(str(control.value).encode("utf-8") + b"\0")
        else:
            raise TfxError(f"unknown control type {control.type!r}")
    return out


def decode_controls(data: bytes) -> List[Control]:
    if len(data) < 4 or struct.unpack(">I", data[:4])[0] != CONTROLS_FORMAT_VERSION:
        raise TfxError("controls chunk doesn't start with 01 01 01 01")
    controls, i = [], 4
    while i < len(data):
        end = data.index(b"\0", i)
        key = data[i:end].decode("utf-8", "replace")
        i = (end + 1 + 3) // 4 * 4
        kind, sep, name = key.partition("_")
        if not sep or len(kind) != 1:
            raise TfxError(f"control name {key!r} has no type prefix")
        if kind in _NUMERIC:
            fmt, width = _NUMERIC[kind]
            value = struct.unpack(fmt, data[i:i + struct.calcsize(fmt)])[0]
            i += width
        elif kind == _STRING:
            end = data.index(b"\0", i)
            value = data[i:end].decode("utf-8", "replace")
            i = (end + 1 + 3) // 4 * 4
        else:
            raise TfxError(f"unknown control type {kind!r} in {key!r}")
        controls.append(Control(kind, name, value))
    return controls


def normalized_float(value: float) -> float:
    """A float32 value widened to double, which is how Pro Tools stores the normalized value of
    a float parameter (JUCE's parameters are floats). Gives the same bytes as Pro Tools."""
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def juce_controls(parameters: Sequence[Sequence]) -> List[Control]:
    """Controls for a JUCE plug-in from [(parameter ID, normalized value), ...] in the order JUCE's
    AAX wrapper registers them (see juce/TfxPresetExport.h, which writes exactly this list)."""
    return [Control("d", str(pid), normalized_float(float(value))) for pid, value in parameters]


# ------------------------------------------------------------------------------------------------
# Whole files
# ------------------------------------------------------------------------------------------------

@dataclass
class TfxFile:
    chunks: List[Chunk]

    @classmethod
    def from_bytes(cls, data: bytes) -> "TfxFile":
        return cls(parse_chunks(data))

    @classmethod
    def read(cls, path: Union[str, Path]) -> "TfxFile":
        return cls.from_bytes(Path(path).read_bytes())

    def to_bytes(self) -> bytes:
        return b"".join(chunk.to_bytes() for chunk in self.chunks)

    def chunk(self, chunk_id: str) -> Optional[Chunk]:
        return next((c for c in self.chunks if c.chunk_id == chunk_id), None)

    @property
    def controls(self) -> List[Control]:
        chunk = self.chunk(CONTROLS_CHUNK_ID)
        return decode_controls(chunk.data) if chunk is not None else []

    @property
    def plugin_chunk(self) -> Optional[Chunk]:
        return next((c for c in self.chunks if c.chunk_id != CONTROLS_CHUNK_ID), None)


def build(manufacturer: Union[str, bytes, int], product: Union[str, bytes, int],
          plugin_type: Union[str, bytes, int], controls: Sequence[Control],
          plugin_chunk: bytes, plugin_chunk_id: str = JUCE_CHUNK_ID,
          plugin_chunk_version: int = 0, plugin_chunk_name: str = "") -> bytes:
    """A .tfx as Pro Tools writes it: the controls chunk, then the plug-in's own chunk.

    For a JUCE plug-in: plugin_chunk is getStateInformation(), controls is
    juce_controls(<the AAX parameter values>) and plugin_type is the AAX plug-in type ID of a
    main bus layout (e.g. 'jccc' for stereo in and out; any of the plug-in's own type IDs loads)."""
    ids = dict(manufacturer=fourcc_text(fourcc(manufacturer)), product=fourcc_text(fourcc(product)),
               plugin_type=fourcc_text(fourcc(plugin_type)))
    return TfxFile([
        Chunk(chunk_id=CONTROLS_CHUNK_ID, version=CONTROLS_CHUNK_VERSION, name=CONTROLS_CHUNK_NAME,
              data=encode_controls(controls), **ids),
        Chunk(chunk_id=plugin_chunk_id, version=plugin_chunk_version, name=plugin_chunk_name,
              data=bytes(plugin_chunk), **ids),
    ]).to_bytes()


def file_name(name: str) -> str:
    """A preset or folder name as a macOS file name ('/' and ':' replaced, no leading dot)."""
    cleaned = "".join("-" if ch in "/:" else ch for ch in name).strip().lstrip(".")
    if not cleaned:
        raise TfxError(f"name {name!r} leaves no file name")
    return cleaned


def write_juce_presets(export_dir: Union[str, Path], manufacturer: str, product: str,
                       plugin_name: str, out_dir: Union[str, Path]) -> List[Path]:
    """Writes <out_dir>/<plugin_name>/[<category>/]<preset>.tfx for every preset in an export
    made by juce/TfxPresetExport.h (manifest.json + one state file per preset)."""
    export_dir, out_dir = Path(export_dir), Path(out_dir)
    manifest = json.loads((export_dir / "manifest.json").read_text())
    root = out_dir / file_name(plugin_name)
    written, seen = [], set()
    for preset in manifest["presets"]:
        category = preset.get("category") or ""
        path = root / (file_name(category) if category else "") / f"{file_name(preset['name'])}.tfx"
        key = str(path).lower()   # APFS is case-insensitive by default
        if key in seen:
            raise TfxError(f"two presets would be written to {path}")
        seen.add(key)
        data = build(manufacturer, product, manifest["aaxPluginID"],
                     juce_controls(preset["aaxParameters"]),
                     (export_dir / preset["file"]).read_bytes())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        written.append(path)
    return written


# ------------------------------------------------------------------------------------------------
# Command line
# ------------------------------------------------------------------------------------------------

def _describe(path: Path) -> str:
    tfx = TfxFile.read(path)
    lines = [str(path)]
    for chunk in tfx.chunks:
        lines.append(f"  chunk '{chunk.chunk_id}' version {chunk.version}, {len(chunk.data)} bytes, "
                     f"manufacturer '{chunk.manufacturer}', product '{chunk.product}', "
                     f"type '{chunk.plugin_type}'" + (f", name {chunk.name!r}" if chunk.name else ""))
        if chunk.chunk_id == CONTROLS_CHUNK_ID:
            for control in decode_controls(chunk.data):
                lines.append(f"    {control.type}_{control.name} = {control.value!r}")
        elif chunk.data[:4] == b"VC2!":
            # JUCE's copyXmlToBinary(): 'VC2!', int32 little-endian length, XML.
            length = struct.unpack("<i", chunk.data[4:8])[0]
            lines.append("    " + chunk.data[8:8 + length].split(b"\0", 1)[0].decode("utf-8", "replace"))
    return "\n".join(lines)


def _controls_from_spec(items: list) -> List[Control]:
    controls = []
    for item in items:
        if isinstance(item, dict):
            controls.append(Control(item["type"], item["name"], item["value"]))
        else:   # [id, normalized value], JUCE-style
            controls.extend(juce_controls([item]))
    return controls


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="tfx.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("inspect", help="print what's in .tfx files")
    p.add_argument("files", nargs="+", type=Path)

    p = sub.add_parser("build", help="write a .tfx from a JSON description (see README)")
    p.add_argument("spec", type=Path)
    p.add_argument("out", type=Path)

    p = sub.add_parser("juce-presets", help="write .tfx files from a TfxPresetExport.h export")
    p.add_argument("export_dir", type=Path)
    p.add_argument("manufacturer", help="AAX manufacturer code (JUCE: PLUGIN_MANUFACTURER_CODE)")
    p.add_argument("product", help="AAX product code (JUCE: PLUGIN_CODE)")
    p.add_argument("plugin_name", help="the plug-in's name, which Pro Tools uses as the folder name")
    p.add_argument("out_dir", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            print("\n".join(_describe(path) for path in args.files))
        elif args.command == "build":
            spec = json.loads(args.spec.read_text())
            if "pluginChunkFile" in spec:
                chunk = (args.spec.parent / spec["pluginChunkFile"]).read_bytes()
            else:
                chunk = base64.b64decode(spec["pluginChunkBase64"])
            args.out.write_bytes(build(spec["manufacturer"], spec["product"], spec["pluginType"],
                                       _controls_from_spec(spec.get("controls", [])), chunk,
                                       spec.get("pluginChunkId", JUCE_CHUNK_ID),
                                       spec.get("pluginChunkVersion", 0)))
        else:
            written = write_juce_presets(args.export_dir, args.manufacturer, args.product,
                                         args.plugin_name, args.out_dir)
            print(f"wrote {len(written)} preset(s) to {args.out_dir / file_name(args.plugin_name)}")
    except (TfxError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
