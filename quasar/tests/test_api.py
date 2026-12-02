"""
Test dell'API di Quasar (quasar/api.py).
Le richieste vanno direttamente all'app Flask, senza Apache, uWSGI e keystonemiddleware.

Gira il codice vero di api.py, con una CA di prova e SQLite al posto di MySQL.
E' finto solo Placement (FakePlacement): placement.py si prova a mano
contro il Placement vero.
"""

import unittest

from cryptography import x509
from keystoneauth1 import exceptions as ks_exc
import sqlalchemy as sa

from quasar import api
from quasar import db
from quasar.tests.test_ca import make_ca, make_csr

# uuid che il Placement finto da' a ogni dispositivo creato
DEVICE_ID = "11111111-2222-3333-4444-555555555555"


class FakePlacement:
    """Placement finto: si segna le chiamate e restituisce lo UUID, senza HTTP."""

    def __init__(self):
        # un elemento per ogni create_device ricevuta
        self.created = []
        # se True, create_device da' errore come Placement
        self.fail = False

    def create_device(self, name, sensor_type, location, capacity):
        """Come quello vero: crea il dispositivo e restituisce l'uuid del provider."""
        if self.fail:
            # lo stesso errore di keystoneauth1 quando Placement da' errore
            raise ks_exc.ClientException("placement non disponibile")
        self.created.append((name, sensor_type, location, capacity))
        return DEVICE_ID


def device_body(name="esp32-aula3", cn="esp32-aula3"):
    """Corpo di una registrazione completa; name e CN della CSR si possono cambiare."""
    return {
        "name": name,
        # make_csr da' byte, .decode() li trasforma in testo per il JSON
        "csr": make_csr(cn).decode(),
        "type": "dht11",
        "location": "aula3",
        "capacity": 2,
    }


class PostDevicesTest(unittest.TestCase):
    """POST /v1/devices: registrazione di un dispositivo."""

    def setUp(self):
        """App con la CA di prova e il suo client di prova, nuovi per ogni test."""
        # CA di prova al posto di quella vera del plugin (vedi test_ca.py)
        self.ca_cert_pem, ca_key_pem = make_ca()
        # database SQLite in memoria al posto di MySQL, con la tabella devices
        self.engine = sa.create_engine("sqlite://")
        db.create_tables(self.engine)
        self.placement = FakePlacement()
        # la stessa app del servizio vero, ma con i pezzi di prova
        app = api.create_app(self.engine, self.placement,
                             self.ca_cert_pem, ca_key_pem)
        # restituisce un client di prova fornito da flask
        self.client = app.test_client()

    def test_registrazione_201(self):
        """Test che simula la registrazione di un dispositivo con successo: 201, certificato e CA."""
        # il progetto progetto-demo registra esp32-aula3 con un corpo completo
        # (device_body: nome e CN uguali, tipo dht11, posizione aula3, capacita' 2).
        # headers= aggiunge un header alla richiesta: X-Project-Id nel servizio vero
        # lo mette keystonemiddleware dal token, qui lo mettiamo noi
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers={"X-Project-Id": "progetto-demo"})
        # 201 = creato
        self.assertEqual(201, resp.status_code)

        # 1. Placement: il finto si e' segnato una sola chiamata a create_device,
        # con i dati presi dal corpo della richiesta
        self.assertEqual([("esp32-aula3", "dht11", "aula3", 2)],
                         self.placement.created)

        # 2. database: legge tutte le righe della tabella devices
        # (sa.select(db.devices) = SELECT * FROM devices).
        # deve esserci una sola riga: uuid dato dal Placement finto, nome,
        # e il progetto preso da X-Project-Id
        with self.engine.connect() as conn:
            rows = conn.execute(sa.select(db.devices)).all()
        self.assertEqual([(DEVICE_ID, "esp32-aula3", "progetto-demo")], rows)

        # 3. risposta: get_json() trasforma il corpo JSON in un dizionario
        data = resp.get_json()
        # l'id del dispositivo e' l'uuid del provider in Placement
        self.assertEqual(DEVICE_ID, data["id"])
        # il certificato del dispositivo arriva come testo PEM: .encode() lo
        # riporta in byte e load_pem_x509_certificate lo legge
        cert = x509.load_pem_x509_certificate(data["certificate"].encode())
        # controlla che sia firmato dalla CA di prova: se no da' errore
        cert.verify_directly_issued_by(
            x509.load_pem_x509_certificate(self.ca_cert_pem))
        # il certificato della CA deve essere proprio quello della CA di prova
        self.assertEqual(self.ca_cert_pem.decode(), data["ca_certificate"])

    def test_csr_con_nome_diverso_400(self):
        """CSR con il CN di un altro dispositivo: 400 e nessun certificato."""
        # la CSR chiede esp32-aula3, il dispositivo viene registrato come pippo.
        # json= mette il dizionario nel corpo della richiesta come JSON
        resp = self.client.post("/v1/devices",
                                json=device_body(name="pippo", cn="esp32-aula3"))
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
        resp = self.client.post("/v1/devices", json=body)
        self.assertEqual(400, resp.status_code)
        self.assertIn("capacity", resp.get_json()["error"])

    def test_nome_gia_usato_409(self):
        """Secondo dispositivo con un nome gia' registrato: 409 e nessun certificato."""
        # stesso progetto per tutte e due le richieste
        headers = {"X-Project-Id": "progetto-demo"}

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

    def test_placement_fallisce_502(self):
        """Placement da' errore: 502, nessun certificato e niente nel database."""
        # il Placement finto da' errore
        self.placement.fail = True
        resp = self.client.post("/v1/devices", json=device_body(),
                                headers={"X-Project-Id": "progetto-demo"})

        # 502 = errore di un servizio dietro Quasar (Placement)
        self.assertEqual(502, resp.status_code)
        # niente certificato
        self.assertNotIn("certificate", resp.get_json())
        # niente nel database
        with self.engine.connect() as conn:
            rows = conn.execute(sa.select(db.devices)).all()
        self.assertEqual([], rows)
