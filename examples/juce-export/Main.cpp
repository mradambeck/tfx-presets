// A small processor with a gain, a choice, a host bypass parameter and two programs, exported with
// TfxPresetExport.h: once as its host programs, once as categorised presets.
#include "TfxPresetExport.h"

namespace
{
class ExampleProcessor final : public juce::AudioProcessor
{
public:
    ExampleProcessor()
        : AudioProcessor(BusesProperties().withInput("In", juce::AudioChannelSet::stereo())
                                          .withOutput("Out", juce::AudioChannelSet::stereo())),
          state(*this, nullptr, "STATE",
                { std::make_unique<juce::AudioParameterFloat>(juce::ParameterID { "gain", 1 }, "Gain",
                                                              juce::NormalisableRange<float>(-24.0f, 24.0f), 0.0f),
                  std::make_unique<juce::AudioParameterChoice>(juce::ParameterID { "mode", 1 }, "Mode",
                                                               juce::StringArray { "Clean", "Warm", "Hot" }, 0),
                  std::make_unique<juce::AudioParameterBool>(juce::ParameterID { "bypass", 1 }, "Bypass", false) })
    {
    }

    void setPreset(float gainDb, int mode)
    {
        state.getParameter("gain")->setValueNotifyingHost(state.getParameterRange("gain").convertTo0to1(gainDb));
        state.getParameter("mode")->setValueNotifyingHost(state.getParameterRange("mode").convertTo0to1(static_cast<float>(mode)));
    }

    juce::AudioProcessorParameter* getBypassParameter() const override { return state.getParameter("bypass"); }

    int getNumPrograms() override { return 2; }
    int getCurrentProgram() override { return program; }
    void setCurrentProgram(int index) override
    {
        program = index;
        index == 0 ? setPreset(0.0f, 0) : setPreset(6.0f, 2);
    }
    const juce::String getProgramName(int index) override { return index == 0 ? "Unity" : "Push"; }
    void changeProgramName(int, const juce::String&) override {}

    void getStateInformation(juce::MemoryBlock& data) override
    {
        if (auto xml = state.copyState().createXml())
            copyXmlToBinary(*xml, data);
    }
    void setStateInformation(const void* data, int size) override
    {
        if (auto xml = getXmlFromBinary(data, size))
            state.replaceState(juce::ValueTree::fromXml(*xml));
    }

    const juce::String getName() const override { return "TFX Example"; }
    void prepareToPlay(double, int) override {}
    void releaseResources() override {}
    void processBlock(juce::AudioBuffer<float>&, juce::MidiBuffer&) override {}
    double getTailLengthSeconds() const override { return 0.0; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    bool hasEditor() const override { return false; }
    juce::AudioProcessorEditor* createEditor() override { return nullptr; }

private:
    juce::AudioProcessorValueTreeState state;
    int program = 0;
};
} // namespace

int main(int argc, char* argv[])
{
    if (argc != 2)
    {
        std::fprintf(stderr, "usage: %s <out-dir>\n", argv[0]);
        return 2;
    }
    juce::ScopedJuceInitialiser_GUI juce;
    const auto out = juce::File::getCurrentWorkingDirectory().getChildFile(argv[1]);
    const auto create = [] { return std::make_unique<ExampleProcessor>(); };

    // Host programs as they are...
    auto result = tfxpresets::exportPrograms(out.getChildFile("programs"), create);

    // ...or your own preset list, with categories as Librarian subfolders.
    const auto preset = [](float gain, int mode) {
        return [gain, mode](juce::AudioProcessor& p) {
            static_cast<ExampleProcessor&>(p).setPreset(gain, mode);
            return true;
        };
    };
    if (result.wasOk())
        result = tfxpresets::exportPresets(out.getChildFile("presets"), create,
                                           { { "Unity", {}, preset(0.0f, 0) },
                                             { "Bright Lift", "Guitar", preset(3.5f, 1) },
                                             { "Slam", "Drums", preset(12.0f, 2) } });

    if (result.failed())
    {
        std::fprintf(stderr, "%s\n", result.getErrorMessage().toRawUTF8());
        return 1;
    }
    std::printf("exported to %s\n", out.getFullPathName().toRawUTF8());
    return 0;
}
