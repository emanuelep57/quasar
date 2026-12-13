// header che micropython legge durante la compilazione
// Scheda QUASAR_ESP32: WROOM-32 senza Bluetooth, con il client Tailscale
#define MICROPY_HW_BOARD_NAME            "Quasar ESP32 (Tailscale)"
#define MICROPY_HW_MCU_NAME              "ESP32"

// Bluetooth spento: libera circa 72 KB
#define MICROPY_PY_BLUETOOTH             (0)
// heap Python iniziale più piccolo (cresce da solo se serve)
#define MICROPY_GC_INITIAL_HEAP_SIZE     (40 * 1024)
