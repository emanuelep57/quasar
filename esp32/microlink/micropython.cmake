# Aggiunge il modulo microlink al firmware di MicroPython (letto con USER_C_MODULES=...).

# pacchetto con il nostro sorgente
add_library(usermod_microlink INTERFACE)
target_sources(usermod_microlink INTERFACE ${CMAKE_CURRENT_LIST_DIR}/modmicrolink.c)

# cartella degli header di MicroLink: serve a #include "microlink.h" e alla scansione
# delle MP_QSTR_ che MicroPython fa prima di compilare
idf_component_get_property(microlink_dir microlink COMPONENT_DIR)
target_include_directories(usermod_microlink INTERFACE ${microlink_dir}/include)

# usermod raccoglie tutti i moduli utente cosi il nostro entra nel firmware
target_link_libraries(usermod INTERFACE usermod_microlink)

# compila e collega anche MicroLink
list(APPEND IDF_COMPONENTS microlink)