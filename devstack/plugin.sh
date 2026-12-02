#!/bin/bash
# Quasar - plugin DevStack

# install: installa Quasar e le dipendenze di requirements.txt
function install_quasar {
    setup_develop $QUASAR_DIR
}

# post-config: crea /etc/quasar, scrive quasar.conf e prepara uWSGI e Apache.
# install -d crea /etc/quasar gia' di proprieta' di stack (mkdir + chown in un comando),
# quasar.conf si riscrive da zero a ogni stack.sh
# configure_keystone_authtoken_middleware scrive [keystone_authtoken]: le credenziali
# dell'utente quasar con cui keystonemiddleware controlla il token di chi chiama quasar-api
# configure_keystoneauth scrive [placement]: lo stesso utente quasar, con cui quasar-api
# chiede a Keystone un token suo per chiamare Placement
# write_uwsgi_config scrive quasar-uwsgi.ini e aggiunge ad Apache la regola
# "le richieste con /quasar vanno gestite da uWSGI".
function configure_quasar {
    sudo install -d -o $STACK_USER $QUASAR_CONF_DIR
    rm -f $QUASAR_CONF
    configure_keystone_authtoken_middleware $QUASAR_CONF quasar
    configure_keystoneauth $QUASAR_CONF quasar placement
    # scrive in quasar.conf le sezioni [database] e [ca], lette da wsgi.py:
    #   [database]
    #   connection = mysql+pymysql://root:secret@127.0.0.1/quasar?charset=utf8
    #   [ca]
    #   ca_dir = /opt/stack/data/quasar/ca
    iniset $QUASAR_CONF database connection $(database_connection_url quasar)
    iniset $QUASAR_CONF ca ca_dir $QUASAR_CA_DIR
    write_uwsgi_config "$QUASAR_UWSGI_CONF" "$QUASAR_UWSGI" "/quasar" "" "quasar-api"
}

# post-config: crea il database di Quasar e le sue tabelle
function init_quasar_db {
    # funzione di DevStack: elimina e ricrea vuoto il database col nome che gli passiamo
    recreate_database quasar
    # lancia db.py, che crea le tabelle, con il python del venv di DevStack.
    # database_connection_url (DevStack) prende la parte dell'indirizzo uguale per
    # tutti i database (tipo, utente, password, host) e ci aggiunge il nome quasar.
    # db.py usa questo indirizzo per creare l'engine
    $(get_python_exec_prefix)/python -m quasar.db "$(database_connection_url quasar)"
}

# post-config: crea l'utente di servizio quasar, con il solo ruolo service nel progetto service
# (basta per controllare i token e per usare Placement, senza i permessi di admin),
# e registra Quasar nel catalogo di Keystone (servizio + endpoint).
# l'endpoint è l'indirizzo http://192.168.XXX.XXX/quasar nella regione RegionOne (default per single-region)
function create_quasar_accounts {
    create_service_user "quasar"
    get_or_create_service "quasar" "$QUASAR_SERVICE_TYPE" "Quasar - Sensors as a Service"
    get_or_create_endpoint "quasar" "$REGION_NAME" "$SERVICE_PROTOCOL://$SERVICE_HOST/quasar"
}

# post-config: crea la CA interna che firma i certificati del broker e dei dispositivi.
# solo se manca, poiché rigenerarla a ogni stack.sh
# invaliderebbe i certificati gia' caricati sui dispositivi.
function create_quasar_ca {
    if [ ! -r $QUASAR_CA_DIR/ca.crt ]; then
        # crea la cartella ma ci entra solo l'utente "stack", la chiave non e' mai leggibile da altri
        mkdir -p -m 700 $QUASAR_CA_DIR
        # chiave privata e certificato della CA in un solo comando:
        # req -x509            certificato auto-firmato
        # -nodes               chiave senza password
        # -newkey ec -pkeyopt  chiave nuova
        # -subj                nome della CA, sara' l'Issuer dei certificati che firma
        # -days 3650           10 anni di durata
        # -keyout / -out       dove scrivere chiave privata e certificato
        openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
            -subj "/CN=Quasar CA" -days 3650 \
            -keyout $QUASAR_CA_DIR/ca.key -out $QUASAR_CA_DIR/ca.crt
    fi
}

