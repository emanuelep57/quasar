"""
Test dell'API di Quasar (quasar/api.py).
Le richieste vanno direttamente all'app Flask, senza Apache, uWSGI e keystonemiddleware.

Qui si testa il codice di api.py, con una CA di prova e SQLite al posto di MySQL.
"""

import unittest

from cryptography import x509
from keystoneauth1 import exceptions as ks_exc
from oslo_config import cfg
import sqlalchemy as sa

from quasar import api
from quasar.broker import BrokerError
from quasar import db
from quasar import policy
from quasar.tailscale import TailscaleError
from quasar.tests.test_ca import make_ca, make_csr

# uuid che il Placement finto da' a ogni dispositivo creato
DEVICE_ID = "11111111-2222-3333-4444-555555555555"
# password MQTT che il broker finto da' al proprietario di ogni dispositivo
OWNER_PASSWORD = "password-del-proprietario"
# password MQTT che il broker finto da' a ogni progetto che alloca
READER_PASSWORD = "password-del-progetto"
# uuid del consumer che il Placement finto da' a ogni allocazione
CONSUMER_ID = "66666666-7777-8888-9999-000000000000"
# auth key che il Tailscale finto da' a ogni dispositivo registrato
AUTH_KEY = "tskey-auth-di-prova"

# header di chi chiama. nel servizio vero li prendiamo tramite keystonemiddleware dal token:
# X-Project-Id = progetto del token, X-Roles = ruoli in quel progetto.
MEMBER = {"X-Project-Id": "progetto-demo", "X-Roles": "member,reader"}
# un utente di progetto-demo che puo' solo leggere
READER = {"X-Project-Id": "progetto-demo", "X-Roles": "reader"}
# un member di un altro progetto. X-User-Id = utente del token, serve
# a Placement per le allocazioni
ALTRO_MEMBER = {"X-Project-Id": "altro-progetto", "X-User-Id": "utente-altro",
                "X-Roles": "member,reader"}
# l'admin, nel suo progetto
ADMIN = {"X-Project-Id": "progetto-admin",
         "X-Roles": "admin,manager,member,reader"}


class FakePlacement:
    """Placement finto: si segna le chiamate e restituisce lo UUID, senza HTTP."""

    def __init__(self):
        # un elemento per ogni create_device ricevuta
        self.created = []
        # se True, create_device da' errore come Placement
        self.fail = False
        # un elemento per ogni delete_device ricevuta
        self.deleted = []
        # se True, il dispositivo e' in uso da un progetto e Placement non lo cancella
        self.allocated = False
        # un elemento per ogni allocate riuscita
        self.allocations = []
        # se True, i posti del dispositivo sono finiti e Placement risponde 409
        self.full = False
        # un elemento per ogni release ricevuta: l'uuid del consumer
        self.released = []
        # tipi di sensore di ogni provider, come i trait CUSTOM_SENSOR_ di Placement
        self.types = {}

    def create_device(self, name, sensor_types, location, capacity):
        """Come quello vero: crea il dispositivo e restituisce l'uuid del provider."""
        if self.fail:
            # lo stesso errore di keystoneauth1 quando Placement da' errore
            raise ks_exc.ClientException("placement non disponibile")
        self.created.append((name, sensor_types, location, capacity))
        return DEVICE_ID

    def get_types(self, device_id):
        """Come quello vero: i tipi di sensore del dispositivo, dai suoi trait."""
        if self.fail:
            raise ks_exc.ClientException("placement non disponibile")
        return self.types.get(device_id, [])

    def delete_device(self, device_id):
        """cancella il provider del dispositivo."""
        if self.allocated:
            # l'errore di keystoneauth1 quando Placement risponde 409
            raise ks_exc.Conflict("il provider ha allocazioni")
        self.deleted.append(device_id)

    def allocate(self, device_id, project_id, user_id):
        """Come quello vero: occupa un posto e restituisce l'uuid del consumer."""
        if self.fail:
            raise ks_exc.ClientException("placement non disponibile")
        if self.full:
            # Placement risponde 409 se non ci sono piu' posti liberi
            raise ks_exc.Conflict("posti finiti")
        self.allocations.append((device_id, project_id, user_id))
        return CONSUMER_ID

    def release(self, consumer_id):
        """Come quello vero: cancella l'allocazione del consumer."""
        if self.fail:
            raise ks_exc.ClientException("placement non disponibile")
        self.released.append(consumer_id)


