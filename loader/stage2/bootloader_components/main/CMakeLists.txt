idf_component_register(SRCS "loader_main.c"
                       REQUIRES bootloader bootloader_support boot_state esp_rom hal soc spi_flash)
# Default IDF bootloader linker scripts: stage 2 lives exactly where the IDF
# bootloader does (iram_seg, iram_loader_seg, dram_seg).
idf_build_get_property(scripts BOOTLOADER_LINKER_SCRIPT)
target_linker_script(${COMPONENT_LIB} INTERFACE "${scripts}")
# IDF's try_load_partition() calls bootloader_load_image(), which validates
# (full SHA) unless SKIP_VALIDATE_* is set. Route it to the no-verify load.
target_link_libraries(${COMPONENT_LIB} INTERFACE "-Wl,--wrap=bootloader_load_image")
