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
    def export(self, folder, presets, **manifest):
        for i, _ in enumerate(presets):
            (folder / f"{i}.state").write_bytes(FileTests.STATE)
        (folder / "manifest.json").write_text(json.dumps({"aaxPluginID": "jccc", **manifest, "presets": [
            {"name": name, "category": category, "file": f"{i}.state", "aaxParameters": [["gain", "0.5"]]}
            for i, (name, category) in enumerate(presets)]}))

    def test_reads_an_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.export(tmp, [("Unity", ""), ("Lift", "Guitar")], bypassParameter=True)
            export = tfx.read_juce_export(tmp)
            self.assertEqual((export.aax_plugin_id, export.bypass_parameter), ("jccc", True))
            self.assertEqual([(p.name, p.category, str(p.relative)) for p in export.presets],
                             [("Unity", "", "Unity"), ("Lift", "Guitar", "Guitar/Lift")])
            self.assertEqual(export.presets[1].state, FileTests.STATE)
            self.assertEqual(export.presets[1].aax_parameters, [["gain", "0.5"]])

    def test_an_export_from_before_the_bypass_parameter_was_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.export(tmp, [("Unity", "")])
            self.assertIsNone(tfx.read_juce_export(tmp).bypass_parameter)

    def test_tfx_files_need_the_aax_plugin_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.export(tmp, [("Unity", "")], aaxPluginID=None)
            with self.assertRaises(tfx.TfxError):
                tfx.write_juce_presets(tmp, "Exmp", "Tfxe", "TFX Example", tmp / "out")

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


class Vst3Tests(unittest.TestCase):
    STATE = FileTests.STATE
    # What JUCE's VST3 wrapper appends to getStateInformation(): int64 0, its private data (a
    # ValueTree "JUCEPrivateData" with Bypass = false, unless the plug-in has its own bypass
    # parameter), the private data's size as int64, then "JUCEPrivateData".
    PRIVATE = b"JUCEPrivateData\0\x01\x01Bypass\0\x01\x01\x03\x00"

    def test_class_id_is_juces_from_the_manufacturer_and_plugin_codes(self):
        # Checked against a .vstpreset the VST3 SDK saved from a JUCE 9 plug-in with these codes.
        self.assertEqual(tfx.juce_vst3_class_id("WJag", "DuDl"), "ABCDEF019182FAEB574A61674475446C")

    def test_state_gets_juces_private_data(self):
        self.assertEqual(tfx.juce_vst3_state(self.STATE),
                         self.STATE + bytes(8) + self.PRIVATE + struct.pack("<q", 29) + b"JUCEPrivateData")
        self.assertEqual(tfx.juce_vst3_state(self.STATE, plugin_has_bypass_parameter=True),
                         self.STATE + bytes(16) + b"JUCEPrivateData")

    def test_state_comes_back_out(self):
        for bypass in (False, True):
            wrapped = tfx.juce_vst3_state(self.STATE, bypass)
            self.assertEqual(tfx.juce_state_from_vst3_state(wrapped), self.STATE)
        self.assertEqual(tfx.juce_state_from_vst3_state(self.STATE), self.STATE)

    def test_preset_file_layout(self):
        data = tfx.juce_vstpreset(self.STATE, "Exmp", "Tfxe")
        comp = tfx.juce_vst3_state(self.STATE)
        class_id = tfx.juce_vst3_class_id("Exmp", "Tfxe").encode()
        list_offset = 48 + len(comp)
        self.assertEqual(data, b"VST3" + struct.pack("<i", 1) + class_id + struct.pack("<q", list_offset)
                         + comp
                         + b"List" + struct.pack("<i", 2)
                         + b"Comp" + struct.pack("<qq", 48, len(comp))
                         + b"Cont" + struct.pack("<qq", list_offset, 0))
        parsed = tfx.VstPreset.from_bytes(data)
        self.assertEqual(parsed.class_id, class_id.decode())
        self.assertEqual(parsed.chunk("Comp"), comp)
        self.assertEqual(parsed.to_bytes(), data)

    def test_meta_info_comes_last_and_names_the_plugin(self):
        info = tfx.vst3_meta_info('Caverns "Delay" & Co', "Fx|Delay")
        self.assertEqual(info.decode(), '<?xml version="1.0" encoding="utf-8"?>\n<MetaInfo>\n'
                         '\t<Attr id="MediaType" value="VstPreset" type="string" flags="writeProtected"/>\n'
                         '\t<Attr id="PlugInName" value="Caverns &quot;Delay&quot; &amp; Co" type="string" flags="writeProtected"/>\n'
                         '\t<Attr id="PlugInCategory" value="Fx|Delay" type="string" flags="writeProtected"/>\n'
                         '</MetaInfo>\n')
        parsed = tfx.VstPreset.from_bytes(tfx.juce_vstpreset(self.STATE, "Exmp", "Tfxe", meta_info=info))
        self.assertEqual([cid for cid, _ in parsed.chunks], ["Comp", "Cont", "Info"])
        self.assertEqual(parsed.chunk("Info"), info)

    def test_rejects_other_files(self):
        with self.assertRaises(tfx.TfxError):
            tfx.VstPreset.from_bytes(b"not a preset" * 8)


