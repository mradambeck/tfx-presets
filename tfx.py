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
    python3 tfx.py convert <preset or folder> ... -o <out-dir> [--plugin <plug-in.vst3>]

`convert` turns a JUCE plug-in's presets in any of .tfx, .aupreset and .vstpreset into all three.
See README.md for where Pro Tools looks for .tfx files.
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

__version__ = "0.2.0"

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


@dataclass
class ExportedPreset:
    """One preset of an export made by juce/TfxPresetExport.h."""
    name: str
    category: str
    relative: Path               # [<category>/]<name>, as file names, without a suffix
    state: bytes                 # getStateInformation()
    aax_parameters: list         # [[parameter ID, normalized value], ...]


@dataclass
class JuceExport:
    """An export made by juce/TfxPresetExport.h: manifest.json plus one state file per preset."""
    aax_plugin_id: Optional[str]
    bypass_parameter: Optional[bool]   # None in exports from before the manifest recorded it
    presets: List[ExportedPreset]


def read_juce_export(export_dir: Union[str, Path]) -> JuceExport:
    """Reads an export, refusing two presets that would land on the same file name (APFS, macOS's
    default file system, ignores case)."""
    export_dir = Path(export_dir)
    manifest = json.loads((export_dir / "manifest.json").read_text())
    presets, seen = [], set()
    for preset in manifest["presets"]:
        category = preset.get("category") or ""
        relative = (Path(file_name(category)) if category else Path()) / file_name(preset["name"])
        if str(relative).lower() in seen:
            raise TfxError(f"two presets would be written to {relative}")
        seen.add(str(relative).lower())
        presets.append(ExportedPreset(preset["name"], category, relative,
                                      (export_dir / preset["file"]).read_bytes(),
                                      preset.get("aaxParameters", [])))
    return JuceExport(manifest.get("aaxPluginID"), manifest.get("bypassParameter"), presets)


def write_juce_presets(export_dir: Union[str, Path], manufacturer: str, product: str,
                       plugin_name: str, out_dir: Union[str, Path]) -> List[Path]:
    """Writes <out_dir>/<plugin_name>/[<category>/]<preset>.tfx for every preset in an export
    made by juce/TfxPresetExport.h (manifest.json + one state file per preset)."""
    export = read_juce_export(export_dir)
    if export.presets and not export.aax_plugin_id:
        raise TfxError("the export has no AAX plug-in type ID (aaxPluginID)")
    root = Path(out_dir) / file_name(plugin_name)
    written = []
    for preset in export.presets:
        path = root / preset.relative.parent / f"{preset.relative.name}.tfx"
        data = build(manufacturer, product, export.aax_plugin_id,
                     juce_controls(preset.aax_parameters), preset.state)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        written.append(path)
    return written


# ------------------------------------------------------------------------------------------------
# VST3 presets (.vstpreset)
# ------------------------------------------------------------------------------------------------

VST3_PRESET_VERSION = 1
VST3_COMPONENT_STATE = "Comp"
VST3_CONTROLLER_STATE = "Cont"
VST3_META_INFO = "Info"
JUCE_PRIVATE_DATA = b"JUCEPrivateData"


def juce_vst3_class_id(manufacturer: Union[str, bytes, int], product: Union[str, bytes, int]) -> str:
    """The VST3 component class ID JUCE gives a plug-in (VST3Interface::jucePluginId), as the
    32 hex digits a .vstpreset stores. Not for plug-ins built with JUCE_VST3_CAN_REPLACE_VST2=1 or
    JUCE_VST3_COMPONENT_CLASS, which have a different ID."""
    return ("ABCDEF019182FAEB" + fourcc(manufacturer).hex() + fourcc(product).hex()).upper()


