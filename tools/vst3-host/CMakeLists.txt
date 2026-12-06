# TfxVst3Host: loads a JUCE plug-in's VST3 build, loads .vstpreset files into it and prints, as JSON,
# what tfx.py needs to write the matching .tfx files: each preset's parameter values and the
# plug-in's AAX type ID. tfx.py runs it for `convert --plugin`.
#
#   cmake -B build -DJUCE_DIR=/path/to/JUCE && cmake --build build --config Release
cmake_minimum_required(VERSION 3.22)
project(TfxVst3Host VERSION 0.1.0)

set(JUCE_DIR "" CACHE PATH "A JUCE checkout (8.0 or later)")
if(NOT JUCE_DIR)
    message(FATAL_ERROR "Pass -DJUCE_DIR=/path/to/JUCE")
endif()
add_subdirectory(${JUCE_DIR} juce)

juce_add_console_app(TfxVst3Host PRODUCT_NAME "TfxVst3Host")
target_sources(TfxVst3Host PRIVATE Main.cpp)
target_compile_definitions(TfxVst3Host PRIVATE JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0
    JUCE_PLUGINHOST_VST3=1 JUCE_PLUGINHOST_AU=0)
target_link_libraries(TfxVst3Host
    PRIVATE juce::juce_audio_processors
    PUBLIC juce::juce_recommended_config_flags juce::juce_recommended_warning_flags)