class FakeBroker:
    """Broker finto: si segna le chiamate, senza mosquitto_ctrl."""

    def __init__(self):
        # un elemento per ogni create_device ricevuta
        self.created = []
        # un elemento per ogni delete_device ricevuta
        self.deleted = []
        # un elemento per ogni add_reader ricevuta
        self.readers = []
        # un elemento per ogni remove_reader ricevuta
        self.removed = []
        # un elemento per ogni revoke_certificate ricevuta: il seriale
        self.revoked = []
        # se True, il broker da' errore come quello vero
        self.fail = False

    def create_device(self, name, device_id):
        """Come quello vero: utenti e ruoli del dispositivo, restituisce la
        password del proprietario."""
        if self.fail:
            raise BrokerError("broker non disponibile")
        self.created.append((name, device_id))
        return OWNER_PASSWORD

    def delete_device(self, name, device_id):
        """Come quello vero: toglie utenti e ruoli del dispositivo."""
        self.deleted.append((name, device_id))

    def add_reader(self, name, consumer_id):
        """Come quello vero: utente che legge il dispositivo, restituisce la password."""
        if self.fail:
            raise BrokerError("broker non disponibile")
        self.readers.append((name, consumer_id))
        return READER_PASSWORD

    def remove_reader(self, consumer_id):
        """Come quello vero: cancella l'utente che leggeva."""
        if self.fail:
            raise BrokerError("broker non disponibile")
        self.removed.append(consumer_id)

    def revoke_certificate(self, serial):
        """Come quello vero: mette il seriale nella CRL."""
        self.revoked.append(serial)


class FakeTailscale:
    """Tailscale finto: si segna le chiamate, senza HTTP."""

    def __init__(self):
        # un elemento per ogni create_key ricevuta: il nome del dispositivo
        self.keys = []
        # un elemento per ogni delete_device ricevuta: il nome del dispositivo
        self.deleted = []
        # se True, create_key da' errore come l'API di Tailscale
        self.fail = False

    def create_key(self, name):
        """Come quello vero: restituisce la auth key con cui la scheda entra nella tailnet."""
        if self.fail:
            raise TailscaleError("tailscale non disponibile")
        self.keys.append(name)
        return AUTH_KEY

    def delete_device(self, name):
        """Come quello vero: toglie il dispositivo dalla tailnet."""
        self.deleted.append(name)


def device_body(name="esp32-aula3", cn="esp32-aula3"):
    """Corpo di una registrazione completa; name e CN della CSR si possono cambiare."""
    return {
        "name": name,
        # make_csr da' byte, .decode() li trasforma in testo per il JSON
        "csr": make_csr(cn).decode(),
        # la scheda ha due sensori: ognuno diventa un trait e un topic
        "types": ["dht11", "pir"],
        "location": "aula3",
        "capacity": 2,
    }


class ApiTest(unittest.TestCase):
    """Base dei test: prepara l'app con i pezzi di prova (niente test qui)."""

    # unittest lancia setUp prima di ogni test e poi tutte le funzioni test_...
    # assertEqual(a, b): il test fallisce se a e b sono diversi
    # assertIn(a, b) / assertNotIn(a, b): fallisce se a non e' / e' dentro b

    def setUp(self):
        """App con la CA di prova e il suo client di prova, nuovi per ogni test."""
        # CA di prova al posto di quella vera del plugin (vedi test_ca.py)
        self.ca_cert_pem, ca_key_pem = make_ca()
        # database SQLite in memoria al posto di MySQL, con la tabella devices
        # di db.py. sta solo nella RAM e sparisce alla fine del test
        self.engine = sa.create_engine("sqlite://")
        db.create_tables(self.engine)
        self.placement = FakePlacement()
        self.broker = FakeBroker()
        self.tailscale = FakeTailscale()
        # permessi: le regole vere di policy.py. oslo.policy vuole una
        # configurazione gia' letta, qui vuota (nessun file)
        conf = cfg.ConfigOpts()
        conf([], default_config_files=[])
        enforcer = policy.create_enforcer(conf)
        # la stessa app del servizio vero, ma con i pezzi di prova
        # (nel servizio vero glieli passa wsgi.py: MySQL, Placement e CA veri)
        app = api.create_app(self.engine, self.placement, self.broker,
                             self.tailscale, enforcer, self.ca_cert_pem, ca_key_pem)
        # client di prova di flask: manda le richieste direttamente all'app,
        # senza rete, Apache, uWSGI e keystonemiddleware
        self.client = app.test_client()

    def add_device(self, device_id, name, project_id, serial="1234"):
        """Mette un dispositivo direttamente nel database, senza passare dall'API."""
        with self.engine.begin() as conn:
            conn.execute(db.devices.insert().values(
                id=device_id, name=name, project_id=project_id, serial=serial))

    def device_rows(self):
        """Tutte le righe della tabella devices (SELECT * FROM devices)."""
        with self.engine.connect() as conn:
            return conn.execute(sa.select(db.devices)).all()

    def add_access(self, device_id, project_id, approved=False,
                   consumer_id=None):
        """Mette una richiesta di accesso direttamente nel database, senza l'API."""
        with self.engine.begin() as conn:
            conn.execute(db.access.insert().values(
                device_id=device_id, project_id=project_id, approved=approved,
                consumer_id=consumer_id))

    def access_rows(self):
        """Tutte le righe della tabella access (SELECT * FROM access)."""
        with self.engine.connect() as conn:
            return conn.execute(sa.select(db.access)).all()