def juce_vst3_state(state: bytes, plugin_has_bypass_parameter: bool = False) -> bytes:
    """getStateInformation() as JUCE's VST3 wrapper saves it (getStateInformation() in
    juce_audio_plugin_client_VST3.cpp): the state, then JUCE's private data and its size between
    two little-endian int64s, then "JUCEPrivateData". The private data is a ValueTree holding the
    wrapper's own bypass, off, unless the plug-in has its own bypass parameter."""
    private = b""
    if not plugin_has_bypass_parameter:
        # ValueTree::writeToStream: type, 1 property ("Bypass" = var(false)), no children.
        private = JUCE_PRIVATE_DATA + b"\0" + b"\x01\x01" + b"Bypass\0" + b"\x01\x01\x03" + b"\x00"
    return bytes(state) + struct.pack("<q", 0) + private + struct.pack("<q", len(private)) + JUCE_PRIVATE_DATA


def juce_state_from_vst3_state(component_state: bytes) -> bytes:
    """getStateInformation() back out of what JUCE's VST3 wrapper saves; the reverse of
    juce_vst3_state. A state without the private data is returned as is, as JUCE reads it."""
    tail = len(JUCE_PRIVATE_DATA) + 8
    if len(component_state) < tail + 8 or not component_state.endswith(JUCE_PRIVATE_DATA):
        return component_state
    size = struct.unpack("<q", component_state[-tail:-len(JUCE_PRIVATE_DATA)])[0]
    end = len(component_state) - tail - size - 8
    if size < 0 or end < 0:
        raise TfxError("JUCE private data claims more bytes than the state has")
    return component_state[:end]


@dataclass
class VstPreset:
    """A VST3 preset file: a 48-byte header ('VST3', version, class ID, offset of the chunk list),
    the chunks' data, then the chunk list. Little-endian. Laid out as the VST3 SDK's PresetFile
    writes it (public.sdk/source/vst/vstpresetfile.cpp)."""
    class_id: str
    chunks: List[tuple]   # [(chunk ID, data), ...]: 'Comp' component state, 'Cont' controller state, 'Info' XML

    def chunk(self, chunk_id: str) -> Optional[bytes]:
        return next((data for cid, data in self.chunks if cid == chunk_id), None)

    def to_bytes(self) -> bytes:
        class_id = self.class_id.encode("ascii")
        if len(class_id) != 32:
            raise TfxError(f"class ID {self.class_id!r} isn't 32 hex digits")
        body, entries, offset = b"", b"", 48
        for chunk_id, data in self.chunks:
            entries += fourcc(chunk_id) + struct.pack("<qq", offset, len(data))
            body += data
            offset += len(data)
        chunk_list = b"List" + struct.pack("<i", len(self.chunks)) + entries
        return b"VST3" + struct.pack("<i", VST3_PRESET_VERSION) + class_id + struct.pack("<q", offset) + body + chunk_list

    @classmethod
    def from_bytes(cls, data: bytes) -> "VstPreset":
        if len(data) < 48 or data[:4] != b"VST3":
            raise TfxError("not a .vstpreset (no 'VST3' header)")
        list_offset = struct.unpack("<q", data[40:48])[0]
        if data[list_offset:list_offset + 4] != b"List":
            raise TfxError(f"no chunk list at offset {list_offset}")
        count = struct.unpack("<i", data[list_offset + 4:list_offset + 8])[0]
        chunks = []
        for i in range(count):
            entry = list_offset + 8 + 20 * i
            offset, size = struct.unpack("<qq", data[entry + 4:entry + 20])
            if offset + size > len(data):
                raise TfxError(f"chunk {i} runs past the end of the file")
            chunks.append((fourcc_text(data[entry:entry + 4]), data[offset:offset + size]))
        return cls(data[8:40].decode("ascii"), chunks)


def vst3_meta_info(plugin_name: str, plugin_category: str = "") -> bytes:
    """The 'Info' chunk hosts write into a .vstpreset (Steinberg's PresetFile::writeMetaInfo, with
    the attributes the SDK's PresetAttributes name), which their preset browsers show: the plug-in's
    name and its VST3 subcategories ("Fx|Reverb"), as its moduleinfo.json gives them."""
    def attr(key: str, value: str) -> str:
        escaped = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        .replace('"', "&quot;").replace("'", "&apos;"))
        return f'\t<Attr id="{key}" value="{escaped}" type="string" flags="writeProtected"/>\n'
    return ('<?xml version="1.0" encoding="utf-8"?>\n<MetaInfo>\n'
            + attr("MediaType", "VstPreset") + attr("PlugInName", plugin_name)
            + attr("PlugInCategory", plugin_category) + "</MetaInfo>\n").encode("utf-8")


