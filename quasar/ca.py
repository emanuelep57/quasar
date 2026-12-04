"""
Firma delle CSR dei dispositivi con la CA interna di Quasar.
La CA la crea il plugin (create_quasar_ca in plugin.sh), qui la usiamo per firmare.
"""

import datetime

# cryptography: libreria per creare e leggere le chiavi e firmare i certificati.
# qui legge la CSR del dispositivo e crea il certificato firmato dalla CA.
from cryptography import x509
# hashes = SHA256 per la firma, serialization = leggere e scrivere i PEM
from cryptography.hazmat.primitives import hashes, serialization
# NameOID.COMMON_NAME indica il campo CN
from cryptography.x509.oid import NameOID


def sign_csr(csr_pem: bytes, name: str, ca_cert_pem: bytes, ca_key_pem: bytes) -> bytes:
    """Firma la CSR di un dispositivo e restituisce il certificato in PEM.

    csr_pem: la CSR del dispositivo
    name: nome del dispositivo, deve essere uguale al CN della CSR
    ca_cert_pem e ca_key_pem: certificato e chiave della CA
    ValueError se la CSR non si legge o se il suo CN non e' il nome del dispositivo.
    """
    # carica la CSR
    csr = x509.load_pem_x509_csr(csr_pem)
    # il CN e' il nome del dispositivo scritto nel certificato. mosquitto lo usa anche
    # come nome utente, quindi nessuno deve poter avere il CN di un altro
    cn = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if [a.value for a in cn] != [name]:
        raise ValueError("il CN della CSR non e' il nome del dispositivo")

    # legge il certificato e la chiave della CA, in PEM
    ca_cert = x509.load_pem_x509_certificate(ca_cert_pem)
    ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
    now = datetime.datetime.now(datetime.timezone.utc)
    # subject e chiave pubblica dalla CSR, issuer = la CA
    # serial_number: numero casuale, identifica univocamente il certificato.
    # not_valid_before e not_valid_after: inizio e fine della validita'
    # sign: firma con la chiave della CA
    cert = (x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(ca_cert.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=365))
            .sign(ca_key, hashes.SHA256()))
    # il certificato in PEM
    return cert.public_bytes(serialization.Encoding.PEM)