class PostDevicesTest(ApiTest):
    """POST /v1/devices: registrazione di un dispositivo."""

    def test_registrazione_201(self):
        """Test che simula la registrazione di un dispositivo con successo: 201, certificato e CA."""
        # il progetto progetto-demo registra esp32-aula3 con un corpo completo
        # (device_body: nome e CN uguali, sensori dht11 e pir, posizione aula3, capacita' 2).
        # headers= aggiunge gli header alla richiesta: qui quelli di un member
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=MEMBER)
        # 201 = creato
        self.assertEqual(201, resp.status_code)

        # 1. Placement: il finto si e' segnato una sola chiamata a create_device,
        # con i dati presi dal corpo della richiesta
        self.assertEqual([("esp32-aula3", ["dht11", "pir"], "aula3", 2)],
                         self.placement.created)

        # 2. risposta: get_json() trasforma il corpo JSON in un dizionario
        data = resp.get_json()
        # l'id del dispositivo e' l'uuid del provider in Placement
        self.assertEqual(DEVICE_ID, data["id"])
        # il certificato del dispositivo arriva come testo PEM: .encode() lo
        # riporta in byte e load_pem_x509_certificate lo legge
        cert = x509.load_pem_x509_certificate(data["certificate"].encode())

        # 3. database: legge tutte le righe della tabella devices
        # (sa.select(db.devices) = SELECT * FROM devices).
        # deve esserci una sola riga: uuid dato dal Placement finto, nome,
        # progetto preso da X-Project-Id e seriale del certificato appena dato
        # (servira' per revocarlo alla cancellazione)
        with self.engine.connect() as conn:
            rows = conn.execute(sa.select(db.devices)).all()
        self.assertEqual([(DEVICE_ID, "esp32-aula3", "progetto-demo",
                           str(cert.serial_number))], rows)
        # controlla che sia firmato dalla CA di prova: se no da' errore
        cert.verify_directly_issued_by(
            x509.load_pem_x509_certificate(self.ca_cert_pem))
        # il certificato della CA deve essere proprio quello della CA di prova
        self.assertEqual(self.ca_cert_pem.decode(), data["ca_certificate"])

        # 4. broker: utenti e ruoli del dispositivo creati una volta, con nome e id
        self.assertEqual([("esp32-aula3", DEVICE_ID)], self.broker.created)
        # il proprietario riceve l'utente MQTT per leggere: nome = id del dispositivo
        self.assertEqual(DEVICE_ID, data["mqtt_username"])
        self.assertEqual(OWNER_PASSWORD, data["mqtt_password"])

        # 5. Tailscale: una auth key per esp32-aula3, data al proprietario
        # insieme ai certificati
        self.assertEqual(["esp32-aula3"], self.tailscale.keys)
        self.assertEqual(AUTH_KEY, data["tailscale_auth_key"])

    def test_csr_con_nome_diverso_400(self):
        """CSR con il CN di un altro dispositivo: 400 e nessun certificato."""
        # la CSR chiede esp32-aula3, il dispositivo viene registrato come pippo.
        # json= mette il dizionario nel corpo della richiesta come JSON
        resp = self.client.post("/v1/devices",
                                json=device_body(name="pippo", cn="esp32-aula3"),
                                headers=MEMBER)
        # 400 = richiesta sbagliata da parte di chi chiama
        self.assertEqual(400, resp.status_code)
        # il motivo e' il CN, non un campo sbagliato del corpo
        self.assertIn("CN", resp.get_json()["error"])
        # e in Placement non e' stato creato niente
        self.assertEqual([], self.placement.created)

    def test_campo_mancante_400(self):
        """Corpo senza capacity: 400 che dice quale campo manca."""
        body = device_body()
        # toglie il campo dal dizionario
        del body["capacity"]
        resp = self.client.post("/v1/devices", json=body, headers=MEMBER)
        self.assertEqual(400, resp.status_code)
        self.assertIn("capacity", resp.get_json()["error"])

    def test_senza_sensori_400(self):
        """Lista dei tipi vuota: una scheda senza sensori non si registra, 400."""
        body = device_body()
        body["types"] = []
        resp = self.client.post("/v1/devices", json=body, headers=MEMBER)
        self.assertEqual(400, resp.status_code)
        self.assertEqual([], self.placement.created)

    def test_nome_gia_usato_409(self):
        """Secondo dispositivo con un nome gia' registrato: 409 e nessun certificato."""
        # stesso progetto per tutte e due le richieste
        headers = MEMBER

        # 1. prima registrazione di esp32-aula3: va bene (201), quindi ora
        # esp32-aula3 e' nella tabella devices e il Placement finto ha una chiamata.
        self.client.post("/v1/devices", json=device_body(), headers=headers)

        # 2. seconda registrazione con lo stesso nome. device_body() crea una
        # CSR nuova, ma con lo stesso CN esp32-aula3: e' quella che va rifiutata
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=headers)

        # 409 = conflitto con una cosa che esiste gia'
        self.assertEqual(409, resp.status_code)
        # nel JSON di risposta non c'e' la chiave certificate: Quasar non ha
        # firmato
        self.assertNotIn("certificate", resp.get_json())
        # il Placement finto e' stato chiamato una sola volta, dalla prima
        # registrazione: la seconda si e' fermata prima di arrivare a Placement
        self.assertEqual(1, len(self.placement.created))
        # e prima di arrivare al broker
        self.assertEqual(1, len(self.broker.created))

    def test_placement_fallisce_502(self):
        """Placement da' errore: 502, nessun certificato e niente nel database."""
        # il Placement finto da' errore
        self.placement.fail = True
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=MEMBER)

        # 502 = errore di un servizio dietro Quasar (Placement)
        self.assertEqual(502, resp.status_code)
        # niente certificato
        self.assertNotIn("certificate", resp.get_json())
        # niente nel database
        with self.engine.connect() as conn:
            rows = conn.execute(sa.select(db.devices)).all()
        self.assertEqual([], rows)

    def test_broker_fallisce_502(self):
        """Il broker da' errore: 502 e il provider appena creato sparisce da Placement."""
        self.broker.fail = True
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=MEMBER)
        self.assertEqual(502, resp.status_code)
        self.assertNotIn("certificate", resp.get_json())
        # niente dispositivo a meta': via da Placement e niente nel database
        self.assertEqual([DEVICE_ID], self.placement.deleted)
        self.assertEqual([], self.device_rows())

    def test_tailscale_fallisce_502(self):
        """Tailscale non da' la auth key: 502 e nessun dispositivo creato."""
        self.tailscale.fail = True
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=MEMBER)
        self.assertEqual(502, resp.status_code)
        # la chiave si chiede prima di tutto il resto: niente da annullare
        self.assertEqual([], self.placement.created)
        self.assertEqual([], self.broker.created)
        self.assertEqual([], self.device_rows())

    def test_senza_member_403(self):
        """Chi puo' solo leggere non registra: 403 e niente creato."""
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers=READER)
        # 403 = sei autenticato ma non hai il permesso
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.created)
        self.assertEqual([], self.device_rows())


