# Quasar - API REST del servizio quasar-api

import flask

from quasar import ca


def create_app(ca_cert_pem, ca_key_pem):
    # costruisce e restituisce l'applicazione Flask.
    # wsgi.py la crea all'avvio, i test la creano con una CA di prova.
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
    # il proprietario manda un JSON come {"name": "esp32-aula3", "csr": "-----BEGIN ..."}
    @app.route("/v1/devices", methods=["POST"])
    def create_device():
        # corpo della richiesta: il JSON diventa un dizionario python
        body = flask.request.get_json()
        try:
            # firma la CSR con la CA se il suo CN e' uguale al nome.
            # nel JSON la CSR e' testo, cryptography la vuole in byte: .encode() la converte
            cert_pem = ca.sign_csr(body["csr"].encode(), body["name"],
                                   ca_cert_pem, ca_key_pem)
        except ValueError as e:
            # sign_csr ha rifiutato la CSR (illeggibile o con il CN di un altro):
            # e' un errore di chi chiama, quindi 400 con il motivo preso dall'errore
            return flask.jsonify({"error": str(e)}), 400
        # 501 = non ancora implementato: la registrazione vera e la risposta
        # con cert_pem non ci sono ancora
        return "", 501

    return app
