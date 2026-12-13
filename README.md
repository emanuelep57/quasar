# Quasar

Quasar è un servizio OpenStack che porta i sensori IoT nel cloud come una qualsiasi altra risorsa. Un progetto registra la propria scheda, ad esempio un ESP32 con i suoi sensori, e gli altri progetti possono chiederne l'accesso e leggerne i dati, come farebbero con una VM o un volume.

Si installa come plugin di DevStack e usa due servizi che OpenStack ha già:

- **Keystone** per l'autenticazione: ogni richiesta arriva con il token di un utente, e i permessi dipendono dal suo progetto e dal suo ruolo (oslo.policy).
- **Placement** per l'inventario: ogni scheda è un *resource provider*, e un progetto che la usa ha un'*allocazione* su di essa. È Placement a impedire che più progetti di quelli previsti usino la stessa scheda.

Per i dati usa **Mosquitto**, un broker MQTT esterno a OpenStack che il plugin installa e configura: le schede ci pubblicano le letture e i progetti autorizzati le leggono.

## Architettura

```
 Horizon / client ──token──▶ quasar-api ──▶ Keystone, Placement
                                  │
                                  ├──▶ MySQL (schede e accessi)
                                  ├──▶ CA di Quasar (certificati delle schede, CRL)
                                  ├──▶ Mosquitto (utenti e permessi MQTT, porta 1883 locale)
                                  └──▶ Tailscale (auth key delle schede)

 scheda ESP32 ──tailnet, TLS reciproco, 8883──▶ Mosquitto ◀──TLS + utente e password, 8884── chi legge
```

- **quasar-api** (Flask, dietro uWSGI e Apache) gestisce schede, richieste di accesso e allocazioni.
- **Il database MySQL** di Quasar ha due tabelle: `devices`, con le schede, il progetto proprietario e il numero di serie del certificato, e `access`, con le richieste di accesso, se sono approvate e l'eventuale allocazione in Placement.
- **La CA di Quasar** firma il certificato di ogni scheda a partire dalla CSR del proprietario: la chiave privata della scheda non passa mai da Quasar. Quando una scheda viene cancellata il suo certificato finisce nella CRL, e il broker la rifiuta.
- **Mosquitto** ha due porte esterne: la 8883 con TLS reciproco per le schede (il CN del certificato è il nome utente) e la 8884 con TLS e utente/password per chi legge. Utenti e permessi per topic li crea quasar-api con la dynamic security di Mosquitto.
- **Tailscale** mette la scheda e il server del broker nella stessa rete privata (la tailnet), così la scheda raggiunge il broker anche se non è sulla sua stessa rete locale. Alla registrazione Quasar genera una auth key monouso, e la policy della tailnet lascia raggiungere alla scheda solo il broker.

## Il giro di una scheda

1. Il proprietario registra la scheda (`POST /v1/devices`) con la CSR e i tipi di sensore. Quasar crea il resource provider in Placement, firma il certificato, crea l'utente sul broker e restituisce certificato, CA e auth key Tailscale.
2. La scheda entra nella tailnet e pubblica su `quasar/<nome>/<sensore>` con TLS reciproco.
3. Un altro progetto chiede l'accesso, il proprietario lo approva.
4. Il progetto alloca la scheda: Quasar crea l'allocazione in Placement e gli restituisce utente e password MQTT, con il solo permesso di lettura sui topic della scheda.
5. Al rilascio Quasar cancella l'utente e l'allocazione. Alla cancellazione della scheda revoca il certificato e la toglie dalla tailnet.

## API

| Metodo | Indirizzo | Cosa fa |
|---|---|---|
| `POST` | `/v1/devices` | Registra una scheda |
| `GET` | `/v1/devices` | Elenca le schede |
| `DELETE` | `/v1/devices/{id}` | Cancella una scheda (solo il proprietario) |
| `POST` | `/v1/devices/{id}/access` | Chiede l'accesso a una scheda |
| `GET` | `/v1/devices/{id}/access` | Elenca le richieste di accesso |
| `PUT` | `/v1/devices/{id}/access/{project}` | Approva una richiesta (solo il proprietario) |
| `DELETE` | `/v1/devices/{id}/access/{project}` | Rifiuta o revoca l'accesso (solo il proprietario) |
| `POST` | `/v1/devices/{id}/allocation` | Alloca la scheda e riceve le credenziali MQTT |
| `DELETE` | `/v1/devices/{id}/allocation` | Rilascia la scheda |

## Installazione

Nel `local.conf` di DevStack:

```
enable_plugin quasar https://github.com/emanuelep57/quasar master
QUASAR_BROKER_ADDRESSES=IP:<indirizzo del server nella tailnet>
QUASAR_TAILSCALE_API_KEY=<token dell'API di Tailscale>
```

Il certificato del broker deve contenere tutti gli indirizzi con cui schede e lettori lo raggiungono, altrimenti il controllo TLS fallisce. Il plugin ci mette da solo l'indirizzo del server DevStack e `127.0.0.1`; in `QUASAR_BROKER_ADDRESSES` si aggiungono gli altri, ad esempio quello nella tailnet. Il plugin installa Mosquitto, crea la CA e il certificato del broker, registra Quasar in Keystone e avvia `quasar-api`.