class GetDevicesTest(ApiTest):
    """GET /v1/devices: elenco dei dispositivi."""

    def setUp(self):
        """Due dispositivi: uno di progetto-demo e uno di altro-progetto."""
        # prima il setUp di ApiTest, che prepara l'app con SQLite in memoria
        super().setUp()
        # due righe scritte direttamente nella tabella devices di SQLite,
        # senza passare dall'API
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")
        self.add_device("id-altro", "esp32-aula5", "altro-progetto")
        # i tipi stanno in Placement, come trait dei provider
        self.placement.types = {"id-demo": ["dht11", "pir"], "id-altro": ["dht11"]}

    def test_elenco_di_tutti(self):
        """Ogni progetto vede tutti i dispositivi, con il progetto proprietario,
        cosi' sa a quali puo' chiedere l'accesso.
        """
        # simula la richiesta del client che chiede i dispositivi
        resp = self.client.get("/v1/devices", headers=READER)
        self.assertEqual(200, resp.status_code)

        # deve vedere anche il dispositivo di altro-progetto. nessuna
        # richiesta di accesso, quindi lo stato e' none per tutti e due
        # ogni dispositivo ha anche i tipi dei suoi sensori, letti da Placement
        dispositivi_attesi = [
            {"id": "id-demo", "name": "esp32-aula3",
             "project_id": "progetto-demo", "status": "none",
             "types": ["dht11", "pir"]},
            {"id": "id-altro", "name": "esp32-aula5",
             "project_id": "altro-progetto", "status": "none",
             "types": ["dht11"]},
        ]
        # get_json() trasforma il corpo JSON della risposta in un dizionario
        dispositivi_ricevuti = resp.get_json()["devices"]

        # assertCountEqual: stessi elementi, in qualsiasi ordine
        # (il database non garantisce l'ordine delle righe)
        self.assertCountEqual(dispositivi_attesi, dispositivi_ricevuti)

    def test_placement_fallisce_502(self):
        """Placement non risponde: i tipi non si possono leggere, 502."""
        self.placement.fail = True
        resp = self.client.get("/v1/devices", headers=READER)
        self.assertEqual(502, resp.status_code)

    def test_stato_del_progetto_che_chiama(self):
        """Ogni dispositivo ha lo stato del progetto che chiama, preso da access:
        none, requested, approved o in_use.
        """
        # tre dispositivi di altro-progetto, uno per ogni stato di progetto-demo
        self.add_device("id-richiesto", "esp32-aula6", "altro-progetto")
        self.add_access("id-richiesto", "progetto-demo")
        self.add_device("id-approvato", "esp32-aula7", "altro-progetto")
        self.add_access("id-approvato", "progetto-demo", approved=True)
        self.add_device("id-in-uso", "esp32-aula8", "altro-progetto")
        self.add_access("id-in-uso", "progetto-demo", approved=True,
                        consumer_id=CONSUMER_ID)
        # esp32-aula5 lo usa un altro progetto: per progetto-demo resta none
        self.add_access("id-altro", "terzo-progetto", approved=True,
                        consumer_id=CONSUMER_ID)

        resp = self.client.get("/v1/devices", headers=READER)
        self.assertEqual(200, resp.status_code)

        # nome -> stato, per confrontare solo lo stato
        stati = {d["name"]: d["status"] for d in resp.get_json()["devices"]}
        self.assertEqual({"esp32-aula3": "none",
                          "esp32-aula5": "none",
                          "esp32-aula6": "requested",
                          "esp32-aula7": "approved",
                          "esp32-aula8": "in_use"}, stati)

    def test_senza_ruoli_403(self):
        """Un token senza ruoli nel progetto non vede niente: 403."""
        resp = self.client.get("/v1/devices",
                               headers={"X-Project-Id": "progetto-demo",
                                        "X-Roles": ""})
        self.assertEqual(403, resp.status_code)


