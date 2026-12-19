idf_component_register(SRCS "main.c"
                       REQUIRES boot_state bootloader_support spi_flash esp_driver_uart esp_hw_support
                                esp_system esp_timer esp_rom mbedtls)
target_compile_definitions(${COMPONENT_LIB} PRIVATE
    APP_NAME="${APP_NAME}" CRASH_BEFORE_CONFIRM=${CRASH_BEFORE_CONFIRM} APP_VERSION=${APP_VERSION})
if(BIG_BLOB)
    # Symbols _binary_bigblob_bin_start/_end come from the file name.
    target_add_binary_data(${COMPONENT_LIB} "${BIG_BLOB}" BINARY)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE BIG_IMAGE=1)
else()
    target_compile_definitions(${COMPONENT_LIB} PRIVATE BIG_IMAGE=0)
endif()
