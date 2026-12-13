# Script MicroPython: entra nella tailnet e pubblica
# le letture dei sensori sul broker di Quasar con TLS reciproco (porta 8883).
import network, time, ntptime, ssl, json, dht, machine
import microlink
from umqtt.simple import MQTTClient, MQTTException

WIFI_SSID = "nome-rete"
WIFI_PASS = "password-rete"
BROKER = "100.x.y.z"                      # indirizzo del broker nella tailnet, presente nel SAN del suo certificato
CLIENT_ID = "esp32-aula3"                 # CN del certificato = nome in Quasar

# ogni sensore pubblica su quasar/<nome>/<tipo_sensore>
TOPIC = "quasar/esp32-aula3/"

# risposte del broker al CONNECT (codici fissi del protocollo MQTT)
CONNACK = {
    4: "utente o password non validi",
    5: "non autorizzato: il dispositivo non esiste in Quasar o non ha il permesso",
}

# i sensori della scheda: tipi DHT11 e OBSTACLE in Horizon
dht11 = dht.DHT11(machine.Pin(4))
obstacle = machine.Pin(14, machine.Pin.IN)   # uscita OUT del modulo IR: 0 = ostacolo, 1 = libero


def fail(message):
    """Stampa il motivo e ferma lo script (MicroPython non stampa SystemExit)."""
    print("ERRORE:", message)
    raise SystemExit


# 1. Wi-Fi: serve solo per uscire su internet, il broker si raggiunge dalla tailnet
# Rete in modalità station, quindi si connette, non fa da access point
wlan = network.WLAN(network.STA_IF)
wlan.active(True)
# niente risparmio energetico
wlan.config(pm=wlan.PM_NONE)
if not wlan.isconnected():
    wlan.connect(WIFI_SSID, WIFI_PASS)
    for _ in range(30):
        if wlan.isconnected():
            break
        time.sleep(1)
if not wlan.isconnected():
    fail("Wi-Fi non raggiungibile: controlla nome e password")
print("Wi-Fi ok:", wlan.ifconfig()[0])

# l'ora serve a TLS per controllare la validità dei certificati
try:
    ntptime.settime()
except OSError:
    print("NTP non raggiungibile, uso l'ora data dal PC (rtc --set)")

# 2. Tailscale: la scheda entra nella tailnet con la auth key e apre il tunnel
# verso il broker. La policy della tailnet le lascia raggiungere solo il broker sulla porta 8883
try:
    auth_key = open("tailscale.key").read().strip()
except OSError:
    fail("manca tailscale.key: copia sulla scheda la auth key data da Quasar")
try:
    microlink.connect(auth_key, CLIENT_ID)
    print("Tailnet:", microlink.ip())
    microlink.tunnel(BROKER, 60)    # il relay può metterci qualche secondo a connettersi
except OSError as e:
    fail("Tailscale non connesso ({}): chiave scaduta o già usata?".format(e))
print("Tunnel verso il broker aperto")

# 3. MQTT con TLS reciproco: la scheda controlla il certificato del broker con ca.crt,
# il broker controlla quello della scheda e ne usa il CN come nome utente

# crea il contesto tls
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
# obbliga la scheda a controllare il certificato del broker
ctx.verify_mode = ssl.CERT_REQUIRED
# Carica il certificato della CA di Quasar
# con questo la scheda controlla che il certificato del broker sia firmato da quella CA.
ctx.load_verify_locations(cadata=open("ca.crt", "rb").read())
# durante l'handshake la scheda manda il suo certificato e
# con la chiave privata, firma un contributo dell'handshake per dimostrare di possederla
ctx.load_cert_chain(open(CLIENT_ID + ".crt", "rb").read(),
                    open(CLIENT_ID + ".key", "rb").read())

client = MQTTClient(CLIENT_ID, BROKER, port=8883, ssl=ctx)
try:
    client.connect()
except MQTTException as e:
    fail("Broker: " + CONNACK.get(e.args[0], "rifiuto codice {}".format(e.args[0])))
except OSError as e:
    if "SSL" in str(e):
        fail("TLS rifiutato ({}): certificato revocato o firmato da un'altra CA".format(e))
    fail("Broker non raggiungibile ({})".format(e))
print("Connesso al broker")

# 4. una lettura ogni 3 secondi finché la scheda resta accesa, un messaggio JSON per sensore
while True:
    dht11.measure()
    readings = {
        "dht11": {"temperature": dht11.temperature(), "humidity": dht11.humidity()},
        "obstacle": {"obstacle": obstacle.value() == 0},
    }
    for kind, data in readings.items():
        client.publish(TOPIC + kind, json.dumps(data))
        print("Inviato", kind, data)
    time.sleep(3)
