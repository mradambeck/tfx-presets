# A console tool that exports a small JUCE processor's presets with TfxPresetExport.h, to show the
# wiring and to check the header compiles. Your own tool would link your plug-in's processor instead.
#
#   cmake -B build -DJUCE_DIR=/path/to/JUCE && cmake --build build
#   build/TfxExportExample_artefacts/TfxExportExample out
#   python3 ../../tfx.py juce-presets out Exmp Tfxe "TFX Example" presets
cmake_minimum_required(VERSION 3.22)
project(TfxExportExample VERSION 0.1.0)

set(JUCE_DIR "" CACHE PATH "A JUCE checkout (7.0 or later)")
if(NOT JUCE_DIR)
    message(FATAL_ERROR "Pass -DJUCE_DIR=/path/to/JUCE")
endif()
add_subdirectory(${JUCE_DIR} juce)

juce_add_console_app(TfxExportExample PRODUCT_NAME "TfxExportExample")
target_sources(TfxExportExample PRIVATE Main.cpp)
target_include_directories(TfxExportExample PRIVATE ../../juce)
target_compile_definitions(TfxExportExample PRIVATE JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0)
target_link_libraries(TfxExportExample
    PRIVATE juce::juce_audio_processors
    PUBLIC juce::juce_recommended_config_flags juce::juce_recommended_warning_flags)
