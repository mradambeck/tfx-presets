import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tfx  # noqa: E402


def header(size, version, chunk_id, name=b""):
    return (struct.pack(">iI", size, version & 0xFFFFFFFF) + b"Exmp" + b"Tfxe" + b"jccc"
            + chunk_id + name.ljust(32, b"\0"))


class ControlsTests(unittest.TestCase):
    def test_every_type_encodes_with_its_padding(self):
        data = tfx.encode_controls([
            tfx.Control("d", "gain", 0.5),
            tfx.Control("l", "mode", -2),
            tfx.Control("f", "mix", 0.25),
            tfx.Control("s", "steps", 7),
            tfx.Control("r", "label", "Hi"),
        ])
        expected = (b"\x01\x01\x01\x01"
                    + b"d_gain\0\0" + struct.pack(">d", 0.5)       # 7 bytes -> 8
                    + b"l_mode\0\0" + struct.pack(">i", -2)
                    + b"f_mix\0\0\0" + struct.pack(">f", 0.25)      # 6 bytes -> 8
                    + b"s_steps\0" + struct.pack(">h", 7) + b"\0\0"  # int16 + 2 bytes padding
                    + b"r_label\0" + b"Hi\0\0")                     # string padded to 4
        self.assertEqual(data, expected)
        self.assertEqual(tfx.decode_controls(data), [
            tfx.Control("d", "gain", 0.5), tfx.Control("l", "mode", -2), tfx.Control("f", "mix", 0.25),
            tfx.Control("s", "steps", 7), tfx.Control("r", "label", "Hi")])

    def test_a_name_that_fills_a_word_gets_a_whole_word_of_padding(self):
        data = tfx.encode_controls([tfx.Control("d", "bypass", 0.0)])   # "d_bypass" + NUL = 9 -> 12
        self.assertEqual(data[4:16], b"d_bypass\0\0\0\0")

    def test_juce_values_are_floats_widened_to_double(self):
        (control,) = tfx.juce_controls([["drive", "0.577777803"]])
        self.assertEqual(control.type, "d")
        bits = struct.unpack(">Q", struct.pack(">d", control.value))[0]
        self.assertEqual(bits & ((1 << 29) - 1), 0)   # a float's 23-bit mantissa in a double's 52
        self.assertEqual(control.value, struct.unpack(">f", struct.pack(">f", control.value))[0])
        self.assertAlmostEqual(control.value, 0.5777778, places=6)

    def test_rejects_a_chunk_without_the_format_version(self):
        with self.assertRaises(tfx.TfxError):
            tfx.decode_controls(b"\0\0\0\0d_x\0" + bytes(8))


class FileTests(unittest.TestCase):
    STATE = b"VC2!" + struct.pack("<i", 9) + b"<STATE/>\0"

    def test_build_writes_the_controls_chunk_then_the_plugin_chunk(self):
        data = tfx.build("Exmp", "Tfxe", "jccc", [tfx.Control("d", "gain", 0.5)], self.STATE)
        controls = b"\x01\x01\x01\x01d_gain\0\0" + struct.pack(">d", 0.5)
        expected = (header(56 + len(controls), -1, b"elck", b"Complete Controls State") + controls
                    + header(56 + len(self.STATE), 0, b"juce") + self.STATE)
        self.assertEqual(data, expected)

    def test_parse_and_serialise_round_trip(self):
        data = tfx.build("Exmp", "Tfxe", "jccc", tfx.juce_controls([["gain", 0.75], ["mode", 0.5]]),
                         self.STATE)
        parsed = tfx.TfxFile.from_bytes(data)
        self.assertEqual([c.chunk_id for c in parsed.chunks], ["elck", "juce"])
        self.assertEqual(parsed.chunks[0].version, -1)
        self.assertEqual(parsed.chunks[0].name, "Complete Controls State")
        self.assertEqual(parsed.plugin_chunk.data, self.STATE)
        self.assertEqual([(c.name, c.value) for c in parsed.controls], [("gain", 0.75), ("mode", 0.5)])
        self.assertEqual(parsed.to_bytes(), data)

    def test_keeps_junk_after_a_chunk_name_so_a_file_round_trips(self):
        chunk = header(56 + 4, -1, b"elck", b"x\0" + b"\x7f" * 30) + b"\x01\x01\x01\x01"
        self.assertEqual(tfx.TfxFile.from_bytes(chunk).to_bytes(), chunk)

    def test_rejects_truncated_files(self):
        data = tfx.build("Exmp", "Tfxe", "jccc", [], self.STATE)
        for cut in (10, len(data) - 1):
            with self.assertRaises(tfx.TfxError):
                tfx.TfxFile.from_bytes(data[:cut])

    def test_codes_can_be_text_bytes_or_integers(self):
        self.assertEqual(tfx.build(0x45786D70, b"Tfxe", "jccc", [], b""),
                         tfx.build("Exmp", "Tfxe", "jccc", [], b""))


class JucePresetsTests(unittest.TestCase):
    def export(self, folder, presets):
        for i, _ in enumerate(presets):
            (folder / f"{i}.state").write_bytes(FileTests.STATE)
        (folder / "manifest.json").write_text(json.dumps({"aaxPluginID": "jccc", "presets": [
            {"name": name, "category": category, "file": f"{i}.state", "aaxParameters": [["gain", "0.5"]]}
            for i, (name, category) in enumerate(presets)]}))

    def test_categories_become_folders_and_names_become_file_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.export(tmp, [("Unity", ""), ("A/B: Lift", "Guitar")])
            written = tfx.write_juce_presets(tmp, "Exmp", "Tfxe", "TFX Example", tmp / "out")
            self.assertEqual(sorted(str(p.relative_to(tmp / "out")) for p in written),
                             ["TFX Example/Guitar/A-B- Lift.tfx", "TFX Example/Unity.tfx"])
            parsed = tfx.TfxFile.read(written[0])
            self.assertEqual((parsed.chunks[0].manufacturer, parsed.chunks[0].product), ("Exmp", "Tfxe"))

    def test_two_presets_on_one_file_name_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.export(tmp, [("Lift", "Guitar"), ("lift", "Guitar")])
            with self.assertRaises(tfx.TfxError):
                tfx.write_juce_presets(tmp, "Exmp", "Tfxe", "TFX Example", tmp / "out")


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tfx.py"), *map(str, args)],
                              capture_output=True, text=True)

    def test_build_and_inspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "state.bin").write_bytes(FileTests.STATE)
            (tmp / "spec.json").write_text(json.dumps({
                "manufacturer": "Exmp", "product": "Tfxe", "pluginType": "jccc",
                "controls": [["gain", 0.5], {"type": "l", "name": "mode", "value": 2}],
                "pluginChunkFile": "state.bin"}))
            result = self.run_cli("build", tmp / "spec.json", tmp / "out.tfx")
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_cli("inspect", tmp / "out.tfx")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("d_gain = 0.5", result.stdout)
            self.assertIn("l_mode = 2", result.stdout)
            self.assertIn("<STATE/>", result.stdout)

    def test_errors_are_reported_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.tfx"
            bad.write_bytes(b"not a tfx")
            result = self.run_cli("inspect", bad)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr.startswith("error:"))


if __name__ == "__main__":
    unittest.main()