Il pannello di Horizon sta in un repository separato, [quasar-dashboard](https://github.com/emanuelep57/quasar-dashboard), e si abilita con un secondo `enable_plugin`.

## Struttura

| Cartella | Contenuto |
|---|---|
| `quasar/` | Il servizio: API (`api.py`), permessi (`policy.py`), database (`db.py`), CA (`ca.py`), broker (`broker.py`), Placement (`placement.py`), Tailscale (`tailscale.py`) |
| `quasar/tests/` | Test con `unittest`, con Placement, broker e Tailscale finti |
| `devstack/` | Il plugin DevStack e la configurazione di Mosquitto |
| `esp32/` | Il firmware MicroPython con Tailscale e lo script della scheda (vedi sotto) |

I test si lanciano dalla cartella principale del repository con:

```
python -m unittest discover -s quasar/tests -t .
```

`-s` è la cartella dove cercare i test, `-t .` dice che la radice del progetto è la cartella corrente, così i test importano il codice come `quasar.api`, `quasar.ca` e così via.

## La scheda: ESP32 con Tailscale

La cartella `esp32/` serve a portare la scheda (ESP32-WROOM-32) dentro la tailnet, così che possa pubblicare sul broker di Quasar senza stare sulla stessa rete della VM.

Non esiste un client Tailscale per MicroPython, quindi ho scritto un piccolo modulo in C, `microlink`, che fa da ponte verso [MicroLink](https://github.com/CamM2325/microlink), un client Tailscale in C per ESP32. Lo script della scheda resta in Python e usa solo tre funzioni: `microlink.connect()`, `microlink.ip()` e `microlink.tunnel()`.

### File

| File | A cosa serve |
|---|---|
| `esp32/microlink/modmicrolink.c` | Il modulo C con `connect()`, `ip()` e `tunnel()` |
| `esp32/microlink/micropython.cmake` | Aggiunge il modulo al firmware e lo collega a MicroLink |
| `esp32/QUASAR_ESP32/mpconfigboard.cmake` | Dice quale chip usare e dove trovare MicroLink |
| `esp32/QUASAR_ESP32/mpconfigboard.h` | Nome della scheda e Bluetooth spento |
| `esp32/QUASAR_ESP32/sdkconfig.board` | Le impostazioni ridotte per far stare Tailscale nella memoria della scheda |
| `esp32/mqtt_sensori.py` | Lo script della scheda: Wi-Fi, tailnet, MQTT con TLS reciproco, letture dei sensori |

La memoria della scheda è poca, e con le impostazioni normali Tailscale non ci stava. Per questo ho spento il Bluetooth, che non serve, e ho ridotto la memoria usata da Wi-Fi, TLS e MicroLink. Inoltre nella policy della tailnet ho lasciato solo il relay di Francoforte: quando la scheda entra nella tailnet, il server di Tailscale le manda l'elenco dei nodi e dei relay, e con tutti i relay l'elenco era troppo grande per la sua memoria.

`QUASAR_ESP32/` contiene le impostazioni con cui compilare il firmware: sono quelle normali dell'ESP32, più le riduzioni descritte sopra.

### Compilazione (Linux o WSL)

```bash
# ESP-IDF 5.5.1
git clone -b v5.5.1 --recursive https://github.com/espressif/esp-idf.git ~/esp/esp-idf
~/esp/esp-idf/install.sh esp32
. ~/esp/esp-idf/export.sh

# MicroPython 1.29.0
git clone -b v1.29.0 https://github.com/micropython/micropython.git ~/esp/micropython
make -C ~/esp/micropython/mpy-cross
make -C ~/esp/micropython/ports/esp32 submodules

# le cartelle di esp32/ e MicroLink accanto, alla versione provata
mkdir -p ~/esp/quasar && cp -r esp32/microlink esp32/QUASAR_ESP32 ~/esp/quasar/
git clone https://github.com/CamM2325/microlink.git ~/esp/quasar/microlink-src
git -C ~/esp/quasar/microlink-src checkout ebfd26ac770422f84492756efc298a11363d0f30

# firmware
cd ~/esp/micropython/ports/esp32
make BOARD_DIR=~/esp/quasar/QUASAR_ESP32 USER_C_MODULES=~/esp/quasar/microlink/micropython.cmake
```

Il risultato è `build-QUASAR_ESP32/firmware.bin`, da scrivere sulla scheda:

```bash
py -m esptool --chip esp32 --port COM3 -b 115200 write_flash -z 0x1000 firmware.bin
```

### Uso

1. Generare la chiave della scheda e la CSR con `openssl`, registrare la scheda da Horizon con la CSR e scaricare il certificato firmato, `ca.crt` e `tailscale.key`.
2. Inserire nome e password del Wi-Fi in `mqtt_sensori.py`.
3. Copiare tutto sulla scheda:

```bash
py -m mpremote connect COM3 cp esp32-aula3.key : + cp esp32-aula3.crt : + cp ca.crt : + cp tailscale.key : + cp mqtt_sensori.py : + reset
```

La auth key vale una volta sola e scade dopo un'ora: se la scheda non entra nella tailnet in tempo, bisogna registrarla di nuovo per averne una nuova.