# post-config: certificato del broker firmato dalla CA interna, rifatto a ogni stack.sh.
# i dispositivi verificano il broker con il certificato della CA, quindi per loro non cambia niente
function create_quasar_broker_cert {
    local certs=/etc/mosquitto/certs
    local addresses="IP:$SERVICE_HOST,IP:127.0.0.1"
    if [ -n "$QUASAR_BROKER_ADDRESSES" ]; then
        addresses="$addresses,$QUASAR_BROKER_ADDRESSES"
    fi
    # chiave nuova del broker e certificato firmato dalla CA in un solo comando:
    # -CA / -CAkey   firma con la CA invece di auto-firmare
    # -addext        indirizzi del broker: il dispositivo controlla che ci sia quello a cui si e' collegato
    sudo openssl req -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
        -CA $QUASAR_CA_DIR/ca.crt -CAkey $QUASAR_CA_DIR/ca.key \
        -subj "/CN=broker" -addext "subjectAltName=$addresses" -days 365 \
        -keyout $certs/quasar-broker.key -out $certs/quasar-broker.crt
    # mosquitto gira come utente mosquitto e deve poter leggere la sua chiave
    sudo chown mosquitto:mosquitto $certs/quasar-broker.key
    # copia del solo certificato della CA: mosquitto non entra nella cartella della CA
    sudo cp $QUASAR_CA_DIR/ca.crt $certs/quasar-ca.crt
}

# post-config: configurazione di Mosquitto per i dispositivi, copiata in conf.d
# (il mosquitto.conf del pacchetto legge tutta la cartella con include_dir).
# mosquitto legge la configurazione solo all'avvio, quindi si riavvia
function configure_quasar_broker {
    sudo cp $QUASAR_DIR/devstack/files/mosquitto-quasar.conf /etc/mosquitto/conf.d/quasar.conf
    sudo systemctl restart mosquitto
}


# extra: crea e avvia l'unita' systemd devstack@quasar-api, che lancia uWSGI.
# poi aspetta che /quasar risponda: se non risponde ferma stack.sh con un errore
function start_quasar {
    run_process "quasar-api" "$(which uwsgi) --procname-prefix quasar --ini $QUASAR_UWSGI_CONF"
    if ! wait_for_service $SERVICE_TIMEOUT $SERVICE_PROTOCOL://$SERVICE_HOST/quasar; then
        die $LINENO "quasar-api non si e' avviato"
    fi
}

# unstack: ferma il processo uWSGI
function stop_quasar {
    stop_process "quasar-api"
}

# clean: toglie la regola di Apache, il file di uWSGI, la CA di quasar e la configurazione di mosquitto
function cleanup_quasar {
    sudo rm -f $(apache_site_config_for quasar-api)
    remove_uwsgi_config "$QUASAR_UWSGI_CONF" "quasar-api"
    rm -rf "$QUASAR_CA_DIR"
    sudo rm -f /etc/mosquitto/conf.d/quasar.conf /etc/mosquitto/certs/quasar-*
    sudo systemctl restart mosquitto
}



# smistamento: $1 e' il modo (stack, unstack, clean), $2 la fase
if is_service_enabled quasar-api; then

    if [[ "$1" == "stack" && "$2" == "pre-install" ]]; then
        echo_summary "Quasar: pre-install"

    elif [[ "$1" == "stack" && "$2" == "install" ]]; then
        echo_summary "Quasar: install"
        install_quasar

    elif [[ "$1" == "stack" && "$2" == "post-config" ]]; then
        echo_summary "Quasar: post-config"
	create_quasar_ca
	create_quasar_broker_cert
	configure_quasar_broker
        configure_quasar
        init_quasar_db
        create_quasar_accounts

    elif [[ "$1" == "stack" && "$2" == "extra" ]]; then
        echo_summary "Quasar: extra"
        start_quasar
    fi

    if [[ "$1" == "unstack" ]]; then
        stop_quasar
    fi

    if [[ "$1" == "clean" ]]; then
        cleanup_quasar
    fi
fi
