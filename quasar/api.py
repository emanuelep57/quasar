# Quasar - API REST del servizio quasar-api

import flask
import jsonschema
# errori di keystoneauth1, la libreria con cui parliamo con Placement
from keystoneauth1 import exceptions as ks_exc
import sqlalchemy as sa

from quasar import ca
from quasar import db

# com'e' fatto il corpo di POST /v1/devices
# tutti i campi obbligatori
DEVICE_SCHEMA = {
    "type": "object",
    "properties": {
        # nome del provider in Placement e CN del certificato
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        # la CSR in PEM, come testo
        "csr": {"type": "string"},
        # tipo di sensore e posizione, es. "dht11" e "aula3"
        # solo lettere, cifre e _: diventano trait di Placement (CUSTOM_SENSOR_DHT11)
        "type": {"type": "string", "pattern": "^[A-Za-z0-9_]+$"},
        "location": {"type": "string", "pattern": "^[A-Za-z0-9_]+$"},
        # quanti progetti possono usare il dispositivo insieme
        "capacity": {"type": "integer", "minimum": 1},
    },
    "required": ["name", "csr", "type", "location", "capacity"],
    "additionalProperties": False,
}


def create_app(engine, placement, ca_cert_pem, ca_key_pem):
    # costruisce e restituisce l'applicazione Flask.
    # wsgi.py la crea all'avvio.
    # engine: il database
    # placement: l'oggetto che crea i dispositivi in Placement
    # ca_cert_pem e ca_key_pem: certificato e chiave della CA, in PEM
    app = flask.Flask(__name__)

    # GET /  (dietro Apache diventa /quasar/)
    # radice pubblica: dice quali versioni dell'API esistono,
    @app.route("/")
    def versions():
        # jsonify trasforma il dizionario in JSON
        return flask.jsonify({
            "versions": [
                {"id": "v1", "status": "CURRENT"},
            ]
        })

    # POST /v1/devices: registra un dispositivo e firma la sua CSR.
    # il proprietario manda un JSON fatto come dice DEVICE_SCHEMA
    @app.route("/v1/devices", methods=["POST"])
    def create_device():
        # corpo della richiesta: il JSON diventa un dizionario python
        body = flask.request.get_json()
        try:
            # controlla il corpo con lo schema: da' ValidationError se non va bene
            jsonschema.validate(body, DEVICE_SCHEMA)
        except jsonschema.ValidationError as e:
            # e.message e' il motivo, es. "'capacity' is a required property"
            return flask.jsonify({"error": e.message}), 400

        # nome gia' registrato restituisce 409 (conflict) prima di firmare,
        # cosi' non esce un secondo certificato con lo stesso CN.
        # cerca nella tabella devices una riga con
        # questo nome (SELECT * FROM devices WHERE name = ...); first() da' la
        # prima riga trovata, o None se non ce n'e'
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
            # sign_csr ha rifiutato la CSR (illeggibile o con il CN di un altro):
            # e' un errore di chi chiama, quindi 400 con il motivo preso dall'errore
            return flask.jsonify({"error": str(e)}), 400

        # crea il dispositivo in Placement (provider, inventario, trait):
        # restituisce l'uuid del provider, che usiamo anche come id del dispositivo
        try:
            device_id = placement.create_device(body["name"], body["type"],
                                                body["location"], body["capacity"])
        except ks_exc.ClientException:
            # Placement ha risposto con un errore o non si raggiunge: quindi
            # restituiamo 502 (bad gateway) e un messaggio di errore
            return flask.jsonify({"error": "placement error"}), 502
        # progetto di chi ha registrato: lo mette keystonemiddleware dal token
        project_id = flask.request.headers["X-Project-Id"]
        # scrive di chi e' il dispositivo. engine.begin() apre una transazione
        # e fa il commit all'uscita dal with
        with engine.begin() as conn:
            conn.execute(db.devices.insert().values(
                id=device_id, name=body["name"], project_id=project_id))

        # 201 = creato. il proprietario riceve il certificato del dispositivo
        # e quello della CA, da caricare sull'ESP32 insieme alla chiave privata.
        # .decode(): i PEM sono byte, nel JSON vanno come testo
        return flask.jsonify({
            "id": device_id,
            "name": body["name"],
            "certificate": cert_pem.decode(),
            "ca_certificate": ca_cert_pem.decode(),
        }), 201

    return app
