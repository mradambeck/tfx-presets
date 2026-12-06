// TfxVst3Host <plugin.vst3> <preset.vstpreset> ...
//
// Loads each preset into one instance of the plug-in (setPreset, the VST3 SDK's PresetFile) and
// prints JSON:
//
//   {"aaxPluginID": "jccc",
//    "presets": [{"file": "...", "loaded": true,
//                 "savedPreset": "<base64 of getPreset() after loading>",
//                 "parameters": [{"vst3ID": 12345, "value": "0.5", "bypass": false, "automatable": true}, ...]}]}
//
// Parameters are in the plug-in's order, which for a JUCE plug-in is the order its AAX wrapper
// registers them in. Values are normalized, with 9 significant digits so they read back as the exact
// float. tfx.py maps the VST3 IDs back to JUCE parameter IDs (JUCE hashes one into the other).
//
// MIT licensed, see LICENSE.

#include <juce_audio_processors/juce_audio_processors.h>

#include <cstdio>

static juce::String fourCC (juce::int32 code)
{
    juce::String text;
    for (int shift = 24; shift >= 0; shift -= 8)
        text << static_cast<char> ((static_cast<juce::uint32> (code) >> shift) & 0xff);
    return text;
}

int main (int argc, char** argv)
{
    juce::ScopedJuceInitialiser_GUI juceInit;

    if (argc < 3)
    {
        std::fputs ("usage: TfxVst3Host <plugin.vst3> <preset.vstpreset> ...\n", stderr);
        return 2;
    }

    juce::VST3PluginFormat format;
    juce::OwnedArray<juce::PluginDescription> found;
    format.findAllTypesForFile (found, juce::File (argv[1]).getFullPathName());
    if (found.isEmpty())
    {
        std::fprintf (stderr, "no VST3 plug-in in %s\n", argv[1]);
        return 1;
    }

    juce::String error;
    auto instance = format.createInstanceFromDescription (*found[0], 48000.0, 512, error);
    auto* vst3 = instance != nullptr ? instance->getVST3Client() : nullptr;
    if (vst3 == nullptr)
    {
        std::fprintf (stderr, "couldn't load %s: %s\n", argv[1], error.toRawUTF8());
        return 1;
    }

    // The AAX type ID JUCE gives the plug-in's default main bus layout (as TfxPresetExport.h does).
    const auto layout = instance->getBusesLayout();
    const auto aaxID = juce::AAXClientExtensions().getPluginIDForMainBusConfig (
        layout.getMainInputChannelSet(), layout.getMainOutputChannelSet(), false);

    juce::Array<juce::var> presets;
    bool allLoaded = true;
    for (int i = 2; i < argc; ++i)
    {
        juce::File file (argv[i]);
        juce::MemoryBlock data;
        auto* entry = new juce::DynamicObject();
        entry->setProperty ("file", file.getFullPathName());

        const bool loaded = file.loadFileAsData (data) && vst3->setPreset (data);
        allLoaded = allLoaded && loaded;
        entry->setProperty ("loaded", loaded);

        if (loaded)
        {
            const auto saved = vst3->getPreset();
            entry->setProperty ("savedPreset", juce::Base64::toBase64 (saved.getData(), saved.getSize()));

            juce::Array<juce::var> parameters;
            const auto* bypass = instance->getBypassParameter();
            for (auto* parameter : instance->getParameters())
            {
                auto* hosted = dynamic_cast<juce::HostedAudioProcessorParameter*> (parameter);
                char value[32];
                std::snprintf (value, sizeof (value), "%.9g", static_cast<double> (parameter->getValue()));

                auto* p = new juce::DynamicObject();
                p->setProperty ("vst3ID", hosted != nullptr ? hosted->getParameterID().getLargeIntValue() : -1);
                p->setProperty ("name", parameter->getName (256));
                p->setProperty ("value", juce::String (value));
                p->setProperty ("bypass", parameter == bypass);
                p->setProperty ("automatable", parameter->isAutomatable());
                parameters.add (juce::var (p));
            }
            entry->setProperty ("parameters", parameters);
        }
        presets.add (juce::var (entry));
    }

    auto* result = new juce::DynamicObject();
    result->setProperty ("aaxPluginID", fourCC (aaxID));
    result->setProperty ("presets", presets);
    std::fputs (juce::JSON::toString (juce::var (result), juce::JSON::FormatOptions{}.withSpacing (juce::JSON::Spacing::none)).toRawUTF8(), stdout);
    std::fputs ("\n", stdout);
    std::fflush (stdout);

    // Some plug-ins crash when they're unloaded outside a full host. The output is written by now,
    // so leave without tearing the instance down.
    std::_Exit (allLoaded ? 0 : 1);
}
