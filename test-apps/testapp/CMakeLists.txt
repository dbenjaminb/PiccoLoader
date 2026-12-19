cmake_minimum_required(VERSION 3.16)
# Build variants:  idf.py -B build_a -DAPP_NAME=A build
#                  idf.py -B build_b -DAPP_NAME=B build
#                  idf.py -B build_b_crash -DAPP_NAME=B -DCRASH_BEFORE_CONFIRM=1 build
#                  idf.py -B build_b_big -DAPP_NAME=B -DAPP_VERSION=4 -DBIG_BLOB=/path/bigblob.bin build
set(APP_NAME "A" CACHE STRING "Letter the test app prints (A or B)")
set(CRASH_BEFORE_CONFIRM 0 CACHE STRING "1: abort before confirming a trial")
set(APP_VERSION 1 CACHE STRING "Version number the test app prints (ver=N)")
set(BIG_BLOB "" CACHE FILEPATH "Optional file to embed, to make a large image (must be named bigblob.bin)")
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../../common/boot_state")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(testapp)