class AuTests(unittest.TestCase):
    def test_preset_holds_the_state_where_juce_reads_it(self):
        import plistlib
        preset = plistlib.loads(tfx.juce_aupreset("Lift", FileTests.STATE, "Exmp", "Tfxe"))
        self.assertEqual(preset, {
            "data": b"", "jucePluginState": FileTests.STATE, "name": "Lift", "version": 0,
            "manufacturer": 0x45786D70, "subtype": 0x54667865, "type": 0x61756678})

    def test_codes_with_the_high_bit_set_are_negative_like_an_sint32(self):
        import plistlib
        preset = plistlib.loads(tfx.juce_aupreset("x", b"", b"\xa9Exm", "Tfxe", "aumu"))
        self.assertEqual(preset["manufacturer"], struct.unpack(">i", b"\xa9Exm")[0])
        self.assertEqual(preset["type"], 0x61756D75)


APVTS_STATE = (lambda xml: b"VC2!" + struct.pack("<i", len(xml) + 1) + xml + b"\0")(
    b'<?xml version="1.0" encoding="UTF-8"?> <PARAMETERS><PARAM id="gain" value="3.0"/>'
    b'<PARAM id="mode" value="1.0"/><PARAM id="bypass" value="0.0"/></PARAMETERS>')

# Stands in for TfxVst3Host: reports each preset as loaded, with the plug-in's parameters (as a JUCE
# VST3 build lists them: its own, then the wrapper's bypass and program parameters) and the preset
# itself, under the plug-in's class ID, as what the plug-in saves.
FAKE_HOST = """#!/usr/bin/env python3
import base64, json, sys
params, class_id = json.loads(%r), %r
def saved(f):
    data = open(f, "rb").read()
    return base64.b64encode(data[:8] + (class_id or data[8:40]) + data[40:]).decode()
print(json.dumps({"aaxPluginID": "jcbc", "presets": [
    {"file": f, "loaded": True, "savedPreset": saved(f), "parameters": params} for f in sys.argv[2:]]}))
"""