class DeleteDevicesTest(ApiTest):
    """DELETE /v1/devices/<id>: cancellazione di un dispositivo."""

    def setUp(self):
        """Un dispositivo di progetto-demo."""
        # prima il setUp di ApiTest, che prepara l'app
        super().setUp()
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")

    def test_proprietario_cancella_204(self):
        """Il proprietario cancella: 204, via da Placement e dal database."""
        resp = self.client.delete("/v1/devices/id-demo", headers=MEMBER)
        # 204 = fatto, risposta senza corpo
        self.assertEqual(204, resp.status_code)
        # il Placement finto ha ricevuto la cancellazione di id-demo
        self.assertEqual(["id-demo"], self.placement.deleted)
        self.assertEqual([], self.device_rows())
        # dal broker spariscono utenti e ruoli del dispositivo
        self.assertEqual([("esp32-aula3", "id-demo")], self.broker.deleted)
        # il certificato del dispositivo e' revocato: il seriale messo da add_device,
        # come numero (nel database e' testo)
        self.assertEqual([1234], self.broker.revoked)
        # la scheda esce dalla tailnet: non raggiunge piu' nemmeno il broker
        self.assertEqual(["esp32-aula3"], self.tailscale.deleted)

    def test_admin_di_altro_progetto_403(self):
        """L'admin del cloud non cancella i dispositivi degli altri progetti: 403."""
        # ADMIN ha admin nel suo progetto, progetto-admin, non in progetto-demo
        resp = self.client.delete("/v1/devices/id-demo", headers=ADMIN)
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.deleted)
        self.assertEqual(1, len(self.device_rows()))

    def test_altro_progetto_403(self):
        """Un member di un altro progetto non cancella: 403 e niente cambia."""
        resp = self.client.delete("/v1/devices/id-demo", headers=ALTRO_MEMBER)
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.deleted)
        self.assertEqual(1, len(self.device_rows()))

    def test_inesistente_404(self):
        """Id che non esiste: 404."""
        resp = self.client.delete("/v1/devices/non-esiste", headers=MEMBER)
        self.assertEqual(404, resp.status_code)

    def test_in_uso_409(self):
        """Dispositivo in uso da un progetto: Placement rifiuta, 409, la riga resta."""
        self.placement.allocated = True
        resp = self.client.delete("/v1/devices/id-demo", headers=MEMBER)
        self.assertEqual(409, resp.status_code)
        self.assertEqual(1, len(self.device_rows()))
        # nel broker non si tocca niente: chi lo usa continua a leggere
        self.assertEqual([], self.broker.deleted)
        # il certificato non e' revocato: il dispositivo continua a pubblicare
        self.assertEqual([], self.broker.revoked)
        # e resta nella tailnet
        self.assertEqual([], self.tailscale.deleted)

    def test_cancella_anche_gli_accessi(self):
        """Con il dispositivo spariscono anche le sue richieste di accesso."""
        # altro-progetto chiede l'accesso a id-demo, poi il proprietario lo cancella
        self.client.post("/v1/devices/id-demo/access", headers=ALTRO_MEMBER)
        resp = self.client.delete("/v1/devices/id-demo", headers=MEMBER)
        self.assertEqual(204, resp.status_code)
        # nessuna riga di access rimasta a puntare a un dispositivo che non c'e' piu'
        self.assertEqual([], self.access_rows())


