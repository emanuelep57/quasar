#!/bin/bash
# Quasar - plugin DevStack

# install: installa Quasar e le dipendenze di requirements.txt.
function install_quasar {
    # fa pip install -e: python usa il codice direttamente da questa cartella
    setup_develop $QUASAR_DIR
}

# post-config: crea /etc/quasar, scrive quasar.conf e prepara uWSGI e Apache
function configure_quasar {
    # crea la cartella /etc/quasar, di proprieta' dell'utente linux stack
    sudo install -d -o $STACK_USER $QUASAR_CONF_DIR
    # cancella il vecchio quasar.conf prima di ricrearlo
    rm -f $QUASAR_CONF

    # scrive la sezione [keystone_authtoken] in quasar.conf: utente e password di quasar e
    # indirizzo di Keystone. la usa keystonemiddleware per controllare i token
    configure_keystone_authtoken_middleware $QUASAR_CONF quasar
    # scrive la sezione [placement] in quasar.conf, con gli stessi dati.
    # la usa wsgi.py per chiamare Placement
    configure_keystoneauth $QUASAR_CONF quasar placement

    # scrive la sezione [database] in quasar.conf: connection = indirizzo del database.
    # la usa wsgi.py per collegarsi a MySQL
    iniset $QUASAR_CONF database connection $(database_connection_url quasar)
    # scrive la sezione [ca] in quasar.conf: ca_dir = cartella della CA.
    # la usa wsgi.py per leggere certificato e chiave della CA
    iniset $QUASAR_CONF ca ca_dir $QUASAR_CA_DIR
    # crl_file = la CRL, che quasar-api riscrive quando revoca un certificato
    iniset $QUASAR_CONF ca crl_file $QUASAR_CRL_FILE
    # scrive la sezione [broker]: utente admin della dynamic security e sua password
    # la usa quasar-api per collegarsi al broker sulla porta 1883 e dare e
    # togliere i permessi
    iniset $QUASAR_CONF broker username $QUASAR_BROKER_ADMIN
    iniset $QUASAR_CONF broker password $SERVICE_PASSWORD
    # scrive la sezione [tailscale]: token dell'API e tag dei sensori.
    # la usa quasar-api per dare la auth key ai dispositivi e toglierli dalla tailnet
    iniset $QUASAR_CONF tailscale api_key $QUASAR_TAILSCALE_API_KEY
    iniset $QUASAR_CONF tailscale tag $QUASAR_TAILSCALE_TAG

    # scrive il file di configurazione di uWSGI e dice ad Apache di mandare a uWSGI
    # le richieste che iniziano con /quasar. gli argomenti:
    # 1. il file da scrivere (/etc/quasar/quasar-uwsgi.ini)
    # 2. l'app da avviare (la variabile application di wsgi.py)
    # 3. l'indirizzo a cui risponde
    # 4. vuoto: uWSGI non apre una porta sua, le richieste arrivano da Apache
    # 5. il nome del servizio
    write_uwsgi_config "$QUASAR_UWSGI_CONF" "$QUASAR_UWSGI" "/quasar" "" "quasar-api"
}

# post-config: crea il database di Quasar e le sue tabelle
function init_quasar_db {
    # elimina il database quasar e lo ricrea vuoto
    recreate_database quasar
    # lancia db.py, che crea le tabelle, con il python del venv di DevStack.
    # gli passa l'indirizzo del database: database_connection_url prende la parte uguale
    # per tutti i database (tipo, utente, password, host) e ci aggiunge il nome quasar
    $(get_python_exec_prefix)/python -m quasar.db "$(database_connection_url quasar)"
}

# post-config: crea l'utente quasar e registra Quasar nel catalogo di Keystone
function create_quasar_accounts {
    # crea l'utente quasar in Keystone, con il ruolo service nel progetto service:
    # basta per controllare i token e usare Placement, senza essere admin
    create_service_user "quasar"
    # aggiunge Quasar all'elenco dei servizi: nome, tipo, descrizione
    get_or_create_service "quasar" "$QUASAR_SERVICE_TYPE" "Quasar - Sensors as a Service"
    # aggiunge l'indirizzo di Quasar (http://192.168.XXX.XXX/quasar): servizio, regione, indirizzo
    get_or_create_endpoint "quasar" "$REGION_NAME" "$SERVICE_PROTOCOL://$SERVICE_HOST/quasar"
}

