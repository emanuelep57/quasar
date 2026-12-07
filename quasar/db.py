
"""
Database di Quasar: i dispositivi registrati, il loro proprietario e le richieste di accesso.
Tipo, posizione e capacita' dei dispositivi si trovano in Placement. 
Qui teniamo di chi e' ogni dispositivo e chi ha chiesto di usarlo.
"""


import sys
import sqlalchemy as sa

# contenitore delle tabelle
metadata = sa.MetaData()

# un dispositivo registrato per riga.
devices = sa.Table(
    "devices", metadata,
    # uuid del resource provider del dispositivo in Placement
    sa.Column("id", sa.String(36), primary_key=True),
    # CN del certificato e nome utente sul broker. Unico: due dispositivi
    # con lo stesso nome sarebbero la stessa entità sul broker.
    sa.Column("name", sa.String(200), nullable=False, unique=True),
    # progetto proprietario, preso da X-Project-Id (keystonemiddleware)
    sa.Column("project_id", sa.String(255), nullable=False),
    # numero di serie del certificato dato al dispositivo: alla cancellazione
    # finisce nella CRL.
    # testo e non intero: e' un numero casuale fino a 48 cifre, scelto da
    # cryptography perche' due certificati non lo abbiano mai uguale. un intero
    # di MySQL (BIGINT) arriva a 20 cifre e non ci sta; come testo occupa un
    # carattere per cifra e 64 bastano. alla revoca si riconverte con int()
    sa.Column("serial", sa.String(64), nullable=False),
)

# richieste di accesso ai dispositivi, una riga per dispositivo e progetto
# il rifiuto cancella la riga.
access = sa.Table(
    "access", metadata,
    # ForeignKey: in MySQL la riga deve puntare a un dispositivo che esiste
    sa.Column("device_id", sa.String(36), sa.ForeignKey("devices.id"),
              primary_key=True),
    # progetto che chiede l'accesso, preso da X-Project-Id
    sa.Column("project_id", sa.String(255), primary_key=True),
    # False = in attesa del proprietario, True = puo' usare il dispositivo.
    sa.Column("approved", sa.Boolean, nullable=False),
    # uuid del consumer dell'allocazione in Placement mentre il progetto usa
    # il dispositivo; vuoto (NULL) = non in uso
    sa.Column("consumer_id", sa.String(36)),
)


def create_tables(engine: sa.Engine):
    """Crea le tabelle di Quasar.

    engine: il collegamento al database
    """
    # crea le tabelle devices e access, se non esistono gia'
    metadata.create_all(engine)


if __name__ == "__main__":
    # lanciato da plugin.sh con l'URL del database come argomento
    create_tables(sa.create_engine(sys.argv[1]))
