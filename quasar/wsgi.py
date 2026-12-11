"""
Applicazione WSGI di Quasar, caricata da uWSGI all'avvio del servizio.

Legge /etc/quasar/quasar.conf, prepara database, CA e
Placement, crea l'app Flask e ci mette davanti keystonemiddleware.
"""

import os

# keystoneauth1: libreria di OpenStack per chiamare gli altri servizi
# adapter: l'oggetto con cui facciamo le richieste a Placement
from keystoneauth1 import adapter
# loading: sa quali opzioni servono per autenticarsi e crea gli oggetti leggendole da quasar.conf
from keystoneauth1 import loading as ks_loading
# controlla il token di chi chiama quasar-api
from keystonemiddleware import auth_token
# oslo.config: libreria di OpenStack che legge i file .conf
from oslo_config import cfg
# libreria per usare il database da python
import sqlalchemy as sa

from quasar import api
from quasar import broker
from quasar import placement
from quasar import policy
from quasar import tailscale


# i valori vengono letti da quasar.conf e restano nella variabile conf in memoria, 
# finche' il servizio e' attivo
conf = cfg.ConfigOpts()

# dice a conf quali opzioni cercare nel file: connection in [database] e
# ca_dir in [ca]. StrOpt = opzione di testo, group = la sezione.
conf.register_opts([cfg.StrOpt("connection")], group="database")
# crl_file in [ca]: la CRL, che quasar-api riscrive quando revoca un certificato
conf.register_opts([cfg.StrOpt("ca_dir"), cfg.StrOpt("crl_file")], group="ca")
# utente admin della dynamic security e sua password, in [broker]
conf.register_opts([cfg.StrOpt("username"), cfg.StrOpt("password")],
                   group="broker")
# token dell'API di Tailscale e tag dei sensori, in [tailscale]
conf.register_opts([cfg.StrOpt("api_key", secret=True), cfg.StrOpt("tag")],
                   group="tailscale")

# stessa cosa per [placement], ma la lista delle opzioni la conosce keystoneauth1:
# - register_auth_conf_options aggiunge auth_type (come prendere il token)
# - register_session_conf_options aggiunge le opzioni per le richieste HTTP
ks_loading.register_auth_conf_options(conf, "placement")
ks_loading.register_session_conf_options(conf, "placement")

# dopo aver registrato le opzioni da cercare, ora apre quasar.conf e mette
# i valori nelle opzioni di conf.
# [] = nessuna opzione da riga di comando
conf([], default_config_files=["/etc/quasar/quasar.conf"])

# engine: l'oggetto di SQLAlchemy che si collega a MySQL con quell'indirizzo.
# pool_pre_ping: prima di usare una connessione controlla che MySQL non l'abbia
# chiusa (la chiude dopo 8 ore senza uso), se si' ne apre una nuova
engine = sa.create_engine(conf.database.connection, pool_pre_ping=True)

# legge /opt/stack/data/quasar/ca/ca.crt e ca.key
# "rb" = in byte, come li vuole cryptography.
with open(os.path.join(conf.ca.ca_dir, "ca.crt"), "rb") as f:
    ca_cert_pem = f.read()
with open(os.path.join(conf.ca.ca_dir, "ca.key"), "rb") as f:
    ca_key_pem = f.read()

# Creiamo l'oggetto adapter per parlare con Placement
# 1. auth: prende utente e password di quasar da [placement] e chiede il token a Keystone
auth = ks_loading.load_auth_from_conf_options(conf, "placement")
# 2. session: gestisce le richieste HTTP e ci mette il token preso da auth
session = ks_loading.load_session_from_conf_options(conf, "placement", auth=auth)
# 3. adapter: invia le richieste all'indirizzo di Placement, che trova nel catalogo di
# service_type = quale servizio, interface = quale indirizzo (quello pubblico)
placement_adapter = adapter.Adapter(session=session, service_type="placement",
                                    interface="public")

# permessi: le regole di policy.py
enforcer = policy.create_enforcer(conf)

# l'app Flask con i pezzi necessari: database, Placement, broker, Tailscale, permessi e CA
app = api.create_app(engine, placement.Placement(placement_adapter),
                     broker.Broker(conf.broker.username, conf.broker.password,
                                   conf.ca.crl_file, ca_cert_pem, ca_key_pem),
                     tailscale.Tailscale(conf.tailscale.api_key, conf.tailscale.tag),
                     enforcer, ca_cert_pem, ca_key_pem)

# mette keystonemiddleware davanti all'app Flask: a ogni richiesta chiede a Keystone
# se il token di chi chiama e' valido. se non lo e' risponde 401.
# Keystone risponde a richieste autenticate, quindi keystonemiddleware usa utente e
# password di quasar, scritti in /etc/quasar/quasar.conf
application = auth_token.AuthProtocol(app, {"oslo_config_project": "quasar"})