# post-config: crea la CA interna che firma i certificati del broker e dei dispositivi.
# solo se manca, poiché rigenerarla a ogni stack.sh
# invaliderebbe i certificati gia' caricati sui dispositivi.
function create_quasar_ca {
    # se ca.crt non c'e'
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

# post-config: crea la CRL vuota.
# CRL = lista dei certificati revocati: numeri di serie dei certificati non
# piu' validi, firmata dalla CA. Parte vuota e quasar-api ci aggiunge 
# il certificato di un dispositivo quando lo cancella.
# i certificati revocati devono restare revocati
# anche dopo un nuovo stack.sh, perche' la CA che li ha firmati resta
function create_quasar_crl {
    if [ ! -r $QUASAR_CRL_FILE ]; then
        # crea il file vuoto (copia da /dev/null nella dest, ovvero lo crea)
        # -m 644: lettura e scrittura per il proprietario
        # solo lettura per gli altri
        sudo install -m 644 -o $STACK_USER -g $STACK_USER /dev/null $QUASAR_CRL_FILE
        # ca.py scrive la CRL vuota firmata dalla CA
        $(get_python_exec_prefix)/python -m quasar.ca $QUASAR_CA_DIR $QUASAR_CRL_FILE
    fi
}

# post-config: certificato del broker firmato dalla CA interna, rifatto a ogni stack.sh.
# i dispositivi verificano il broker con il certificato della CA, quindi per loro non cambia niente
function create_quasar_broker_cert {
    # cartella dei certificati di mosquitto
    local certs=/etc/mosquitto/certs
    # indirizzi del broker da scrivere nel certificato: quello della VM, quello locale
    # e quelli in piu' messi in local.conf (QUASAR_BROKER_ADDRESSES)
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

# post-config: configura Mosquitto per dispositivi, progetti e quasar-api
function configure_quasar_broker {
    # copia la nostra configurazione in conf.d, la cartella che mosquitto legge all'avvio
    sudo cp $QUASAR_DIR/devstack/files/mosquitto-quasar.conf /etc/mosquitto/conf.d/quasar.conf

    # file JSON della dynamic security: utenti, ruoli e permessi sui topic.
    # sta in /var/lib/mosquitto, la cartella dei dati di mosquitto
    local dynsec=/var/lib/mosquitto/dynamic-security.json
    # rifatto a ogni stack.sh
    # init si rifiuta di sovrascrivere un file che esiste, quindi prima lo cancella
    sudo rm -f $dynsec
    # mosquitto_ctrl dynsec init crea una nuova configurazione della dynamic security
    # poi specifichiamo dove creare il file, con un solo utente: l'admin
    # (con la password dei servizi di DevStack),
    # che puo' mandare comandi alla dynamic security. quasar-api lo usa
    # per creare gli utenti e dare e togliere i ruoli
    sudo mosquitto_ctrl dynsec init $dynsec $QUASAR_BROKER_ADMIN $SERVICE_PASSWORD
    # il file deve essere di mosquitto, che lo riscrive a ogni modifica
    sudo chown mosquitto:mosquitto $dynsec
    # riavvia mosquitto per fargliela leggere
    sudo systemctl restart mosquitto
}

# extra: avvia quasar-api
function start_quasar {
    # crea e avvia il servizio devstack@quasar-api: nome del servizio e comando da lanciare.
    # il comando e' uWSGI con il suo file di configurazione
    run_process "quasar-api" "$(which uwsgi) --procname-prefix quasar --ini $QUASAR_UWSGI_CONF"
    # aspetta che /quasar risponda, se non risponde ferma stack.sh con un errore
    if ! wait_for_service $SERVICE_TIMEOUT $SERVICE_PROTOCOL://$SERVICE_HOST/quasar; then
        die $LINENO "quasar-api non si e' avviato"
    fi
}

# unstack: ferma quasar-api
function stop_quasar {
    stop_process "quasar-api"
}

# clean: cancella i file creati dal plugin
function cleanup_quasar {
    # la regola di Apache per /quasar
    sudo rm -f $(apache_site_config_for quasar-api)
    # il file di configurazione di uWSGI
    remove_uwsgi_config "$QUASAR_UWSGI_CONF" "quasar-api"
    # la CA
    rm -rf "$QUASAR_CA_DIR"
    # configurazione e certificati di mosquitto, poi lo riavvia
    sudo rm -f /etc/mosquitto/conf.d/quasar.conf /etc/mosquitto/certs/quasar-*
    sudo rm -f /var/lib/mosquitto/dynamic-security.json
    sudo systemctl restart mosquitto
}

# Diverse fasi gestite da devstack
# $1 = cosa sta facendo (stack, unstack, clean), $2 = la fase di stack.sh.
# qui scegliamo quali funzioni chiamare
if is_service_enabled quasar-api; then

    if [[ "$1" == "stack" && "$2" == "pre-install" ]]; then
        echo_summary "Quasar: pre-install"

    elif [[ "$1" == "stack" && "$2" == "install" ]]; then
        echo_summary "Quasar: install"
        install_quasar

    elif [[ "$1" == "stack" && "$2" == "post-config" ]]; then
        echo_summary "Quasar: post-config"
        create_quasar_ca
        create_quasar_crl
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
