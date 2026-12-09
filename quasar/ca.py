"""
Firma delle CSR dei dispositivi e revoca dei certificati con la CA interna di Quasar.
La CA la crea il plugin (create_quasar_ca in plugin.sh), qui la usiamo per firmare.

Revoca dei certificati: la CRL (certificate revocation list, "lista dei
certificati revocati").
"""

import datetime
import os
import sys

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
    ValueError se la CSR non si legge, ha la firma non valida o se il suo CN non e' il nome del dispositivo.
    """
    # carica la CSR
    csr = x509.load_pem_x509_csr(csr_pem)
    # la CSR e' firmata con la chiave privata del dispositivo: se la firma e' valida,
    # chi la manda possiede la chiave privata della chiave pubblica che c'e' dentro
    if not csr.is_signature_valid:
        raise ValueError("la firma della CSR non e' valida")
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


def make_crl(serials: list, ca_cert_pem: bytes, ca_key_pem: bytes) -> bytes:
    """
    Crea la CRL con i seriali dati, firmata dalla CA; la restituisce in PEM.
    La CRL serve a invalidare i certificati revocati prima della loro scadenza.
    E' un file PEM che contiene:
    - i numeri di serie dei certificati revocati
    - la data della revoca di ognuno
    - la firma della CA
    quando un dispositivo si collega, se il seriale del suo certificato e'
    nella CRL mosquitto lo rifiuta gia' nell'handshake TLS, anche se il
    certificato non e' scaduto.
    la CRL non si modifica: a ogni revoca si rifa' da capo con tutti i seriali
    e si firma di nuovo.
    serials: numeri di serie dei certificati revocati
    ca_cert_pem e ca_key_pem: certificato e chiave della CA
    """
    ca_cert = x509.load_pem_x509_certificate(ca_cert_pem)
    ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
    now = datetime.datetime.now(datetime.timezone.utc)
    # issuer = la CA. last_update e next_update: quando e' stata scritta e fino a
    # quando vale. 10 anni come la CA
    builder = (x509.CertificateRevocationListBuilder()
               .issuer_name(ca_cert.subject)
               .last_update(now)
               .next_update(now + datetime.timedelta(days=3650)))
    # una voce per ogni certificato revocato: numero di serie e data della revoca
    for serial in serials:
        revoked = (x509.RevokedCertificateBuilder()
                   .serial_number(serial)
                   .revocation_date(now)
                   .build())
        builder = builder.add_revoked_certificate(revoked)
    # firma con la chiave della CA e la restituisce in PEM
    return builder.sign(ca_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


def revoke(crl_pem: bytes, serial: int, ca_cert_pem: bytes, ca_key_pem: bytes) -> bytes:
    """Aggiunge un certificato alla CRL; restituisce la CRL nuova in PEM.

    si leggono i seriali gia' dentro e si rifa' la CRL con quello nuovo in piu'.
    crl_pem: la CRL attuale
    serial: numero di serie del certificato da revocare
    """
    # i seriali gia' revocati: iterare sulla CRL da' le sue voci
    serials = [r.serial_number for r in x509.load_pem_x509_crl(crl_pem)]
    return make_crl(serials + [serial], ca_cert_pem, ca_key_pem)


if __name__ == "__main__":
    # è nel main perché viene chiamato da plugin.sh per creare la CRL vuota, prima di avviare mosquitto.
    # argomenti: cartella della CA e file della CRL da scrivere
    ca_dir, crl_file = sys.argv[1], sys.argv[2]
    with open(os.path.join(ca_dir, "ca.crt"), "rb") as f:
        cert_pem = f.read()
    with open(os.path.join(ca_dir, "ca.key"), "rb") as f:
        key_pem = f.read()
    with open(crl_file, "wb") as f:
        f.write(make_crl([], cert_pem, key_pem))
