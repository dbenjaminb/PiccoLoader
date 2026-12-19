# Loader stage 2: an ESP-IDF 2nd-stage bootloader override (plan §4.4).
# Only build/bootloader/bootloader.bin is used; the app in main/ is a stub that
# exists because an IDF project needs one. loader/build.sh wraps it in stage 1.
cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(BOOTLOADER_EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../../common" APPEND)
project(picco_loader_stage2)
