"""
Quasar - API REST del servizio quasar-api
"""

# x509: per leggere il seriale del certificato appena firmato
from cryptography import x509
import flask
import jsonschema
# errori di keystoneauth1, la libreria per interfacciarsi con Placement
from keystoneauth1 import exceptions as ks_exc
# libreria dei permessi
from oslo_policy import policy
import sqlalchemy as sa

from quasar import ca
from quasar import db
from quasar.broker import Broker, BrokerError
from quasar.placement import Placement
from quasar.tailscale import Tailscale, TailscaleError

# come deve essere fatto il JSON di POST /v1/devices.
# additionalProperties    False = campi diversi da questi vengono rifiutati
DEVICE_SCHEMA = {
    "type": "object",
    "properties": {
        # nome del provider in Placement e CN del certificato
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        # la CSR in PEM, come testo
        "csr": {"type": "string"},
        # tipi dei sensori della scheda, es. ["dht11", "pir"]: almeno uno, senza doppioni.
        # solo lettere, cifre e _: diventano trait di Placement (CUSTOM_SENSOR_DHT11)
        # e ognuno pubblica sul suo topic, es. quasar/esp32-aula3/pir
        "types": {"type": "array", "minItems": 1, "uniqueItems": True,
                  "items": {"type": "string", "pattern": "^[A-Za-z0-9_]+$"}},
        # posizione, es. "aula3": diventa il trait CUSTOM_LOCATION_AULA3
        "location": {"type": "string", "pattern": "^[A-Za-z0-9_]+$"},
        # quanti progetti possono usare il dispositivo insieme
        "capacity": {"type": "integer", "minimum": 1},
    },
    "required": ["name", "csr", "types", "location", "capacity"],
    "additionalProperties": False,
}


def status(access_row) -> str:
    """Stato di un progetto su un dispositivo, dalla sua riga di access.

    none = nessuna richiesta, requested = in attesa del proprietario,
    approved = puo' allocare, in_use = ha un'allocazione in Placement
    """
    if access_row is None:
        return "none"
    # consumer_id prima di approved: chi alloca e' sempre anche approvato
    if access_row.consumer_id:
        return "in_use"
    if access_row.approved:
        return "approved"
    return "requested"


