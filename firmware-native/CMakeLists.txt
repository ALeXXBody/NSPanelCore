# NSPanel Core — native ESP-IDF firmware (clean-room, no Arduino layer)
cmake_minimum_required(VERSION 3.16)

# Fixed project version — the git-describe default produced misleading
# "app-v0.1.2-dirty" app_init banners (R1 evidence from the serial console).
# P388-P390: the SPECIAL build (the migration/recovery firmware) - the
# flag routes through CMake (the PLATFORMIO_BUILD_FLAGS do not reach the
# IDF/CMake compile units).
# the version carries in TWO places: the app descriptor (PROJECT_VER,
# what make_recovery_set's integrity gate checks) and the firmware's
# self-reported version (FW_VERSION in protocol.h). The SPECIAL build
# (the migration/recovery firmware) is the separate line 0.99.0 -
# outside the Core's release train (the user design).
if(DEFINED ENV{NSP_SPECIAL_BUILD})
  set(PROJECT_VER "0.99.0")
  add_compile_definitions(NSP_SPECIAL_BUILD=1)
else()
  set(PROJECT_VER "0.2.11")
endif()
set(IDF_TARGET "esp32" CACHE STRING "Target ESP32")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(nspanel_core)
