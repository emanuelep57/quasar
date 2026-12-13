// Modulo "microlink" per MicroPython: porta l'ESP32 dentro una tailnet di
// Tailscale usando MicroLink, un client Tailscale scritto in C per ESP.

#include <string.h>              
#include "py/runtime.h"           // API di MicroPython per i moduli in C: argomenti, oggetti, eccezioni
#include "py/mphal.h"             // l'equivalente di time.sleep_ms
#include "py/mperrno.h"           // codici di errore di OSError (ETIMEDOUT, ENOMEM)
#include "esp_wifi.h"             // per sapere se il Wi-Fi e' acceso
#include "microlink.h"            // funzioni pubbliche di MicroLink
#include "microlink_internal.h"   // funzioni interne di MicroLink per il tunnel verso un nodo

// il client Tailscale creato da microlink_init()
static microlink_t *ml;

// auth key e nome del dispositivo
static char auth_key_buf[128];
static char hostname_buf[64];

// Aspetta che ready(arg) restituisca true, controllando ogni 250 ms, al massimo timeout_ms.
// ready e retry sono funzioni passate come parametro: se c'e retry, la richiama ogni 5 secondi.
// La usano sia connect() sia tunnel()
static bool wait_for(bool (*ready)(uint32_t), uint32_t arg, mp_int_t timeout_ms, void (*retry)(uint32_t)) {
    for (mp_int_t t = 0; !ready(arg); t += 250) {
        if (t >= timeout_ms) {
            return false;
        }
        if (retry && t % 5000 == 0) {
            retry(arg);
        }
        mp_hal_delay_ms(250);
    }
    return true;
}

// condizione di connect(): la scheda e' nella tailnet e ha gia' l'indirizzo
static bool is_connected(uint32_t arg) {
    return microlink_is_connected(ml) && microlink_get_vpn_ip(ml) != 0;
}

// connect(auth_key, hostname, timeout=60): registra la scheda nella tailnet e aspetta l'indirizzo
static mp_obj_t mod_connect(size_t n_args, const mp_obj_t *args) {
    // senza Wi-Fi acceso andrebbe in crash
    wifi_mode_t mode;
    if (esp_wifi_get_mode(&mode) != ESP_OK) {
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("prima collegare il Wi-Fi"));
    }
    // il client si crea una volta sola: se lo script viene rilanciato si riusa
    if (ml == NULL) {
        strncpy(auth_key_buf, mp_obj_str_get_str(args[0]), sizeof(auth_key_buf) - 1);
        strncpy(hostname_buf, mp_obj_str_get_str(args[1]), sizeof(hostname_buf) - 1);
        microlink_config_t conf = {
            .auth_key = auth_key_buf,
            .device_name = hostname_buf,        // nome del nodo nella tailnet
            .enable_derp = true,    // relay di Tailscale se il collegamento diretto e' bloccato
            .enable_stun = true,    // scopre l'indirizzo pubblico della scheda dietro il NAT
            .enable_disco = true,   // prova il collegamento diretto con gli altri nodi
            .max_peers = CONFIG_ML_MAX_PEERS,
        };
        // crea il client e lo avvia
        ml = microlink_init(&conf);
        // se non c'e memoria per creare o avviare il client: errore
        if (ml == NULL || microlink_start(ml) != ESP_OK) {
            ml = NULL;
            mp_raise_OSError(MP_ENOMEM);
        }
    }
    // timeout in secondi se passato come terzo argomento, altrimenti 60
    mp_int_t timeout = n_args > 2 ? mp_obj_get_int(args[2]) * 1000 : 60000;
    // aspetta l'ingresso nella tailnet
    if (!wait_for(is_connected, 0, timeout, NULL)) {
        if (microlink_get_state(ml) == ML_STATE_AUTH_FAILED) {
            mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("auth key rifiutata"));
        }
        mp_raise_OSError(MP_ETIMEDOUT);
    }
    return mp_const_none;
}
// impacchetta mod_connect come funzione Python con 2 o 3 argomenti
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(connect_obj, 2, 3, mod_connect);

// ip(): indirizzo della scheda nella tailnet come stringa
static mp_obj_t mod_ip(void) {
    if (ml == NULL || !microlink_is_connected(ml)) {
        return mp_const_none;
    }
    char s[16];
    microlink_ip_to_str(microlink_get_vpn_ip(ml), s);
    return mp_obj_new_str(s, strlen(s));
}
static MP_DEFINE_CONST_FUN_OBJ_0(ip_obj, mod_ip);

// condizione di tunnel(): se il tunnel verso il nodo e' pronto (handshake fatto)
static bool tunnel_up(uint32_t peer) {
    return ml_wg_mgr_peer_is_up(ml, peer);
}

// retry di tunnel(): chiede a MicroLink di (ri)fare l'handshake con il nodo
static void request_handshake(uint32_t peer) {
    ml_wg_mgr_post_request(ml, ML_PEER_REQ_HANDSHAKE, peer);
}

// tunnel(indirizzo, timeout=15): apre il tunnel verso un nodo e aspetta che sia pronto.
static mp_obj_t mod_tunnel(size_t n_args, const mp_obj_t *args) {
    if (ml == NULL || !microlink_is_connected(ml)) {
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("prima microlink.connect()"));
    }
    uint32_t peer = microlink_parse_ip(mp_obj_str_get_str(args[0]));
    mp_int_t timeout = n_args > 1 ? mp_obj_get_int(args[1]) * 1000 : 15000;
    if (!wait_for(tunnel_up, peer, timeout, request_handshake)) {
        mp_raise_OSError(MP_ETIMEDOUT);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(tunnel_obj, 1, 2, mod_tunnel);

// nomi visibili da Python (microlink.connect, ip, tunnel)
static const mp_rom_map_elem_t microlink_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_microlink) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_ip), MP_ROM_PTR(&ip_obj) },
    { MP_ROM_QSTR(MP_QSTR_tunnel), MP_ROM_PTR(&tunnel_obj) },
};
// la tabella diventa il dizionario del modulo
static MP_DEFINE_CONST_DICT(microlink_globals, microlink_globals_table);

// il modulo: un oggetto di tipo module con quel dizionario
const mp_obj_module_t microlink_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&microlink_globals,
};
// lo aggiunge ai moduli integrati nel firmware
MP_REGISTER_MODULE(MP_QSTR_microlink, microlink_module);