def juce_vstpreset(state: bytes, manufacturer: Union[str, bytes, int], product: Union[str, bytes, int],
                   plugin_has_bypass_parameter: bool = False, class_id: Optional[str] = None,
                   meta_info: Optional[bytes] = None) -> bytes:
    """A .vstpreset for a JUCE plug-in from its getStateInformation(), as the VST3 SDK saves one
    from it: the component state, then an empty controller state (JUCE's edit controller saves
    nothing), then meta_info (see vst3_meta_info) if given. manufacturer and product are
    PLUGIN_MANUFACTURER_CODE and PLUGIN_CODE; class_id overrides the ID they give."""
    chunks = [(VST3_COMPONENT_STATE, juce_vst3_state(state, plugin_has_bypass_parameter)),
              (VST3_CONTROLLER_STATE, b"")]
    if meta_info is not None:
        chunks.append((VST3_META_INFO, meta_info))
    return VstPreset(class_id or juce_vst3_class_id(manufacturer, product), chunks).to_bytes()


# ------------------------------------------------------------------------------------------------
# Audio Unit presets (.aupreset)
# ------------------------------------------------------------------------------------------------

JUCE_AU_STATE_KEY = "jucePluginState"


def _sint32(code: Union[str, bytes, int]) -> int:
    return struct.unpack(">i", fourcc(code))[0]


def juce_aupreset(name: str, state: bytes, manufacturer: Union[str, bytes, int],
                  subtype: Union[str, bytes, int], au_type: Union[str, bytes, int] = "aufx") -> bytes:
    """An .aupreset for a JUCE plug-in: the dictionary AUBase::SaveState writes, with
    getStateInformation() under "jucePluginState" as JUCE's AU wrapper adds it. "data" (AUBase's
    parameter values) is left empty: JUCE's RestoreState removes it before reading, and sets
    everything from the state. subtype is PLUGIN_CODE; au_type is 'aufx' for an effect, 'aumu' for
    an instrument, 'aumf' for an effect that takes MIDI and 'aumi' for a MIDI processor."""
    import plistlib
    return plistlib.dumps({
        "data": b"",
        JUCE_AU_STATE_KEY: bytes(state),
        "manufacturer": _sint32(manufacturer),
        "name": name,
        "subtype": _sint32(subtype),
        "type": _sint32(au_type),
        "version": 0,
    }, fmt=plistlib.FMT_XML)


# ------------------------------------------------------------------------------------------------
# Converting a JUCE plug-in's presets between the three formats
# ------------------------------------------------------------------------------------------------

PRESET_SUFFIXES = (".tfx", ".aupreset", ".vstpreset")
FORMATS = {"aax": ("tfx", "AAX"), "au": ("aupreset", "AU"), "vst3": ("vstpreset", "VST3")}
JUCE_VST3_CLASS_PREFIX = "ABCDEF019182FAEB"
# Parameters JUCE's VST3 wrapper adds of its own: its bypass ('byps', when the plug-in has no bypass
# parameter) and its program parameter ('prst', when the plug-in has more than one program).
VST3_WRAPPER_PARAMETER_IDS = {0x62797073, 0x70727374}
VST3_HOST_ENV = "TFX_VST3_HOST"


@dataclass
class JucePreset:
    """A JUCE plug-in's preset read from a .tfx, .aupreset or .vstpreset: its state
    (getStateInformation()) and whatever the file says about the plug-in."""
    source: Path
    relative: Path                       # where it's written in each format's folder, no suffix
    state: bytes
    manufacturer: Optional[str] = None   # PLUGIN_MANUFACTURER_CODE, as far as the file tells
    product: Optional[str] = None        # PLUGIN_CODE
    au_type: Optional[str] = None
    class_id: Optional[str] = None
    bypass_parameter: Optional[bool] = None
    tfx: Optional[bytes] = None          # the file itself, if it's a .tfx


