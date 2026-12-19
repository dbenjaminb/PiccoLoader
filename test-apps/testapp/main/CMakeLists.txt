idf_component_register(SRCS "main.c"
                       REQUIRES boot_state bootloader_support spi_flash esp_driver_uart esp_hw_support esp_system)
target_compile_definitions(${COMPONENT_LIB} PRIVATE
    APP_NAME="${APP_NAME}" CRASH_BEFORE_CONFIRM=${CRASH_BEFORE_CONFIRM})