class ConvertTests(unittest.TestCase):
    PARAMETERS = [
        {"vst3ID": tfx.juce_parameter_vst3_id("gain"), "name": "Gain", "value": "0.25", "bypass": False, "automatable": True},
        {"vst3ID": tfx.juce_parameter_vst3_id("mode"), "name": "Mode", "value": "0.5", "bypass": False, "automatable": True},
        {"vst3ID": tfx.juce_parameter_vst3_id("bypass"), "name": "Bypass", "value": "0", "bypass": False, "automatable": True},
        {"vst3ID": 0x62797073, "name": "Bypass", "value": "0", "bypass": True, "automatable": True},
        {"vst3ID": 0x70727374, "name": "Program", "value": "0", "bypass": False, "automatable": True},
    ]

    def fake_host(self, folder, parameters=None, class_id=b""):
        host = folder / "host.py"
        host.write_text(FAKE_HOST % (json.dumps(parameters or self.PARAMETERS), class_id))
        host.chmod(0o755)
        return host

    def test_parameter_ids_hash_as_juce_does(self):
        # Checked against a JUCE 9 VST3 build: "dry" and "wet" are 99755 and 117606.
        self.assertEqual(tfx.juce_parameter_vst3_id("dry"), 99755)
        self.assertEqual(tfx.juce_parameter_vst3_id("wet"), 117606)
        self.assertLessEqual(tfx.juce_parameter_vst3_id("a much longer parameter ID"), 0x7FFFFFFF)

    def test_reads_the_state_and_codes_from_each_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "a.tfx").write_bytes(tfx.build("Exmp", "Tfxe", "jccc", [], APVTS_STATE))
            (tmp / "a.aupreset").write_bytes(tfx.juce_aupreset("a", APVTS_STATE, "Exmp", "Tfxe", "aumu"))
            (tmp / "a.vstpreset").write_bytes(tfx.juce_vstpreset(APVTS_STATE, "Exmp", "Tfxe", True))
            for suffix in (".tfx", ".aupreset", ".vstpreset"):
                preset = tfx.read_juce_preset(tmp / f"a{suffix}")
                self.assertEqual((preset.state, preset.manufacturer, preset.product),
                                 (APVTS_STATE, "Exmp", "Tfxe"), suffix)
            self.assertEqual(tfx.read_juce_preset(tmp / "a.aupreset").au_type, "aumu")
            self.assertTrue(tfx.read_juce_preset(tmp / "a.vstpreset").bypass_parameter)

    def test_from_a_tfx_writes_all_three_and_keeps_subfolders(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "in" / "Guitar").mkdir(parents=True)
            setting = tfx.build("Exmp", "Tfxe", "jccc", [], APVTS_STATE)
            (tmp / "in" / "Guitar" / "Lift.tfx").write_bytes(setting)
            written, warnings = tfx.convert_juce_presets([tmp / "in"], tmp / "out")
            self.assertEqual(sorted(str(p.relative_to(tmp / "out")) for p in written),
                             ["AAX/Guitar/Lift.tfx", "AU/Guitar/Lift.aupreset", "VST3/Guitar/Lift.vstpreset"])
            self.assertEqual(warnings, [])
            self.assertEqual((tmp / "out" / "AAX" / "Guitar" / "Lift.tfx").read_bytes(), setting)
            self.assertEqual((tmp / "out" / "VST3" / "Guitar" / "Lift.vstpreset").read_bytes(),
                             tfx.juce_vstpreset(APVTS_STATE, "Exmp", "Tfxe"))

    def test_a_tfx_from_another_format_needs_the_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.aupreset").write_bytes(tfx.juce_aupreset("Lift", APVTS_STATE, "Exmp", "Tfxe"))
            with self.assertRaisesRegex(tfx.TfxError, "--plugin"):
                tfx.convert_juce_presets([tmp / "Lift.aupreset"], tmp / "out")
            written, _ = tfx.convert_juce_presets([tmp / "Lift.aupreset"], tmp / "out", formats=["vst3"])
            self.assertEqual(len(written), 1)

    def test_a_tfx_from_another_format_gets_the_plugins_parameter_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.aupreset").write_bytes(tfx.juce_aupreset("Lift", APVTS_STATE, "Exmp", "Tfxe"))
            written, warnings = tfx.convert_juce_presets(
                [tmp / "Lift.aupreset"], tmp / "out", formats=["aax"], plugin=tmp / "Example.vst3",
                host=self.fake_host(tmp))
            self.assertEqual(warnings, [])
            # The controls in the plug-in's order, without the wrapper's bypass and program parameters.
            self.assertEqual(written[0].read_bytes(), tfx.build(
                "Exmp", "Tfxe", "jcbc", tfx.juce_controls([("gain", 0.25), ("mode", 0.5), ("bypass", 0)]),
                APVTS_STATE))

    def test_a_parameter_whose_id_isnt_in_the_state_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.aupreset").write_bytes(tfx.juce_aupreset("Lift", APVTS_STATE, "Exmp", "Tfxe"))
            host = self.fake_host(tmp, self.PARAMETERS + [
                {"vst3ID": 7, "name": "Mystery", "value": "0", "bypass": False, "automatable": True}])
            with self.assertRaisesRegex(tfx.TfxError, "Mystery"):
                tfx.convert_juce_presets([tmp / "Lift.aupreset"], tmp / "out", plugin=tmp / "x.vst3", host=host)

    def test_a_plugin_that_isnt_the_presets_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.tfx").write_bytes(tfx.build("Exmp", "Tfxe", "jccc", [], APVTS_STATE))
            with self.assertRaisesRegex(tfx.TfxError, "class"):
                tfx.convert_juce_presets([tmp / "Lift.tfx"], tmp / "out", plugin=tmp / "x.vst3",
                                         host=self.fake_host(tmp, class_id=b"0" * 32))

    def test_two_inputs_on_one_name_are_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.tfx").write_bytes(tfx.build("Exmp", "Tfxe", "jccc", [], APVTS_STATE))
            (tmp / "lift.aupreset").write_bytes(tfx.juce_aupreset("lift", APVTS_STATE, "Exmp", "Tfxe"))
            with self.assertRaisesRegex(tfx.TfxError, "same file"):
                tfx.convert_juce_presets([tmp], tmp / "out")

    def test_a_setting_without_a_juce_chunk_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Other.tfx"
            path.write_bytes(tfx.build("Exmp", "Tfxe", "jccc", [], b"opaque", plugin_chunk_id="Othr"))
            with self.assertRaisesRegex(tfx.TfxError, "'Othr'"):
                tfx.convert_juce_presets([path], Path(tmp) / "out")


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

    def test_convert_and_inspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "Lift.tfx").write_bytes(tfx.build("Exmp", "Tfxe", "jccc", [], FileTests.STATE))
            result = self.run_cli("convert", tmp / "Lift.tfx", "-o", tmp / "out")
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in ("AAX/Lift.tfx", "AU/Lift.aupreset", "VST3/Lift.vstpreset"):
                result = self.run_cli("inspect", tmp / "out" / name)
                self.assertEqual(result.returncode, 0, result.stderr)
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