def juce_vst3_state_has_bypass_parameter(component_state: bytes) -> Optional[bool]:
    """Whether a state saved by JUCE's VST3 wrapper comes from a plug-in with its own bypass
    parameter (the wrapper then writes no private data); None if it has no private data section."""
    tail = len(JUCE_PRIVATE_DATA) + 8
    if len(component_state) < tail + 8 or not component_state.endswith(JUCE_PRIVATE_DATA):
        return None
    return struct.unpack("<q", component_state[-tail:-len(JUCE_PRIVATE_DATA)])[0] == 0


def read_juce_preset(path: Union[str, Path], relative: Optional[Path] = None) -> JucePreset:
    """Reads a JUCE plug-in's preset from a .tfx, .aupreset or .vstpreset."""
    path = Path(path)
    relative = relative if relative is not None else Path(path.stem)
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix == ".tfx":
        chunk = TfxFile.from_bytes(data).plugin_chunk
        if chunk is None or chunk.chunk_id != JUCE_CHUNK_ID:
            found = f"a '{chunk.chunk_id}' chunk" if chunk is not None else "no plug-in chunk"
            raise TfxError(f"{path} has {found}, not a JUCE plug-in's 'juce' chunk")
        return JucePreset(path, relative, chunk.data, chunk.manufacturer, chunk.product, tfx=data)
    if suffix == ".aupreset":
        import plistlib
        preset = plistlib.loads(data)
        if not isinstance(preset, dict) or not isinstance(preset.get(JUCE_AU_STATE_KEY), bytes):
            raise TfxError(f"{path} has no '{JUCE_AU_STATE_KEY}', so it isn't a JUCE plug-in's preset")
        code = lambda key: fourcc_text(struct.pack(">i", preset[key])) if isinstance(preset.get(key), int) else None
        return JucePreset(path, relative, preset[JUCE_AU_STATE_KEY], code("manufacturer"), code("subtype"),
                          au_type=code("type"))
    if suffix == ".vstpreset":
        preset = VstPreset.from_bytes(data)
        component = preset.chunk(VST3_COMPONENT_STATE)
        if component is None:
            raise TfxError(f"{path} has no component state")
        manufacturer = product = None
        if preset.class_id.upper().startswith(JUCE_VST3_CLASS_PREFIX):
            codes = bytes.fromhex(preset.class_id[16:])
            manufacturer, product = fourcc_text(codes[:4]), fourcc_text(codes[4:])
        return JucePreset(path, relative, juce_state_from_vst3_state(component), manufacturer, product,
                          class_id=preset.class_id,
                          bypass_parameter=juce_vst3_state_has_bypass_parameter(component))
    raise TfxError(f"{path} isn't a .tfx, .aupreset or .vstpreset")


def find_juce_presets(inputs: Sequence[Union[str, Path]]) -> List[JucePreset]:
    """Presets from files, or folders searched for them (their subfolders are kept)."""
    presets, seen = [], {}
    for item in map(Path, inputs):
        if item.is_dir():
            found = [(path, path.relative_to(item).with_suffix(""))
                     for path in sorted(item.rglob("*")) if path.suffix.lower() in PRESET_SUFFIXES]
        else:
            found = [(item, Path(item.stem))]
        for path, relative in found:
            key = str(relative).lower()   # APFS is case-insensitive by default
            if key in seen:
                raise TfxError(f"{seen[key]} and {path} would be written to the same file")
            seen[key] = path
            presets.append(read_juce_preset(path, relative))
    if not presets:
        raise TfxError("no .tfx, .aupreset or .vstpreset files found")
    return presets


def juce_parameter_vst3_id(parameter_id: str) -> int:
    """The VST3 parameter ID JUCE's VST3 wrapper gives a parameter ID: String::hashCode() with the
    top bit cleared (VST3ClientExtensions::convertJuceParameterId, Studio One compatible)."""
    result = 0
    for ch in parameter_id:
        result = (31 * result + ord(ch)) & 0xFFFFFFFF
    return result & 0x7FFFFFFF


def _strings_in_state(state: bytes) -> set:
    """Every element name and attribute value in a JUCE state's XML: the plug-in's parameter IDs
    are among them (an AudioProcessorValueTreeState saves <PARAM id="..."/>)."""
    import xml.etree.ElementTree as ElementTree
    xml = _juce_xml(state)
    if xml is None:
        return set()
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return set()
    return {text for element in root.iter() for text in (element.tag, *element.attrib.values())}


