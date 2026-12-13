
# Cosa deve far parte del firmware
# Come ESP32_GENERIC ma senza Bluetooth, per lasciare RAM a Tailscale.

# il chip: ESP32 classico
set(IDF_TARGET esp32)

# opzioni di ESP-IDF. Rispetto a ESP32_GENERIC manca sdkconfig.ble: niente Bluetooth, per salvare RAM
set(SDKCONFIG_DEFAULTS
    boards/sdkconfig.base
    ${MICROPY_BOARD_DIR}/sdkconfig.board
)

# MicroLink, clonato accanto a questa cartella:
list(APPEND EXTRA_COMPONENT_DIRS ${MICROPY_BOARD_DIR}/../microlink-src/components/microlink)