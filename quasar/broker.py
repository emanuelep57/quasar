"""
Chiamate di Quasar al broker MQTT: utenti e permessi della dynamic security.
"""

import secrets
import subprocess


class BrokerError(Exception):
    """
    Il broker non si raggiunge o ha rifiutato un comando.
    api.py lo intercetta con except BrokerError e risponde 502
    """


class Broker:
    """Broker usato da quasar-api"""

    def __init__(self, username: str, password: str):
        # utente admin della dynamic security e sua password, da [broker] in quasar.conf
        self.username = username
        self.password = password

    def _ctrl(self, *args: str):
        """Manda un comando alla dynamic security con mosquitto_ctrl.

        args: il comando, es. "createClient"
        """
        # mosquitto_ctrl e' un programma che parla con il broker sulla porta 1883
        # capture_output: tiene quello che scrive mosquitto_ctrl invece di stamparlo.
        # text=True: lo da' come testo e non come byte
        result = subprocess.run(
            ["mosquitto_ctrl", "-h", "127.0.0.1", "-p", "1883",
             "-u", self.username, "-P", self.password, "dynsec", *args],
            capture_output=True, text=True)
        # returncode = codice di uscita: 0 se e' andato bene, diverso da 0 se il
        # broker non si raggiunge. se invece il broker rifiuta il comando
        # (es. utente che esiste gia') esce con 0 ma scrive "Error" su stderr.
        if result.returncode != 0 or "Error" in result.stderr:
            raise BrokerError(result.stderr.strip())

    def create_device(self, name: str, device_id: str) -> str:
        """Crea utenti e ruoli di un dispositivo; restituisce la password del proprietario.

        il dispositivo (utente = name, il CN del certificato, senza password)
        puo' pubblicare su quasar/<name>/#. il proprietario (utente = device_id,
        password casuale) puo' leggerlo.
        name: nome del dispositivo, es. esp32-aula3
        device_id: id del dispositivo, cioe' l'uuid del suo provider in Placement
        """
        # il topic del dispositivo, es. quasar/esp32-aula3/#  (# = tutto quello sotto)
        topic = "quasar/" + name + "/#"
        # password casuale del proprietario: 32 byte dal generatore sicuro del sistema
        password = secrets.token_urlsafe(32)

        # crea l'utente "esp32-aula3", senza password: il dispositivo entra solo
        # con il certificato.
        self._ctrl("createClient", name, "-p", "")

        try:
            # crea il ruolo vuoto es. "esp32-aula3-publish"
            self._ctrl("createRole", name + "-publish")
            # aggiunge al ruolo "esp32-aula3-publish" la regola:
            # puo' pubblicare (publishClientSend) su quasar/esp32-aula3/#
            self._ctrl("addRoleACL", name + "-publish",
                       "publishClientSend", topic, "allow")
            # da' all'utente "esp32-aula3" il ruolo "esp32-aula3-publish":
            # ora il dispositivo puo' pubblicare sul suo topic, e solo li'
            self._ctrl("addClientRole", name, name + "-publish")

            # crea il ruolo vuoto es. "esp32-aula3-read"
            self._ctrl("createRole", name + "-read")
            # aggiunge al ruolo "esp32-aula3-read" la regola:
            # puo' iscriversi (subscribePattern) a quasar/esp32-aula3/# e
            # quindi ricevere i messaggi del dispositivo.
            # questo ruolo lo hanno il proprietario e i progetti mentre lo usano
            self._ctrl("addRoleACL", name + "-read",
                       "subscribePattern", topic, "allow")

            # crea l'utente del proprietario: nome = id del dispositivo
            # con la password casuale generata  casualmente
            self._ctrl("createClient", device_id, "-p", password)
            # da' all'utente del proprietario il ruolo "esp32-aula3-read":
            # ora il proprietario puo' leggere i dati del dispositivo
            self._ctrl("addClientRole", device_id, name + "-read")
        except BrokerError:
            # e' fallito un comando, quindi si cancella tutto.
            # raise passa l'errore ad api.py, che risponde 502
            self.delete_device(name, device_id)
            raise

        # api.py la mette nella risposta della registrazione, Quasar non la salva
        return password

    def delete_device(self, name: str, device_id: str):
        """Toglie dal broker utenti e ruoli di un dispositivo.

        name: nome del dispositivo
        device_id: id del dispositivo, nome dell'utente del proprietario
        """
        # cancella l'utente "esp32-aula3": se e' collegato il broker lo scollega
        # subito, e il dispositivo non puo' piu' pubblicare
        self._delete("deleteClient", name)
        # cancella l'utente del proprietario: non puo' piu' leggere
        self._delete("deleteClient", device_id)
        # cancella i ruoli "esp32-aula3-publish" e "esp32-aula3-read"
        self._delete("deleteRole", name + "-publish")
        self._delete("deleteRole", name + "-read")

    def _delete(self, *args: str):
        """Come _ctrl, ma se il comando fallisce va avanti invece di fermarsi.

        quando si cancella qualcosa puo' gia' mancare (es. a meta' di
        create_device il ruolo -read non era ancora stato creato):
        le cancellazioni successive devono partire lo stesso.
        """
        try:
            self._ctrl(*args)
        except BrokerError:
            # pass = ignora l'errore
            pass