def aax_controls_from_vst3(parameters: Sequence[dict], state: bytes, source: object = "preset") -> List[Control]:
    """The .tfx controls for a JUCE plug-in from its VST3 build's parameters, as TfxVst3Host
    reports them (in order, with normalized values). Each VST3 parameter ID is matched to the JUCE
    parameter ID it was hashed from, which has to appear in the state. Left out as the AAX wrapper
    leaves them out: the bypass parameter, the VST3 wrapper's own parameters and meters."""
    ids = {juce_parameter_vst3_id(text): text for text in _strings_in_state(state)}
    controls = []
    for parameter in parameters:
        vst3_id = parameter["vst3ID"]
        if parameter.get("bypass"):
            continue
        if vst3_id in ids:
            controls.append(Control("d", ids[vst3_id], normalized_float(float(parameter["value"]))))
        elif vst3_id not in VST3_WRAPPER_PARAMETER_IDS and parameter.get("automatable", True):
            raise TfxError(f"{source}: the parameter '{parameter.get('name')}' (VST3 ID {vst3_id}) has no "
                           f"ID in the plug-in's state, so its AAX ID is unknown")
    return controls


def find_vst3_host(host: Optional[Union[str, Path]] = None) -> Path:
    """TfxVst3Host: the given path, $TFX_VST3_HOST, or the build in tools/vst3-host/build."""
    import os
    if host or os.environ.get(VST3_HOST_ENV):
        return Path(host or os.environ[VST3_HOST_ENV])
    build = Path(__file__).resolve().parent / "tools" / "vst3-host" / "build"
    for candidate in sorted(build.glob("TfxVst3Host_artefacts/**/TfxVst3Host")):
        if candidate.is_file():
            return candidate
    raise TfxError("writing a .tfx from another format needs tools/vst3-host built (see README), "
                   f"or its path in --host or ${VST3_HOST_ENV}")


