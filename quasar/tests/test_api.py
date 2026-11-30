"""
Test dell'API di Quasar (quasar/api.py).
Le richieste vanno direttamente all'app Flask, senza Apache, uWSGI e keystonemiddleware.
"""

import unittest

from quasar import api
from quasar.tests.test_ca import make_ca, make_csr


class PostDevicesTest(unittest.TestCase):
    """POST /v1/devices: registrazione di un dispositivo."""

    def setUp(self):
        """App con la CA di prova e il suo client di prova, nuovi per ogni test."""
        # CA di prova al posto di quella vera del plugin (vedi test_ca.py)
        ca_cert_pem, ca_key_pem = make_ca()
        # la stessa app del servizio vero, ma con la CA di prova
        app = api.create_app(ca_cert_pem, ca_key_pem)
        # restituisce un client di prova fornito da flask
        self.client = app.test_client()

    def test_csr_con_nome_diverso_400(self):
        """CSR con il CN di un altro dispositivo: 400 e nessun certificato."""
        # la CSR chiede esp32-aula3, il dispositivo viene registrato come pippo.
        # json= mette il dizionario nel corpo della richiesta come JSON;
        # make_csr da' byte, .decode() li trasforma in testo per il JSON
        resp = self.client.post("/v1/devices", json={
            "name": "pippo",
            "csr": make_csr("esp32-aula3").decode(),
        })
        # 400 = richiesta sbagliata da parte di chi chiama
        self.assertEqual(400, resp.status_code)