def create_app(engine: sa.Engine, placement: Placement, broker: Broker,
               tailscale: Tailscale, enforcer: policy.Enforcer,
               ca_cert_pem: bytes, ca_key_pem: bytes) -> flask.Flask:
    """Costruisce e restituisce l'applicazione Flask.

    engine: il database
    placement: l'oggetto che crea e cancella i dispositivi in Placement
    broker: l'oggetto che da' e toglie i permessi sui topic nel broker MQTT
    tailscale: l'oggetto che fa entrare e uscire i dispositivi dalla tailnet
    enforcer: controlla i permessi con le regole di policy.py
    ca_cert_pem e ca_key_pem: certificato e chiave della CA, in PEM
    """
    app = flask.Flask(__name__)

    def caller() -> dict:
        """Chi sta chiamando, preso dagli header che keystonemiddleware mette dal token.

        X-Project-Id = progetto del token, X-Roles = ruoli in quel progetto
        """
        roles = flask.request.headers.get("X-Roles", "").split(",")
        return {"project_id": flask.request.headers.get("X-Project-Id"),
                "roles": roles}

    def authorize(rule: str, project_id: str):
        """Controlla se chi effettua la chiamata ha il permesso.

        rule: nome della regola definita in policy.py, es. "quasar:devices:delete"
        project_id: progetto proprietario del dispositivo
        """
        # enforcer.authorize e' la funzione di oslo.policy, le passiamo:
        # 1. il nome della regola registrata
        # 2. il progetto a cui appartiene dispositivo
        # 3. il progetto e ruoli di chi chiama
        # 4. do_raise=True: se il permesso manca da' l'errore PolicyNotAuthorized
        enforcer.authorize(rule, {"project_id": project_id}, caller(),
                           do_raise=True)

    @app.errorhandler(policy.PolicyNotAuthorized)
    def forbidden(error):
        """Quando una route da' PolicyNotAuthorized, Flask risponde con:
        403, ovvero autenticato ma senza il permesso necessario.
        """
        return flask.jsonify({"error": "forbidden"}), 403

    @app.route("/")
    def versions():
        """Dice quali versioni dell'API esistono."""
        # jsonify trasforma il dizionario in JSON.
        return flask.jsonify({
            "versions": [
                {"id": "v1", "status": "CURRENT"},
            ]
        })

    @app.route("/v1/devices", methods=["POST"])
    def create_device():
        """Registra un dispositivo e firma la sua CSR.

        il proprietario manda un JSON fatto come specificato in DEVICE_SCHEMA
        """
        # progetto di chi registra: sara' il proprietario del dispositivo
        project_id = caller()["project_id"]
        # serve il ruolo member
        authorize("quasar:devices:create", project_id)

        # corpo della richiesta: il JSON diventa un dizionario python
        body = flask.request.get_json()
        try:
            # controlla il corpo con lo schema: da' ValidationError se non va bene
            jsonschema.validate(body, DEVICE_SCHEMA)
        except jsonschema.ValidationError as e:
            # e.message e' il motivo, es. "'capacity' is a required property"
            return flask.jsonify({"error": e.message}), 400

        # se il nome è già registrato restituisce 409 (conflict),
        # cosi' non esce un secondo certificato con lo stesso CN.
        # db.devices.c.name = colonna name della tabella devices
        # senza .c sarebbe il nome della tabella, e il doppione non verrebbe trovato
        with engine.connect() as conn:
            existing = conn.execute(sa.select(db.devices).where(
                db.devices.c.name == body["name"])).first()
        if existing is not None:
            return flask.jsonify(
                {"error": "device %s already exists" % body["name"]}), 409

        try:
            # firma la CSR con la CA se il suo CN e' uguale al nome.
            # nel JSON la CSR e' testo, cryptography la vuole in byte: .encode() la converte
            cert_pem = ca.sign_csr(body["csr"].encode(), body["name"],
                                   ca_cert_pem, ca_key_pem)
        except ValueError as e:
            # sign_csr ha rifiutato la CSR (illeggibile o CN diverso dal nome del dispositivo):
            return flask.jsonify({"error": str(e)}), 400
        # numero di serie del certificato, da salvare nel database:
        # alla cancellazione serve per revocare proprio questo certificato
        serial = x509.load_pem_x509_certificate(cert_pem).serial_number

        # auth key con cui la scheda entra nella tailnet e raggiunge il broker.
        # si chiede per prima: se poi fallisce Placement o il broker, una chiave
        # mai usata scade da sola e non c'e' niente da annullare
        try:
            auth_key = tailscale.create_key(body["name"])
        except TailscaleError:
            return flask.jsonify({"error": "tailscale error"}), 502

        # crea il dispositivo in Placement:
        # restituisce l'uuid del provider, che usiamo anche come id del dispositivo
        try:
            device_id = placement.create_device(body["name"], body["types"],
                                                body["location"], body["capacity"])
        except ks_exc.ClientException:
            # Placement ha risposto con un errore o non si raggiunge: quindi
            # restituiamo 502 (bad gateway) e un messaggio di errore
            return flask.jsonify({"error": "placement error"}), 502

        # crea nel broker l'utente del dispositivo, che puo' pubblicare sul suo
        # topic, e l'utente del proprietario, che puo' leggerlo: restituisce
        # la password del proprietario
        try:
            mqtt_password = broker.create_device(body["name"], device_id)
        except BrokerError:
            # il broker non ha creato niente: si cancella anche il provider
            # appena creato in Placement, cosi' non resta un dispositivo a meta'
            placement.delete_device(device_id)
            return flask.jsonify({"error": "broker error"}), 502

        # Inserisce la riga nel database di Quasar, con l'id del provider,
        # il nome del dispositivo e il progetto proprietario e il seriale del certificato.
        with engine.begin() as conn:
            conn.execute(db.devices.insert().values(
                id=device_id, name=body["name"], project_id=project_id,
                serial=str(serial)))

        # 201 = creato. il proprietario riceve il certificato del dispositivo
        # e quello della CA, da caricare sull'ESP32 insieme alla chiave privata.
        # .decode(): i PEM sono byte, nel JSON vanno come testo.
        # riceve anche utente e password MQTT per leggere i dati sulla porta 8884:
        # la password si vede solo qui, Quasar non la salva
        return flask.jsonify({
            "id": device_id,
            "name": body["name"],
            "certificate": cert_pem.decode(),
            "ca_certificate": ca_cert_pem.decode(),
            "mqtt_username": device_id,
            "mqtt_password": mqtt_password,
            "tailscale_auth_key": auth_key,
        }), 201

    @app.route("/v1/devices", methods=["GET"])
    def list_devices():
        """Elenco di tutti i dispositivi, con il progetto proprietario.

        tutti i progetti li vedono tutti: per usarne uno si chiede l'accesso
        al proprietario.
        """
        project_id = caller()["project_id"]
        # serve il ruolo reader nel proprio progetto
        authorize("quasar:devices:list", project_id)

        with engine.connect() as conn:
            # seleziona tutti i dispositivi
            rows = conn.execute(sa.select(db.devices)).all()
            # seleziona le richieste fatte dal progetto che chiama per i diversi dispositivi
            # questa logica serve per mostrare le possibili azioni nella dashboard horizon
            requests = conn.execute(sa.select(db.access).where(
                db.access.c.project_id == project_id)).all()

        # dizionario id del dispositivo -> richiesta del progetto,
        requests_by_device = {}
        for req in requests:
            requests_by_device[req.device_id] = req

        # i tipi dei sensori non stanno nel database di Quasar ma in Placement,
        # come trait dei provider: si leggono da li', un dispositivo alla volta
        try:
            types = {row.id: placement.get_types(row.id) for row in rows}
        except ks_exc.ClientException:
            return flask.jsonify({"error": "placement error"}), 502

        # restituisce una lista di dizionari, uno per ogni riga.
        return flask.jsonify({"devices": [
            {"id": row.id, "name": row.name, "project_id": row.project_id,
             # requests_by_device.get da' la richiesta del progetto su questo dispositivo,
             # o None se non c'e'. status la trasforma in none, requested,
             # approved o in_use
             "status": status(requests_by_device.get(row.id)),
             "types": types[row.id]}
            for row in rows
        ]})

    @app.route("/v1/devices/<device_id>", methods=["DELETE"])
    def delete_device(device_id: str):
        """Cancella un dispositivo da Placement e dal database.

        device_id: id del dispositivo, preso dall'indirizzo
        """
        # cerca il dispositivo
        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        # 404 = non esiste
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # bisogna essere member del progetto proprietario del dispositivo
        authorize("quasar:devices:delete", device.project_id)

        try:
            placement.delete_device(device_id)
        except ks_exc.Conflict:
            # Placement risponde 409 se il dispositivo è in uso da qualche progetto
            return flask.jsonify({"error": "device in use"}), 409
        except ks_exc.ClientException:
            # altri errori generici
            return flask.jsonify({"error": "placement error"}), 502

        # cancella dal database di Quasar le richieste di accesso e il dispositivo.
        # prima access: la ForeignKey impedisce di cancellare un dispositivo a cui
        # puntano ancora delle righe. begin() = una sola transazione per le due delete
        with engine.begin() as conn:
            conn.execute(db.access.delete().where(db.access.c.device_id == device_id))
            conn.execute(db.devices.delete().where(db.devices.c.id == device_id))
        # toglie dal broker utenti e ruoli: il dispositivo non pubblica piu'
        # e il proprietario non legge piu'
        broker.delete_device(device.name, device_id)
        # revoca il certificato: se un giorno si registra di nuovo un dispositivo
        # con lo stesso nome, il vecchio certificato non entra piu' nel broker.
        broker.revoke_certificate(int(device.serial))
        # toglie la scheda dalla tailnet: non raggiunge piu' nemmeno il broker
        tailscale.delete_device(device.name)
        # 204 = Done, risposta senza corpo
        return "", 204

    @app.route("/v1/devices/<device_id>/access", methods=["POST"])
    def request_access(device_id: str):
        """Il progetto di chi chiama chiede di usare un dispositivo.

        la richiesta resta non approvata finche' il proprietario non la approva.
        device_id: id del dispositivo, preso dall'indirizzo
        """
        # progetto che chiede l'accesso
        project_id = caller()["project_id"]

        # cerca il dispositivo: 404 se non esiste
        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # serve il ruolo member
        authorize("quasar:access:create", project_id)

        # 409 se questo progetto ha gia' chiesto l'accesso, approvato o no
        with engine.connect() as conn:
            existing = conn.execute(sa.select(db.access).where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id)).first()
        if existing is not None:
            return flask.jsonify({"error": "access already requested"}), 409

        with engine.begin() as conn:
            conn.execute(db.access.insert().values(
                device_id=device_id, project_id=project_id, approved=False))

        # 201 = creata la richiesta
        return flask.jsonify({"device_id": device_id, "project_id": project_id,
                              "approved": False}), 201

    @app.route("/v1/devices/<device_id>/access", methods=["GET"])
    def list_access(device_id: str):
        """Il proprietario vede chi ha chiesto l'accesso al dispositivo.

        ci sono le richieste in attesa e gli accessi gia' approvati
        (le rifiutate no: il rifiuto cancella la riga).
        device_id: id del dispositivo, preso dall'indirizzo
        """
        # cerca il dispositivo: 404 se non esiste
        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # solo un member del progetto proprietario del dispositivo
        authorize("quasar:access:manage", device.project_id)

        # resrituisce le richieste di accesso al dispositivo, approvate o no. 
        # Rifiutate non ci sono piu'.
        with engine.connect() as conn:
            rows = conn.execute(sa.select(db.access).where(
                db.access.c.device_id == device_id)).all()
        return flask.jsonify({"access": [
            {"project_id": row.project_id, "approved": row.approved}
            for row in rows
        ]})

    @app.route("/v1/devices/<device_id>/access/<project_id>", methods=["PUT"])
    def approve_access(device_id: str, project_id: str):
        """Il proprietario approva la richiesta di accesso di un progetto.

        device_id: id del dispositivo, project_id: progetto da approvare,
        tutti e due presi dall'indirizzo
        """
        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # solo un member del progetto proprietario del dispositivo:
        # si passa il progetto del dispositivo
        authorize("quasar:access:manage", device.project_id)

        # approva la richiesta di accesso: cambia approved da False a True.
        with engine.begin() as conn:
            result = conn.execute(db.access.update().where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id).values(approved=True))
        
        # 0 righe aggiornate: la richiesta non è stata trovata 
        # (non esiste o e' gia' approvata)
        if result.rowcount == 0:
            return flask.jsonify({"error": "access request not found"}), 404

        return flask.jsonify({"device_id": device_id, "project_id": project_id,
                              "approved": True})

    @app.route("/v1/devices/<device_id>/access/<project_id>", methods=["DELETE"])
    def delete_access(device_id: str, project_id: str):
        """
        Il proprietario rifiuta una richiesta o toglie un accesso gia' approvato.

        tutti e due cancellano la riga: il progetto torna come prima di chiedere.
        se il progetto sta usando il dispositivo, prima si rilascia l'allocazione.
        device_id: id del dispositivo, project_id: progetto da togliere,
        tutti e due presi dall'indirizzo
        """
        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # solo un member del progetto proprietario del dispositivo
        authorize("quasar:access:manage", device.project_id)

        # la riga da togliere: serve leggerla per sapere se c'e' un consumer
        with engine.connect() as conn:
            access = conn.execute(sa.select(db.access).where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id)).first()
        # la richiesta non esiste o e' gia' stata rifiutata
        if access is None:
            return flask.jsonify({"error": "access request not found"}), 404

        # il progetto sta usando il dispositivo: prima gli si toglie la lettura
        # nel broker, poi si libera il posto in Placement (se no resterebbe
        # occupato senza piu' nessuno che lo rilascia)
        if access.consumer_id is not None:
            try:
                broker.remove_reader(access.consumer_id)
            except BrokerError:
                # niente e' cambiato: la riga resta con il consumer, si puo' riprovare
                return flask.jsonify({"error": "broker error"}), 502
            try:
                placement.release(access.consumer_id)
            except ks_exc.ClientException:
                # la riga resta con il consumer: si puo' riprovare
                return flask.jsonify({"error": "placement error"}), 502

        # elimina la riga della richiesta di accesso o dell'accesso approvato
        with engine.begin() as conn:
            conn.execute(db.access.delete().where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id))

        # 204 = fatto, risposta senza corpo
        return "", 204

    @app.route("/v1/devices/<device_id>/allocation", methods=["POST"])
    def create_allocation(device_id: str):
        """Il progetto di chi chiama inizia a usare un dispositivo.

        serve l'accesso approvato dal proprietario. in Placement si occupa
        un posto CUSTOM_SENSOR_SLOT del dispositivo: se sono finiti, 409.
        device_id: id del dispositivo, preso dall'indirizzo
        """
        project_id = caller()["project_id"]

        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # serve il ruolo member
        authorize("quasar:allocation:create", project_id)

        # la riga di accesso di questo progetto, solo se approvata.
        with engine.connect() as conn:
            access = conn.execute(sa.select(db.access).where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id,
                db.access.c.approved == True)).first()
        if access is None:
            return flask.jsonify({"error": "access not approved"}), 403

        # c'e' gia' un consumer: il progetto sta gia' usando il dispositivo.
        # non chiediamo un secondo posto a Placement
        if access.consumer_id is not None:
            return flask.jsonify({"error": "device already in use"}), 409

        try:
            # allocate scrive in Placement che un consumer nuovo occupa 1 posto
            # il consumer è rappresentato da un uuid nuovo che ci restituisce allocate.
            # Placement conta i posti occupati e rifiuta se superano la capacity.
            # X-User-Id = utente del token: richiesto dall'API di Placement
            consumer_id = placement.allocate(
                device_id, project_id, flask.request.headers.get("X-User-Id"))
        except ks_exc.Conflict:
            # Placement risponde 409 se i posti (la capacity) sono tutti occupati
            return flask.jsonify({"error": "no free slots"}), 409
        except ks_exc.ClientException:
            return flask.jsonify({"error": "placement error"}), 502

        # crea nel broker l'utente con cui il progetto legge il dispositivo:
        # nome = consumer_id, restituisce la password
        try:
            mqtt_password = broker.add_reader(device.name, consumer_id)
        except BrokerError:
            # senza utente nel broker il progetto non potrebbe leggere:
            # si libera il posto appena occupato in Placement
            placement.release(consumer_id)
            return flask.jsonify({"error": "broker error"}), 502

        # salva il consumer: da qui il dispositivo risulta in uso dal progetto
        with engine.begin() as conn:
            conn.execute(db.access.update().where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id).values(
                    consumer_id=consumer_id))

        # 201 = allocazione creata. il progetto riceve utente e password MQTT
        # per leggere i dati sulla porta 8884: la password si vede solo qui.
        # riceve anche il certificato della CA: anche la 8884 e' TLS e il
        # client verifica il broker prima di mandargli la password
        return flask.jsonify({"device_id": device_id,
                              "project_id": project_id,
                              "mqtt_username": consumer_id,
                              "mqtt_password": mqtt_password,
                              "ca_certificate": ca_cert_pem.decode()}), 201

    @app.route("/v1/devices/<device_id>/allocation", methods=["DELETE"])
    def delete_allocation(device_id: str):
        """Il progetto di chi chiama smette di usare un dispositivo.

        il posto torna libero in Placement; l'accesso approvato resta,
        quindi il progetto puo' tornare a usarlo con una POST.
        device_id: id del dispositivo, preso dall'indirizzo
        """
        project_id = caller()["project_id"]

        with engine.connect() as conn:
            device = conn.execute(sa.select(db.devices).where(
                db.devices.c.id == device_id)).first()
        if device is None:
            return flask.jsonify({"error": "device not found"}), 404

        # serve il ruolo member
        authorize("quasar:allocation:delete", project_id)

        # la riga di questo progetto, solo se sta usando il dispositivo
        with engine.connect() as conn:
            access = conn.execute(sa.select(db.access).where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id,
                db.access.c.consumer_id.is_not(None))).first()
        # 404 = non c'e' un'allocazione da rilasciare
        if access is None:
            return flask.jsonify({"error": "allocation not found"}), 404

        # prima si toglie la lettura nel broker: se non risponde, 502 e non
        # cambia niente. al contrario, con il broker giu' il progetto
        # continuerebbe a leggere senza allocazione
        try:
            broker.remove_reader(access.consumer_id)
        except BrokerError:
            return flask.jsonify({"error": "broker error"}), 502

        try:
            placement.release(access.consumer_id)
        except ks_exc.ClientException:
            # il consumer resta nella riga: il rilascio si puo' riprovare
            return flask.jsonify({"error": "placement error"}), 502

        # toglie il consumer: il dispositivo non e' piu' in uso dal progetto
        with engine.begin() as conn:
            conn.execute(db.access.update().where(
                db.access.c.device_id == device_id,
                db.access.c.project_id == project_id).values(consumer_id=None))

        # 204 = fatto, risposta senza corpo
        return "", 204

    # l'app e' pronta: la restituisce a wsgi.py, che l'ha chiesta
    return app