class AccessRequestTest(ApiTest):
    """POST /v1/devices/<id>/access: un progetto chiede di usare un dispositivo."""

    def setUp(self):
        """Un dispositivo di progetto-demo."""
        super().setUp()
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")

    def test_richiesta_201(self):
        """Un member di un altro progetto chiede l'accesso: 201 e riga non ancora approvata."""
        # niente corpo: il dispositivo e' nell'indirizzo, il progetto nel token
        resp = self.client.post("/v1/devices/id-demo/access",
                                headers=ALTRO_MEMBER)
        self.assertEqual(201, resp.status_code)
        # una riga: dispositivo, progetto che chiede, in attesa del proprietario
        self.assertEqual([("id-demo", "altro-progetto", False, None)],
                         self.access_rows())

    def test_richiesta_doppia_409(self):
        """Lo stesso progetto chiede due volte: 409 e resta una sola riga."""
        self.client.post("/v1/devices/id-demo/access", headers=ALTRO_MEMBER)
        resp = self.client.post("/v1/devices/id-demo/access",
                                headers=ALTRO_MEMBER)
        self.assertEqual(409, resp.status_code)
        self.assertEqual(1, len(self.access_rows()))

    def test_dispositivo_inesistente_404(self):
        """Accesso a un dispositivo che non esiste: 404 e nessuna riga."""
        resp = self.client.post("/v1/devices/non-esiste/access",
                                headers=ALTRO_MEMBER)
        self.assertEqual(404, resp.status_code)
        self.assertEqual([], self.access_rows())

    def test_senza_member_403(self):
        """Chi puo' solo leggere non chiede l'accesso: 403 e nessuna riga."""
        resp = self.client.post("/v1/devices/id-demo/access",
                                headers={"X-Project-Id": "altro-progetto",
                                         "X-Roles": "reader"})
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.access_rows())


