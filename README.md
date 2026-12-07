# tfx-presets

Read and write Pro Tools plug-in settings files (`.tfx`), and ship factory presets that show up in
Pro Tools' own preset menu (the Librarian menu in the plug-in window's header).

AU and VST3 have documented preset file formats (`.aupreset`, `.vstpreset`). Pro Tools reads
neither: it lists only `.tfx` files, which it normally writes itself when a user saves a setting.
This library writes them, so a plug-in can ship its factory presets to Pro Tools users without
anyone saving each one by hand.

- `tfx.py`: a reader and writer, standard library only (Python 3.9+), usable as a module or a
  command-line tool.
- `juce/TfxPresetExport.h`: for JUCE plug-ins, exports each preset's state and AAX parameter values
  in the form `tfx.py` turns into `.tfx` files.
- `examples/juce-export`: a small JUCE console tool using it.

For JUCE plug-ins, `tfx.py convert` takes presets in any of `.tfx`, `.aupreset` and `.vstpreset`
and writes all three.

Generated files are byte-identical to the ones Pro Tools saves for the same settings, checked
against settings saved by Pro Tools Developer from two JUCE plug-ins. The reader also round-trips
every `.tfx` on a Mac with Pro Tools installed: 3,731 files from Avid, AIR and third-party
plug-ins.

## Shipping factory presets

Put the `.tfx` files inside the AAX bundle:

```text
<Plug-in>.aaxplugin/Contents/Factory Presets/<plug-in name>/[<subfolder>/]<preset>.tfx
```

This is how Avid ships its own plug-ins' presets. What Pro Tools did with them in our tests:

- The presets appear in the Librarian menu. Subfolders become submenus.
- Pro Tools copies each preset into the user's settings folder,
  `~/Documents/Pro Tools/Plug-In Settings/<plug-in name>/`, if that folder doesn't already have a
  file of that name. The copy happened when the plug-in was next opened, including into a folder that
  already existed.
- A file the user already has is not overwritten. So a preset you retune in an update won't reach
  users who already have it under the same name, and a renamed preset leaves the old copy behind.
  Give a preset a new name if its old version should stay distinguishable.
- `/Library/Application Support/Avid/Audio/Plug-In Settings`, the system folder older versions of
  Pro Tools used, is no longer read.

**Add the files before signing.** The bundle's code signature (PACE's `wraptool`, then Apple's)
seals everything under `Contents/`, so files added afterwards break the signature and Pro Tools
won't load the plug-in. Build the AAX, write `Contents/Factory Presets`, then run `wraptool sign`.

`<plug-in name>` is the plug-in's name as Pro Tools shows it (for JUCE, `PLUGIN_NAME`, which defaults
to `PRODUCT_NAME`).

## With JUCE

1. Write a small console tool (or a test) that links your processor and calls
   `tfxpresets::exportPresets()` or, if your presets are host programs, `tfxpresets::exportPrograms()`.
   See `examples/juce-export/Main.cpp`.

   ```cpp
   #include "TfxPresetExport.h"

   juce::ScopedJuceInitialiser_GUI juce;
   auto result = tfxpresets::exportPresets(outDir, [] { return std::make_unique<MyProcessor>(); },
                                           { { "Clean", "Guitar", [](juce::AudioProcessor& p) { /* apply */ return true; } } });
   ```

   Each preset is applied to a fresh processor. The export holds its `getStateInformation()`, its
   AAX parameter values, the plug-in's AAX type ID, and whether the plug-in has its own bypass
   parameter (which the `.vstpreset` writer needs).

2. Turn the export into `.tfx` files:

   ```sh
   python3 tfx.py juce-presets <export-dir> <manufacturer code> <plugin code> "<plug-in name>" "<bundle>/Contents/Factory Presets"
   ```

   With JUCE's defaults the AAX manufacturer and product IDs are your `PLUGIN_MANUFACTURER_CODE`
   and `PLUGIN_CODE`.

3. Sign the bundle.

The export mirrors JUCE's AAX wrapper (`juce_audio_plugin_client_AAX.cpp`):

- Parameters are listed in `getParameters()` order, by parameter ID. They're listed by index under
  the legacy parameter API or `JUCE_FORCE_USE_LEGACY_PARAM_IDS`.
