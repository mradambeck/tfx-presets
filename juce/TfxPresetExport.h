#pragma once

// Exports a JUCE plug-in's presets with everything a Pro Tools .tfx needs: the plug-in's state
// (getStateInformation()), each AAX parameter's normalized value in the order JUCE's AAX wrapper
// registers them, and the plug-in's AAX type ID. Then:
//
//   python3 tfx.py juce-presets <export-dir> <manufacturer code> <plugin code> "<plug-in name>" <out-dir>
//
// writes the .tfx files. Typically called from a small console tool (or a test) that links the
// plug-in's processor; see examples/juce-export.
//
// Output, in <dir>:
//   <n>.state        getStateInformation() after preset n was applied to a fresh processor
//   manifest.json    {"aaxPluginID": "jccc", "bypassParameter": false,
//                     "presets": [{"name", "category", "file", "aaxParameters": [[id, "value"], ...]}]}
//
// bypassParameter says whether the plug-in has its own bypass parameter (getBypassParameter()),
// which changes what JUCE's VST3 wrapper adds to a .vstpreset's state.
//
// Needs juce_audio_processors. Call it with a MessageManager running if your processor needs one
// (juce::ScopedJuceInitialiser_GUI). MIT licensed, see LICENSE.

#include <juce_audio_processors/juce_audio_processors.h>

#include <cstdio>
#include <functional>
#include <memory>
#include <vector>

namespace tfxpresets
{
/** The AAX parameter values Pro Tools saves in a .tfx's "Complete Controls State", as JUCE's AAX
    wrapper registers them (addAudioProcessorParameters in juce_audio_plugin_client_AAX.cpp):
    every parameter in order, by parameter ID (or index when the plug-in uses the legacy parameter
    API or is built with JUCE_FORCE_USE_LEGACY_PARAM_IDS), without meters (never registered) and
    without the host bypass parameter (registered as the AAX master bypass, which Pro Tools leaves
    out of a saved setting). Each value is written with 9 significant digits, so it reads back as
    exactly the float the wrapper holds. */
inline juce::Array<juce::var> aaxParameterValues(juce::AudioProcessor& processor)
{
   #if JUCE_FORCE_USE_LEGACY_PARAM_IDS
    constexpr bool legacyIDs = true;
   #else
    constexpr bool legacyIDs = false;
   #endif

    juce::Array<juce::var> values;
    const auto* bypass = processor.getBypassParameter();
    for (auto* parameter : processor.getParameters())
    {
        if (parameter == bypass || ((parameter->getCategory() & 0xffff0000) >> 16) == 2)
            continue;

        const auto* withID = dynamic_cast<juce::AudioProcessorParameterWithID*>(parameter);
        const auto id = (withID != nullptr && ! legacyIDs) ? withID->paramID
                                                           : juce::String(parameter->getParameterIndex());
        char value[32];
        std::snprintf(value, sizeof(value), "%.9g", static_cast<double>(parameter->getValue()));
        values.add(juce::Array<juce::var> { id, juce::String(value) });
    }
    return values;
}

/** The AAX plug-in type ID of the processor's current main bus layout, e.g. "jccc" for stereo in
    and out with JUCE's default IDs. A .tfx saved from any of the plug-in's layouts loads into the
    others, so the default layout is the one to use. */
inline juce::String aaxPluginTypeID(juce::AudioProcessor& processor)
{
    const auto layout = processor.getBusesLayout();
    const auto id = static_cast<juce::uint32>(processor.getAAXClientExtensions().getPluginIDForMainBusConfig(
        layout.getMainInputChannelSet(), layout.getMainOutputChannelSet(), false));
    juce::String text;
    for (int shift = 24; shift >= 0; shift -= 8)
        text << static_cast<char>((id >> shift) & 0xff);
    return text;
}

struct Preset
{
    juce::String name;
    juce::String category;   // a subfolder in Pro Tools' Librarian menu; empty for the top level
    std::function<bool(juce::AudioProcessor&)> apply;   // returns false if it couldn't be applied
};

using ProcessorFactory = std::function<std::unique_ptr<juce::AudioProcessor>()>;

/** Applies each preset to a fresh processor from createProcessor (so no preset inherits another's
    leftovers) and writes the export described at the top of this file. */
inline juce::Result exportPresets(const juce::File& dir, const ProcessorFactory& createProcessor,
                                  const std::vector<Preset>& presets)
{
    if (! dir.createDirectory())
        return juce::Result::fail("Couldn't create " + dir.getFullPathName());

    juce::Array<juce::var> entries;
    for (size_t i = 0; i < presets.size(); ++i)
    {
        const auto& preset = presets[i];
        auto processor = createProcessor();
        if (processor == nullptr || ! preset.apply(*processor))
            return juce::Result::fail("Preset '" + preset.name + "' couldn't be applied");

        juce::MemoryBlock state;
        processor->getStateInformation(state);
        if (state.isEmpty())
            return juce::Result::fail("Preset '" + preset.name + "' saved an empty state");
        const auto fileName = juce::String(static_cast<int>(i)) + ".state";
        if (! dir.getChildFile(fileName).replaceWithData(state.getData(), state.getSize()))
            return juce::Result::fail("Couldn't write " + fileName);

        auto* entry = new juce::DynamicObject();
        entry->setProperty("name", preset.name);
        entry->setProperty("category", preset.category);
        entry->setProperty("file", fileName);
        entry->setProperty("aaxParameters", aaxParameterValues(*processor));
        entries.add(juce::var(entry));
    }

    auto processor = createProcessor();
    if (processor == nullptr)
        return juce::Result::fail("Couldn't create the processor");

    auto* manifest = new juce::DynamicObject();
    manifest->setProperty("aaxPluginID", aaxPluginTypeID(*processor));
    manifest->setProperty("bypassParameter", processor->getBypassParameter() != nullptr);
    manifest->setProperty("presets", entries);
    if (! dir.getChildFile("manifest.json").replaceWithText(juce::JSON::toString(juce::var(manifest))))
        return juce::Result::fail("Couldn't write manifest.json");
    return juce::Result::ok();
}

/** The same for a plug-in whose presets are its host programs (getNumPrograms(),
    setCurrentProgram(), getProgramName()), all at the top level. */
inline juce::Result exportPrograms(const juce::File& dir, const ProcessorFactory& createProcessor)
{
    auto probe = createProcessor();
    if (probe == nullptr)
        return juce::Result::fail("Couldn't create the processor");

    std::vector<Preset> presets;
    for (int i = 0; i < probe->getNumPrograms(); ++i)
        presets.push_back({ probe->getProgramName(i), {}, [i](juce::AudioProcessor& p) {
            p.setCurrentProgram(i);
            return true;
        } });
    return exportPresets(dir, createProcessor, presets);
}
} // namespace tfxpresets