class AccessManageTest(ApiTest):
    """GET /v1/devices/<id>/access, PUT e DELETE /v1/devices/<id>/access/<progetto>:
    il proprietario vede le richieste, le approva o le rifiuta."""

    def setUp(self):
        """Un dispositivo di progetto-demo e una richiesta di altro-progetto."""
        super().setUp()
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")
        self.add_access("id-demo", "altro-progetto")

    def test_proprietario_vede_le_richieste(self):
        """Il proprietario vede chi ha chiesto l'accesso e se e' approvato."""
        resp = self.client.get("/v1/devices/id-demo/access", headers=MEMBER)
        self.assertEqual(200, resp.status_code)
        self.assertEqual([{"project_id": "altro-progetto", "approved": False}],
                         resp.get_json()["access"])

    def test_altro_progetto_non_vede_403(self):
        """Chi non e' del progetto proprietario non vede le richieste: 403."""
        resp = self.client.get("/v1/devices/id-demo/access",
                               headers=ALTRO_MEMBER)
        self.assertEqual(403, resp.status_code)

    def test_proprietario_approva_200(self):
        """Il proprietario approva: 200 e la riga diventa approvata."""
        # il progetto da approvare e' nell'indirizzo, dopo /access/
        resp = self.client.put("/v1/devices/id-demo/access/altro-progetto",
                               headers=MEMBER)
        self.assertEqual(200, resp.status_code)
        self.assertEqual([("id-demo", "altro-progetto", True, None)],
                         self.access_rows())

    def test_richiedente_non_si_approva_403(self):
        """Il progetto che ha chiesto non puo' approvarsi da solo: 403."""
        resp = self.client.put("/v1/devices/id-demo/access/altro-progetto",
                               headers=ALTRO_MEMBER)
        self.assertEqual(403, resp.status_code)
        # la richiesta resta in attesa
        self.assertEqual([("id-demo", "altro-progetto", False, None)],
                         self.access_rows())

    def test_richiesta_inesistente_404(self):
        """Approvare un progetto che non ha chiesto l'accesso: 404, niente creato."""
        resp = self.client.put("/v1/devices/id-demo/access/terzo-progetto",
                               headers=MEMBER)
        self.assertEqual(404, resp.status_code)
        self.assertEqual(1, len(self.access_rows()))

    def test_proprietario_rifiuta_204(self):
        """Il proprietario rifiuta: 204 e la riga sparisce."""
        resp = self.client.delete("/v1/devices/id-demo/access/altro-progetto",
                                  headers=MEMBER)
        self.assertEqual(204, resp.status_code)
        self.assertEqual([], self.access_rows())
        # il progetto non stava usando il dispositivo: niente da rilasciare
        self.assertEqual([], self.placement.released)

    def test_richiedente_non_cancella_403(self):
        """Il progetto che ha chiesto non puo' cancellare la riga: 403, resta."""
        resp = self.client.delete("/v1/devices/id-demo/access/altro-progetto",
                                  headers=ALTRO_MEMBER)
        self.assertEqual(403, resp.status_code)
        self.assertEqual(1, len(self.access_rows()))

    def test_toglie_accesso_in_uso_rilascia(self):
        """Il proprietario toglie l'accesso a chi sta usando il dispositivo:
        204, l'allocazione viene rilasciata in Placement e la riga sparisce."""
        # cambia la riga del setUp: altro-progetto approvato e in uso
        with self.engine.begin() as conn:
            conn.execute(db.access.update().values(approved=True,
                                                   consumer_id=CONSUMER_ID))
        resp = self.client.delete("/v1/devices/id-demo/access/altro-progetto",
                                  headers=MEMBER)
        self.assertEqual(204, resp.status_code)
        self.assertEqual([CONSUMER_ID], self.placement.released)
        # nel broker l'utente che leggeva e' stato cancellato
        self.assertEqual([CONSUMER_ID], self.broker.removed)
        self.assertEqual([], self.access_rows())

    def test_toglie_accesso_placement_fallisce_502(self):
        """Placement da' errore nel rilascio: 502 e la riga resta, si puo' riprovare."""
        with self.engine.begin() as conn:
            conn.execute(db.access.update().values(approved=True,
                                                   consumer_id=CONSUMER_ID))
        self.placement.fail = True
        resp = self.client.delete("/v1/devices/id-demo/access/altro-progetto",
                                  headers=MEMBER)
        self.assertEqual(502, resp.status_code)
        self.assertEqual([("id-demo", "altro-progetto", True, CONSUMER_ID)],
                         self.access_rows())

    def test_rifiuto_inesistente_404(self):
        """Rifiutare un progetto che non ha chiesto l'accesso: 404."""
        resp = self.client.delete("/v1/devices/id-demo/access/terzo-progetto",
                                  headers=MEMBER)
        self.assertEqual(404, resp.status_code)
        self.assertEqual(1, len(self.access_rows()))