- Meters are left out, as are the host bypass parameter (`getBypassParameter()`, which the wrapper
  registers as AAX's master bypass) and any parameter Pro Tools leaves out of saved settings.
- Values are the normalized `getValue()`.

If your plug-in overrides the wrapper's parameter IDs or AAX codes, adjust to match.

## Converting between formats (JUCE plug-ins)

A JUCE plug-in's state (`getStateInformation()`) is in each of its preset formats: as is in a
`.tfx`'s `juce` chunk, under `jucePluginState` in an `.aupreset`, and in a `.vstpreset`'s component
state with a few bytes JUCE's VST3 wrapper adds. So a preset in one format converts to the others:

```sh
python3 tfx.py convert ~/"Documents/Pro Tools/Plug-In Settings/My Plug-in" -o presets
python3 tfx.py convert presets-from-logic/*.aupreset -o presets --plugin ~/Library/Audio/Plug-Ins/VST3/"My Plug-in.vst3"
```

Give files or folders; folders are searched and their subfolders kept. Each preset is written as
`presets/AAX/<name>.tfx`, `presets/AU/<name>.aupreset` and `presets/VST3/<name>.vstpreset`, named
after its file. `--formats aax,au,vst3` picks which. A `.tfx` given as input is copied as is.

On macOS, AU and VST3 presets go in `~/Library/Audio/Presets/<manufacturer>/<plug-in name>/`. For
where `.tfx` files go, see "Shipping factory presets" above.

### A .tfx from an AU or VST3 preset

A `.tfx` also holds every parameter's normalized value, which AU and VST3 presets don't. JUCE
restores a setting from its state alone, but Pro Tools' compare light checks the plug-in against
these values (`CompareActiveChunk` in the AAX SDK, which JUCE doesn't override). So `convert` works
them out from the plug-in itself. `--plugin` names the plug-in's `.vst3`. `tools/vst3-host`, a small JUCE program, loads each
preset into it and reports the parameter values and the plug-in's AAX type ID. A JUCE VST3
parameter's ID is a hash of its JUCE parameter ID, so the parameter IDs are found by hashing the
strings in the preset's state (an `AudioProcessorValueTreeState` saves `<PARAM id="...">`). The
result is the `.tfx` Pro Tools would save. If a parameter's ID can't be found that way, `convert`
says which parameter and stops.

Build the helper once:

```sh
cd tools/vst3-host
cmake -B build -DJUCE_DIR=/path/to/JUCE && cmake --build build --config Release
```

`convert` finds it there. Otherwise pass `--host` or set `TFX_VST3_HOST`.

`--plugin` is worth giving even when it isn't needed. Every preset is then loaded into the plug-in
first. A plug-in that won't load a preset or is a different plug-in is an error, and a state that
changes on loading gets a warning.

### What the files say, and the options

The manufacturer and plug-in codes come from each file: the AAX IDs in a `.tfx`, the manufacturer
and subtype in an `.aupreset`, and the class ID in a `.vstpreset`. With JUCE's defaults all of these
are `PLUGIN_MANUFACTURER_CODE` and `PLUGIN_CODE`. If your plug-in sets them differently, pass
`--manufacturer` and `--product`. The other options:

- `--au-type`: the AU type, `aufx` (an effect, the default), `aumu` (an instrument), `aumf` (an
  effect that takes MIDI) or `aumi` (a MIDI processor). It's taken from an `.aupreset` given as input.
  JUCE doesn't check it when it loads a preset, but hosts use it to match presets to plug-ins.
- `--bypass-parameter`: the plug-in has its own bypass parameter (`getBypassParameter()`). JUCE's
  VST3 wrapper then leaves its own bypass out of the state it saves. It's read from a `.vstpreset`
  given as input, or from the plug-in with `--plugin`. The preset loads either way; this only makes
  the file match what a host would save.
- `--class-id`: the VST3 class ID as 32 hex digits, for a plug-in built with
  `JUCE_VST3_COMPONENT_CLASS` or `JUCE_VST3_CAN_REPLACE_VST2=1`. Their class IDs aren't derived from
  the codes.

Presets from plug-ins that aren't built with JUCE are refused. Their state is the vendor's own
format, and nothing says the formats share it.

### What's written

- `.aupreset`: the property list `AUBase::SaveState` writes (`version` 0, `type`, `subtype`,
  `manufacturer`, `name`), with the state under `jucePluginState`, where JUCE's AU wrapper keeps it.
  `data`, the AU SDK's own parameter values, is left empty: JUCE removes it before restoring and
  sets every parameter from the state.
- `.vstpreset`: Steinberg's preset file. That's a header (`VST3`, version 1, the class ID, the offset
  of the chunk list), then the component state and an empty controller state, then the chunk list.
  The component state is the plug-in state followed by what JUCE's VST3 wrapper appends: an int64 0,
  a small ValueTree holding the wrapper's bypass, the ValueTree's size as an int64, and
  `JUCEPrivateData`.
- `.tfx`: as described below, with the `elck` values from the plug-in.

`inspect` reads `.vstpreset` and `.aupreset` files too.

## File format

A `.tfx` is a sequence of AAX plug-in chunks (`AAX_SPlugInChunk` in the AAX SDK) back to back, with
no file header. Each chunk, big-endian:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | size of the whole chunk, header included (int32) |
| 4 | 4 | version (int32) |
| 8 | 4 | manufacturer ID (four-character code) |
| 12 | 4 | product ID |
| 16 | 4 | plug-in type ID: the AAX type of the instance it was saved from (JUCE: `jccc` for stereo in and out) |
| 20 | 4 | chunk ID |
| 24 | 32 | name, NUL-padded (some writers leave junk after the NUL) |
| 56 | size - 56 | data |

A plug-in built on the AAX SDK's `AAX_CEffectParameters` (JUCE's are) saves two chunks:

1. `elck`, version -1, named "Complete Controls State": the parameter values. The data is
   `01 01 01 01`, then per parameter:
   - its name, `<type>_<parameter ID>`, NUL-terminated and padded to a multiple of 4 bytes;
   - its value, big-endian.

   | Type | Value |
   |---|---|
   | `d_` | double, 8 bytes. Every parameter of an `AAX_CEffectParameters` plug-in, as its normalized value |
   | `f_` | float, 4 bytes |
   | `l_` | int32, 4 bytes |
   | `s_` | int16, then 2 bytes of padding |
   | `r_` | string, NUL-terminated, padded to a multiple of 4 bytes |

   The master bypass is left out.
2. The plug-in's own chunk, whatever its `GetChunk()` returns. For JUCE this is `juce`, version 0,
   with no name, and its data is `getStateInformation()` as is.

The same layout is in the AAX SDK's `AAX_CChunkDataParser`. Pro Tools loads a setting saved from one
of a plug-in's channel layouts into the others, so the type ID of the default layout is fine.

## Python

```python
import tfx

data = tfx.build("Exmp", "Tfxe", "jccc",
                 tfx.juce_controls([("gain", 0.5729), ("mode", 0.5)]),   # normalized values
                 state_bytes)                                            # getStateInformation()

setting = tfx.TfxFile.read("Clean.tfx")
setting.controls                 # [Control(type='d', name='gain', value=0.5729...), ...]
setting.plugin_chunk.data        # the plug-in's own state
```

`TfxFile.from_bytes(data).to_bytes() == data` for any well-formed file.

To ship one export in all three formats, read it once and write each preset with the format's
writer:

```python
export = tfx.read_juce_export("export")      # what TfxPresetExport.h wrote
for preset in export.presets:                # preset.relative is [<category>/]<name>, as file names
    au = tfx.juce_aupreset(preset.name, preset.state, "Exmp", "Tfxe")
    vst3 = tfx.juce_vstpreset(preset.state, "Exmp", "Tfxe",
                              plugin_has_bypass_parameter=bool(export.bypass_parameter),
                              meta_info=tfx.vst3_meta_info("TFX Example", "Fx"))
```

`vst3_meta_info` is the `Info` chunk hosts add to the presets they save, which their preset
browsers show. It's optional: a preset loads without it.

## Command line

```sh
python3 tfx.py inspect Clean.tfx                 # IDs, parameter values, and a JUCE state's XML
python3 tfx.py build spec.json Clean.tfx         # one file from a JSON description
python3 tfx.py juce-presets <export-dir> <manufacturer> <product> "<name>" <out-dir>
python3 tfx.py convert <preset or folder> ... -o <out-dir> [--plugin <.vst3>]   # JUCE plug-ins only
```

`build` takes:

```json
{
  "manufacturer": "Exmp", "product": "Tfxe", "pluginType": "jccc",
  "controls": [["gain", 0.5729], {"type": "l", "name": "mode", "value": 2}],
  "pluginChunkFile": "state.bin"
}
```

A control given as `[id, value]` is a JUCE-style normalized float. One given as an object is
written as is. `pluginChunkBase64` can stand in for `pluginChunkFile`, and `pluginChunkId`
(default `juce`) and `pluginChunkVersion` (default 0) set the plug-in chunk's header.

## Tests

```sh
python3 -m unittest discover -s tests
```

GitHub Actions runs them on every push to main and every pull request: with macOS's own `python3` (3.9, the oldest supported) and with the newest Python.

## Status

Tested on macOS with Pro Tools Developer and JUCE 9 plug-ins: generated files load, subfolders show
as submenus, a setting made for stereo loads on a mono track, and presets in a signed bundle are
listed and copied as described above. Not tested: Windows, AudioSuite, and plug-ins that aren't
built on `AAX_CEffectParameters`. Reports welcome.

Conversion was tested on macOS with three JUCE 9 plug-ins, one of them with its own bypass
parameter, using every setting Pro Tools had saved for them. Each converted `.aupreset` and
`.vstpreset` was loaded into the plug-in's AU and VST3 builds through JUCE's plug-in hosting. The
plug-in then saved exactly the state from the `.tfx`. Each `.vstpreset` was also byte-identical to
the one the VST3 SDK's `PresetFile` saved from the loaded plug-in. Converting those AU and VST3
presets back with `--plugin` gave `.tfx` files byte-identical to the ones Pro Tools saved. Not yet
tried in a DAW's own preset browser (Logic, Cubase, Live), on Windows, or for plug-ins built with
`JUCE_VST3_CAN_REPLACE_VST2=1` or `JUCE_FORCE_USE_LEGACY_PARAM_IDS`.

Not affiliated with or endorsed by Avid. Pro Tools and AAX are trademarks of Avid Technology, Inc.

## License

MIT, see [LICENSE](LICENSE).
