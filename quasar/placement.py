"""
Chiamate di Quasar a Placement: crea e cancella i dispositivi, li fa usare ai progetti.

Gli indirizzi (/resource_providers) sono quelli dell'API di Placement
"""

import uuid

# errori di keystoneauth1, la libreria con cui parliamo con Placement
from keystoneauth1 import exceptions as ks_exc
# l'oggetto che manda le richieste a Placement, lo crea wsgi.py
from keystoneauth1.adapter import Adapter

# versione dell'API di Placement
MICROVERSION = "latest"

# la resource class dei dispositivi: indica il tipo di risorsa, es. MEMORY_MB per la ram
# (la quantita', es. 4096, sta nell'inventario). qui e' un posto per un progetto sul dispositivo
SLOT = "CUSTOM_SENSOR_SLOT"

# tipo dei nostri consumer
CONSUMER_TYPE = "QUASAR"


class Placement:
    """Placement vero, usato da quasar-api (nei test c'e' FakePlacement)."""

    def __init__(self, adapter: Adapter):
        # adapter: oggetto di keystoneauth1 che manda le richieste HTTP a Placement.
        # ci mette da solo il token dell'utente quasar e conosce l'indirizzo di Placement
        self.adapter = adapter
        # la versione dell'API va in tutte le richieste fatte con questo adapter
        self.adapter.default_microversion = MICROVERSION


    def create_device(self, name: str, sensor_types: list, location: str,
                      capacity: int) -> str:
        """
        Crea il provider del dispositivo con inventario e trait; restituisce l'uuid.

        name: nome del dispositivo, es. esp32-aula3
        sensor_types: tipi dei sensori della scheda, es. ["dht11", "pir"]
        location: posizione, es. aula3
        capacity: quanti progetti possono usarlo insieme
        """

        # 1. crea il provider con il nome del dispositivo
        # .json() trasforma la risposta in un dizionario, es.
        # {"uuid": "9fcf...", "name": "esp32-aula3", "generation": 0, ...}
        provider = self.adapter.post("/resource_providers",
                                     json={"name": name}).json()
        # indirizzo del provider appena creato
        provider_url = "/resource_providers/" + provider["uuid"]

        # se un passo da qui in poi fallisce, il provider resterebbe in Placement
        # eventualmente senza trait e senza riga nel database di quasar, quindi lo cancelliamo.
        # ks_exc.ClientException e' l'errore di keystoneauth1 quando Placement
        # risponde con un errore
        try:
            # 2. crea la resource class CUSTOM_SENSOR_SLOT, se c'e' gia' non fa niente
            self.adapter.put("/resource_classes/" + SLOT)

            # 3. inventario: il provider ha capacity posti di CUSTOM_SENSOR_SLOT
            # e' una modifica del provider, quindi va mandata la sua generation.
            # la generation e' un numero che cambia a ogni modifica del provider. 
            # se non e' quello attuale Placement rifiuta, 
            # perche' qualcun altro l'ha modificato nel frattempo.
            # la risposta contiene la generation nuova.
            inventory = self.adapter.put(provider_url + "/inventories", json={
                "resource_provider_generation": provider["generation"],
                "inventories": {SLOT: {"total": capacity}},
            }).json()

            # 4. salva i trait: tipi e posizione come etichette, es. dht11, pir e aula3.
            # in modo che con la GET /resource_providers si trovano
            # tutti i sensori installati sulla scheda. i trait vogliono solo maiuscole quindi uso .upper()
            traits = ["CUSTOM_SENSOR_" + t.upper() for t in sensor_types]
            traits.append("CUSTOM_LOCATION_" + location.upper())
            # crea i trait in Placement, se ci sono gia' non fa niente
            for trait in traits:
                self.adapter.put("/traits/" + trait)
            # attacca i trait al provider
            self.adapter.put(provider_url + "/traits", json={
                "resource_provider_generation": inventory["resource_provider_generation"],
                "traits": traits,
            })
        except ks_exc.ClientException:
            # elimina il resource provider
            self.adapter.delete(provider_url)
            # raise rilancia l'errore, lo gestisce api.py
            raise

        # l'uuid del provider e' anche l'id del dispositivo in Quasar
        return provider["uuid"]

    def get_types(self, device_id: str) -> list:
        """Tipi dei sensori del dispositivo, letti dai suoi trait; es. ["dht11", "pir"].

        device_id: id del dispositivo, cioe' l'uuid del suo provider
        """
        # la risposta e' es. {"traits": ["CUSTOM_SENSOR_DHT11", "CUSTOM_LOCATION_AULA3"], ...}
        traits = self.adapter.get("/resource_providers/" + device_id +
                                  "/traits").json()["traits"]
        prefix = "CUSTOM_SENSOR_"
        # tiene solo i trait dei sensori e toglie il prefisso: CUSTOM_SENSOR_PIR -> pir
        return sorted(t[len(prefix):].lower() for t in traits if t.startswith(prefix))

    def delete_device(self, device_id: str):
        """Cancella il provider del dispositivo da Placement.

        device_id: id del dispositivo, cioe' l'uuid del suo provider
        """
        # se il dispositivo
        # e' in uso da qualche progetto Placement risponde 409 (ks_exc.Conflict)
        # e non lo cancella
        self.adapter.delete("/resource_providers/" + device_id)

    def allocate(self, device_id: str, project_id: str, user_id: str) -> str:
        """Occupa un posto CUSTOM_SENSOR_SLOT del dispositivo; restituisce l'uuid del consumer.

        device_id: id del dispositivo, cioe' l'uuid del suo provider
        project_id e user_id: progetto e utente del token di chi usa il dispositivo
        """
        # il consumer e' chi usa le risorse: qui il progetto che usa il dispositivo.
        consumer_id = str(uuid.uuid4())
        # PUT /allocations/<consumer>: "questo consumer usa 1 SLOT di questo provider".
        # se i posti occupati superano la capacity Placement risponde 409
        # e non scrive niente
        self.adapter.put("/allocations/" + consumer_id, json={
            "allocations": {device_id: {"resources": {SLOT: 1}}},
            "project_id": project_id,
            "user_id": user_id,
            # None = consumer nuovo
            "consumer_generation": None,
            "consumer_type": CONSUMER_TYPE,
        })
        return consumer_id

    def release(self, consumer_id: str):
        """Cancella l'allocazione del consumer: il posto torna libero.

        consumer_id: uuid del consumer, salvato da Quasar in access.consumer_id
        """
        # DELETE /allocations/<consumer>: toglie tutto quello che il consumer usa
        self.adapter.delete("/allocations/" + consumer_id)
