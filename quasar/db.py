
"""
Database di Quasar: i dispositivi registrati e il loro proprietario.
Tipo, posizione e capacita' dei dispositivi si trovano in Placement. 
Qui teniamo solamente l'informazione su di chi e' il dispositivo.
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
)


def create_tables(engine: sa.Engine):
    """Crea le tabelle di Quasar.

    engine: il collegamento al database
    """
    # crea la tabella devices se non esiste gia'
    metadata.create_all(engine)


if __name__ == "__main__":
    # lanciato da plugin.sh con l'URL del database come argomento
    create_tables(sa.create_engine(sys.argv[1]))
