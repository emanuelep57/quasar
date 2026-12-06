"""
Permessi di quasar-api con oslo.policy

oslo.policy e' la libreria di OpenStack che gestisce i permessi

Ogni azione ha una regola che dice chi la puo' fare, in base ai ruoli che
l'utente ha nel progetto. chi e' admin e' anche member,
chi e' member e' anche reader.
"""

from oslo_config import cfg
from oslo_policy import policy

# definizione delle regole. ognuna si scrive con policy.RuleDefault(nome, condizione)
#
# il nome viene scritto nella forma servizio:risorsa:azione.
# (sarà il nome che api.py passa a enforcer.authorize() per controllare i permessi)
#
# condizione: chi puo' fare l'azione
#   role:member                  chi chiama ha il ruolo member
#   project_id:%(project_id)s    il progetto di chi chiama deve essere
#                                uguale a quello dove è registrato il dispostivo
RULES = [
    # vedere i dispositivi: basta reader
    policy.RuleDefault("quasar:devices:list", "role:reader"),
    # registrare un dispositivo: bisogna essere member del progetto
    # l'id del progetto viene preso automaticamente dal token del chiamante
    policy.RuleDefault("quasar:devices:create", "role:member"),
    # cancellare un dispositivo: solo un member del progetto proprietario.
    # va verificato l'id, per evitare IDOR.
    policy.RuleDefault("quasar:devices:delete",
                       "role:member and project_id:%(project_id)s"),
    # chiedere l'accesso a un dispositivo di un altro progetto.
    # chi chiama deve avere member nel suo progetto
    policy.RuleDefault("quasar:access:create", "role:member"),
    # vedere, approvare e rifiutare le richieste di accesso: solo un member del progetto
    # proprietario, come la cancellazione. quindi chi ha chiesto l'accesso non 
    # puo' approvarsi da solo
    policy.RuleDefault("quasar:access:manage",
                       "role:member and project_id:%(project_id)s"),
    # usare un dispositivo a cui si ha l'accesso approvato: bisogna essere
    # member, chi ha solo reader non occupa posti
    policy.RuleDefault("quasar:allocation:create", "role:member"),
    # smettere di usare il dispositivo: member, come per iniziare a usarlo
    policy.RuleDefault("quasar:allocation:delete", "role:member"),
]


def create_enforcer(conf: cfg.ConfigOpts) -> policy.Enforcer:
    """
    Crea l'enforcer: l'oggetto di oslo.policy che gestisce ogni richiesta.
    wsgi.py lo crea all'avvio e lo passa a api.py, che lo usa in authorize().

    conf: la configurazione letta da quasar.conf
    """
    # conf e' obbligatorio per oslo.policy, ma non lo useremo
    enforcer = policy.Enforcer(conf)
    # le regole saranno presenti in memoria dentro l'oggetto enforcer
    enforcer.register_defaults(RULES)
    return enforcer