class AllocationTest(ApiTest):
    """POST /v1/devices/<id>/allocation: un progetto con l'accesso approvato
    usa il dispositivo, cioe' occupa un posto in Placement."""

    def setUp(self):
        """Un dispositivo di progetto-demo."""
        super().setUp()
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")

    def test_accesso_approvato_201(self):
        """Accesso approvato: 201, allocazione in Placement e consumer salvato."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(201, resp.status_code)
        # Placement ha ricevuto dispositivo, progetto e utente del token
        self.assertEqual([("id-demo", "altro-progetto", "utente-altro")],
                         self.placement.allocations)
        # l'uuid del consumer e' salvato nella riga: ora il dispositivo e' in uso
        self.assertEqual([("id-demo", "altro-progetto", True, CONSUMER_ID)],
                         self.access_rows())
        # nel broker c'e' l'utente che legge esp32-aula3, con nome = consumer
        self.assertEqual([("esp32-aula3", CONSUMER_ID)], self.broker.readers)
        # il progetto riceve utente e password MQTT per leggere
        data = resp.get_json()
        self.assertEqual(CONSUMER_ID, data["mqtt_username"])
        self.assertEqual(READER_PASSWORD, data["mqtt_password"])
        # e il certificato della CA, per verificare il broker sulla 8884
        self.assertEqual(self.ca_cert_pem.decode(), data["ca_certificate"])

    def test_accesso_in_attesa_403(self):
        """Richiesta non ancora approvata: 403 e Placement non viene chiamato."""
        self.add_access("id-demo", "altro-progetto")
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.allocations)

    def test_senza_member_403(self):
        """Chi puo' solo leggere non usa il dispositivo, anche con l'accesso: 403."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers={"X-Project-Id": "altro-progetto",
                                         "X-User-Id": "utente-altro",
                                         "X-Roles": "reader"})
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.allocations)

    def test_gia_in_uso_409(self):
        """Il progetto sta gia' usando il dispositivo: 409 senza chiamare Placement."""
        self.add_access("id-demo", "altro-progetto", approved=True,
                        consumer_id=CONSUMER_ID)
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(409, resp.status_code)
        self.assertEqual([], self.placement.allocations)

    def test_posti_finiti_409(self):
        """Placement non ha piu' posti: 409 e la riga resta senza consumer."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        self.placement.full = True
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(409, resp.status_code)
        self.assertEqual([("id-demo", "altro-progetto", True, None)],
                         self.access_rows())

    def test_broker_fallisce_502(self):
        """Il broker da' errore: 502, posto liberato in Placement, riga senza consumer."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        self.broker.fail = True
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(502, resp.status_code)
        # il posto appena occupato in Placement viene liberato
        self.assertEqual([CONSUMER_ID], self.placement.released)
        self.assertEqual([("id-demo", "altro-progetto", True, None)],
                         self.access_rows())

    def test_placement_fallisce_502(self):
        """Placement da' errore: 502 e la riga resta senza consumer."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        self.placement.fail = True
        resp = self.client.post("/v1/devices/id-demo/allocation",
                                headers=ALTRO_MEMBER)
        self.assertEqual(502, resp.status_code)
        self.assertEqual([("id-demo", "altro-progetto", True, None)],
                         self.access_rows())


class ReleaseTest(ApiTest):
    """DELETE /v1/devices/<id>/allocation: il progetto smette di usare il
    dispositivo e il posto torna libero in Placement."""

    def setUp(self):
        """Un dispositivo di progetto-demo."""
        super().setUp()
        self.add_device("id-demo", "esp32-aula3", "progetto-demo")

    def test_rilascio_204(self):
        """Il progetto rilascia: 204, allocazione cancellata, consumer tolto."""
        self.add_access("id-demo", "altro-progetto", approved=True,
                        consumer_id=CONSUMER_ID)
        resp = self.client.delete("/v1/devices/id-demo/allocation",
                                  headers=ALTRO_MEMBER)
        self.assertEqual(204, resp.status_code)
        # Placement ha ricevuto il consumer da cancellare
        self.assertEqual([CONSUMER_ID], self.placement.released)
        # nel broker l'utente che leggeva e' stato cancellato
        self.assertEqual([CONSUMER_ID], self.broker.removed)
        # l'accesso resta, ma il dispositivo non e' piu' in uso
        self.assertEqual([("id-demo", "altro-progetto", True, None)],
                         self.access_rows())

    def test_non_in_uso_404(self):
        """Il progetto non sta usando il dispositivo: 404 senza chiamare Placement."""
        self.add_access("id-demo", "altro-progetto", approved=True)
        resp = self.client.delete("/v1/devices/id-demo/allocation",
                                  headers=ALTRO_MEMBER)
        self.assertEqual(404, resp.status_code)
        self.assertEqual([], self.placement.released)

    def test_placement_fallisce_502(self):
        """Placement da' errore: 502 e il consumer resta, cosi' si puo' riprovare."""
        self.add_access("id-demo", "altro-progetto", approved=True,
                        consumer_id=CONSUMER_ID)
        self.placement.fail = True
        resp = self.client.delete("/v1/devices/id-demo/allocation",
                                  headers=ALTRO_MEMBER)
        self.assertEqual(502, resp.status_code)
        self.assertEqual([("id-demo", "altro-progetto", True, CONSUMER_ID)],
                         self.access_rows())

    def test_broker_fallisce_502(self):
        """Il broker da' errore nel rilascio: 502 e non cambia niente, si puo' riprovare."""
        self.add_access("id-demo", "altro-progetto", approved=True,
                        consumer_id=CONSUMER_ID)
        self.broker.fail = True
        resp = self.client.delete("/v1/devices/id-demo/allocation",
                                  headers=ALTRO_MEMBER)
        self.assertEqual(502, resp.status_code)
        # Placement non viene toccato: il posto resta occupato
        self.assertEqual([], self.placement.released)
        self.assertEqual([("id-demo", "altro-progetto", True, CONSUMER_ID)],
                         self.access_rows())

    def test_senza_member_403(self):
        """Chi puo' solo leggere non rilascia: 403 e il consumer resta."""
        self.add_access("id-demo", "altro-progetto", approved=True,
                        consumer_id=CONSUMER_ID)
        resp = self.client.delete("/v1/devices/id-demo/allocation",
                                  headers={"X-Project-Id": "altro-progetto",
                                           "X-User-Id": "utente-altro",
                                           "X-Roles": "reader"})
        self.assertEqual(403, resp.status_code)
        self.assertEqual([], self.placement.released)
