"""
Firma delle CSR dei dispositivi con la CA interna di Quasar.
Fa quello che a mano facevamo con openssl x509 -req.
"""

import datetime

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import NameOID


def sign_csr(csr_pem, name, ca_cert_pem, ca_key_pem):
    """Firma la CSR di un dispositivo e restituisce il certificato in PEM.

    ValueError se la CSR non si legge o se il suo CN non e' il nome del dispositivo.
    """
    # da' ValueError da sola se il PEM non e' una CSR
    csr = x509.load_pem_x509_csr(csr_pem)
    # il CN e' il nome utente sul broker: deve essere proprio quello del dispositivo
    cn = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if [a.value for a in cn] != [name]:
        raise ValueError("il CN della CSR non e' il nome del dispositivo")

    # legge il certificato e la chiave della CA, in PEM
    ca_cert = x509.load_pem_x509_certificate(ca_cert_pem)
    ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
    now = datetime.datetime.now(datetime.timezone.utc)
    # subject e chiave pubblica dalla CSR, issuer = la CA, 365 giorni come il broker
    # rilascia un certificato X.509 in PEM firmato dalla CA
    cert = (x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(ca_cert.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=365))
            .sign(ca_key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)