def run_vst3_host(host: Union[str, Path], plugin: Union[str, Path], presets: Sequence[Path]) -> dict:
    import subprocess
    result = subprocess.run([str(host), str(plugin), *map(str, presets)], capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise TfxError(f"{Path(host).name} failed: {result.stderr.strip() or result.stdout.strip()}")


def convert_juce_presets(inputs: Sequence[Union[str, Path]], out_dir: Union[str, Path],
                         formats: Sequence[str] = ("aax", "au", "vst3"),
                         plugin: Optional[Union[str, Path]] = None, host: Optional[Union[str, Path]] = None,
                         manufacturer: Optional[str] = None, product: Optional[str] = None,
                         au_type: Optional[str] = None, bypass_parameter: Optional[bool] = None,
                         class_id: Optional[str] = None) -> tuple:
    """Writes each preset (files, or folders searched for them) in every format asked for:
    <out_dir>/AAX/<name>.tfx, <out_dir>/AU/<name>.aupreset and <out_dir>/VST3/<name>.vstpreset,
    keeping subfolders. Returns (paths written, warnings).

    A .tfx is copied as is. Writing one from another format needs the AAX parameter values, which
    only the plug-in knows: plugin is its .vst3, which TfxVst3Host (host) loads each preset into.
    Given a plugin, every preset is also checked by loading it, and whether the plug-in has its
    own bypass parameter is read from it. The codes, AU type, class ID and bypass parameter
    default to what each file says; the arguments override them."""
    unknown = [f for f in formats if f not in FORMATS]
    if unknown or not formats:
        raise TfxError(f"formats are {', '.join(FORMATS)}; got {', '.join(unknown) or 'none'}")
    presets = find_juce_presets(inputs)
    for preset in presets:
        preset.manufacturer = manufacturer or preset.manufacturer
        preset.product = product or preset.product
        if not (preset.manufacturer and preset.product):
            raise TfxError(f"{preset.source} doesn't say which plug-in it's for: pass --manufacturer "
                           f"and --product (PLUGIN_MANUFACTURER_CODE and PLUGIN_CODE)")
        preset.class_id = class_id or preset.class_id or juce_vst3_class_id(preset.manufacturer, preset.product)

    warnings, loaded = [], {}
    if "aax" in formats and plugin is None and any(p.tfx is None for p in presets):
        raise TfxError("writing a .tfx from an .aupreset or .vstpreset needs --plugin, the plug-in's .vst3, "
                       "for its AAX parameter values")
    if plugin is not None:
        loaded = _load_into_vst3(presets, plugin, find_vst3_host(host), warnings)

    written = []
    for preset in presets:
        bypass = next(b for b in (bypass_parameter, preset.bypass_parameter,
                                  loaded.get(id(preset), {}).get("bypass"), False) if b is not None)
        for fmt in formats:
            suffix, folder = FORMATS[fmt]
            if fmt == "aax":
                if preset.tfx is not None:
                    data = preset.tfx
                else:
                    result = loaded[id(preset)]
                    data = build(preset.manufacturer, preset.product, result["aaxPluginID"],
                                 result["controls"], preset.state)
            elif fmt == "au":
                data = juce_aupreset(preset.relative.name, preset.state, preset.manufacturer, preset.product,
                                     au_type or preset.au_type or "aufx")
            else:
                data = VstPreset(preset.class_id, [
                    (VST3_COMPONENT_STATE, juce_vst3_state(preset.state, bypass)),
                    (VST3_CONTROLLER_STATE, b""),
                ]).to_bytes()
            path = Path(out_dir) / folder / preset.relative.parent / f"{preset.relative.name}.{suffix}"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            written.append(path)
    return written, warnings


def _load_into_vst3(presets: Sequence[JucePreset], plugin: Union[str, Path], host: Path,
                    warnings: list) -> dict:
    """Loads every preset into the plug-in's VST3 build: {id(preset): {"aaxPluginID", "controls",
    "bypass"}}. A preset the plug-in doesn't load, or a plug-in that isn't the presets', is an error."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for i, preset in enumerate(presets):
            files.append(Path(tmp) / f"{i}.vstpreset")
            files[-1].write_bytes(VstPreset(preset.class_id, [
                (VST3_COMPONENT_STATE, juce_vst3_state(preset.state, bool(preset.bypass_parameter))),
                (VST3_CONTROLLER_STATE, b""),
            ]).to_bytes())
        report = run_vst3_host(host, plugin, files)

    results = {}
    for preset, entry in zip(presets, report.get("presets", [])):
        if not entry.get("loaded"):
            raise TfxError(f"{Path(plugin).name} didn't load {preset.source} (is it the right plug-in?)")
        saved = VstPreset.from_bytes(base64.b64decode(entry["savedPreset"]))
        if saved.class_id.upper() != preset.class_id.upper():
            raise TfxError(f"{Path(plugin).name} is VST3 class {saved.class_id}, but {preset.source} is "
                           f"for {preset.class_id}")
        component = saved.chunk(VST3_COMPONENT_STATE) or b""
        if juce_state_from_vst3_state(component) != preset.state:
            warnings.append(f"{preset.source}: the plug-in's state after loading it differs from the "
                            f"preset's (the preset is written as given)")
        results[id(preset)] = {
            "aaxPluginID": report["aaxPluginID"],
            "controls": aax_controls_from_vst3(entry["parameters"], preset.state, preset.source),
            "bypass": juce_vst3_state_has_bypass_parameter(component),
        }
    if len(results) != len(presets):
        raise TfxError(f"{host.name} reported {len(results)} of {len(presets)} presets")
    return results


# ------------------------------------------------------------------------------------------------
# Command line
# ------------------------------------------------------------------------------------------------

def _juce_xml(state: bytes) -> Optional[str]:
    """The XML in a JUCE state written by copyXmlToBinary(): 'VC2!', int32 little-endian length, XML."""
    if state[:4] != b"VC2!":
        return None
    length = struct.unpack("<i", state[4:8])[0]
    return state[8:8 + length].split(b"\0", 1)[0].decode("utf-8", "replace")


def _describe(path: Path) -> str:
    if path.suffix.lower() == ".vstpreset":
        preset = VstPreset.from_bytes(path.read_bytes())
        lines = [str(path), f"  class ID {preset.class_id}"]
        for chunk_id, data in preset.chunks:
            lines.append(f"  chunk '{chunk_id}', {len(data)} bytes")
            xml = _juce_xml(juce_state_from_vst3_state(data)) if chunk_id == VST3_COMPONENT_STATE else None
            if xml:
                lines.append("    " + xml)
        return "\n".join(lines)
    if path.suffix.lower() == ".aupreset":
        import plistlib
        with path.open("rb") as f:
            preset = plistlib.load(f)
        lines = [str(path)]
        for key, value in sorted(preset.items()):
            if isinstance(value, int) and key in ("type", "subtype", "manufacturer"):
                value = fourcc_text(struct.pack(">i", value))
            if isinstance(value, bytes):
                lines.append(f"  {key}: {len(value)} bytes")
                xml = _juce_xml(value) if key == JUCE_AU_STATE_KEY else None
                if xml:
                    lines.append("    " + xml)
            else:
                lines.append(f"  {key}: {value!r}")
        return "\n".join(lines)

    tfx = TfxFile.read(path)
    lines = [str(path)]
    for chunk in tfx.chunks:
        lines.append(f"  chunk '{chunk.chunk_id}' version {chunk.version}, {len(chunk.data)} bytes, "
                     f"manufacturer '{chunk.manufacturer}', product '{chunk.product}', "
                     f"type '{chunk.plugin_type}'" + (f", name {chunk.name!r}" if chunk.name else ""))
        if chunk.chunk_id == CONTROLS_CHUNK_ID:
            for control in decode_controls(chunk.data):
                lines.append(f"    {control.type}_{control.name} = {control.value!r}")
        elif _juce_xml(chunk.data):
            lines.append("    " + _juce_xml(chunk.data))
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

    p = sub.add_parser("inspect", help="print what's in .tfx, .vstpreset and .aupreset files")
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

    p = sub.add_parser("convert", help="convert a JUCE plug-in's presets to .tfx, .aupreset and .vstpreset")
    p.add_argument("inputs", nargs="+", type=Path, help=".tfx, .aupreset or .vstpreset files, or folders of them")
    p.add_argument("-o", "--out-dir", type=Path, required=True)
    p.add_argument("--formats", default="aax,au,vst3", help="which to write (default: aax,au,vst3)")
    p.add_argument("--plugin", type=Path, help="the plug-in's .vst3: needed for a .tfx from another "
                                               "format, and checks every preset by loading it")
    p.add_argument("--host", type=Path, help=f"TfxVst3Host (default: ${VST3_HOST_ENV} or the build in tools/vst3-host)")
    p.add_argument("--manufacturer", help="PLUGIN_MANUFACTURER_CODE (default: from each file)")
    p.add_argument("--product", help="PLUGIN_CODE (default: from each file)")
    p.add_argument("--au-type", help="aufx effect, aumu instrument, aumf effect with MIDI input, aumi "
                                     "MIDI processor (default: from an .aupreset, else aufx)")
    p.add_argument("--bypass-parameter", action="store_const", const=True,
                   help="the plug-in has its own bypass parameter (default: from a .vstpreset or --plugin)")
    p.add_argument("--class-id", help="the VST3 class ID, 32 hex digits, if not JUCE's default")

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
        elif args.command == "convert":
            written, warnings = convert_juce_presets(
                args.inputs, args.out_dir, [f.strip().lower() for f in args.formats.split(",") if f.strip()],
                plugin=args.plugin, host=args.host, manufacturer=args.manufacturer, product=args.product,
                au_type=args.au_type, bypass_parameter=args.bypass_parameter, class_id=args.class_id)
            for warning in warnings:
                print(f"warning: {warning}", file=sys.stderr)
            print(f"wrote {len(written)} file(s) to {args.out_dir}")
        else:
            written = write_juce_presets(args.export_dir, args.manufacturer, args.product,
                                         args.plugin_name, args.out_dir)
            print(f"wrote {len(written)} preset(s) to {args.out_dir / file_name(args.plugin_name)}")
    except (ValueError, OSError, KeyError) as error:   # TfxError, bad JSON or plist
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
