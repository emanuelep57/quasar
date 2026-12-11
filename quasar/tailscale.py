"""
Chiamate di Quasar a Tailscale: la scheda entra nella tailnet con una auth key data da Quasar.

I dispositivi raggiungono il broker attraverso la tailnet di openstack, quindi
il broker non e' esposto su Internet. Quasar da' a ogni dispositivo registrato una auth key
con il tag dei sensori; le regole della tailnet fanno raggiungere a quel tag solo il broker.
"""

import requests

# indirizzo base dell'API.
API = "https://api.tailscale.com/api/v2"

# una chiave non usata scade dopo un'ora
KEY_EXPIRY_SECONDS = 3600


class TailscaleError(Exception):
    """
    Tailscale non si raggiunge o ha rifiutato la richiesta.
    api.py lo intercetta con except TailscaleError e risponde 502
    """


class Tailscale:
    """Client Tailscale, usato da quasar-api"""

    def __init__(self, api_key: str, tag: str):
        # api_key: token dell'API, da [tailscale] in quasar.conf
        # tag: il tag dei sensori, es. tag:quasar-sensor
        self.tag = tag
        # la Session tiene gli header comuni a tutte le richieste:
        # il token va nell'header Authorization, come chiede l'API di Tailscale
        self.session = requests.Session()
        self.session.headers["Authorization"] = "Bearer " + api_key

    def _call(self, method: str, path: str, **kwargs) -> requests.Response:
        """Manda una richiesta all'API; TailscaleError se non risponde o da' errore.

        method: "GET", "POST" o "DELETE"
        path: il percorso dopo /api/v2, es. "/tailnet/-/keys"
        kwargs: il resto della richiesta, es. json= per il corpo
        """
        try:
            # timeout: dopo 10 secondi senza risposta rinuncia.
            resp = self.session.request(method, API + path, timeout=10, **kwargs)
            # raise_for_status: da' errore se la risposta e' 4xx o 5xx
            resp.raise_for_status()
        except requests.RequestException as e:
            # RequestException copre sia il caso in cui Tailscale non si raggiunge
            # sia le risposte di errore
            raise TailscaleError(str(e))
        return resp

    def create_key(self, name: str) -> str:
        """Crea la auth key con cui il dispositivo entra nella tailnet; la restituisce.

        name: nome del dispositivo, es. esp32-aula3
        """
        body = {
            "capabilities": {"devices": {"create": {
                # monouso: dopo la prima registrazione non vale piu'
                "reusable": False,
                # il nodo resta anche quando la scheda e' spenta
                "ephemeral": False,
                # entra senza approvazione manuale dall'admin console
                "preauthorized": True,
                # il tag decide, con le regole della tailnet, cosa puo' raggiungere
                "tags": [self.tag],
            }}},
            "expirySeconds": KEY_EXPIRY_SECONDS,
            # come si vede la chiave nell'admin console
            "description": "quasar " + name[:40],
        }
        # la risposta e' es. {"id": "k123...", "key": "tskey-auth-...", ...}
        return self._call("POST", "/tailnet/-/keys", json=body).json()["key"]

    def delete_device(self, name: str):
        """Toglie dalla tailnet i nodi del dispositivo.

        La scheda si registra con hostname = nome del dispositivo.

        name: nome del dispositivo, es. esp32-aula3
        """
        # tutti i nodi della tailnet: [{"id": ..., "hostname": ..., "tags": [...]}, ...]
        devices = self._call("GET", "/tailnet/-/devices").json()["devices"]
        for device in devices:
            # .get: i nodi senza tag non hanno il campo "tags"
            if device["hostname"] == name and self.tag in device.get("tags", []):
                self._call("DELETE", "/device/" + device["id"])
