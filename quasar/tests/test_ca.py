"""
Test della firma delle CSR dei dispositivi (quasar/ca.py).
"""

import datetime
import unittest

# libreria cryptography (sotto usa OpenSSL): chiavi, CSR e certificati
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from quasar import ca

# funzione helper che restituisce il subject con la sola voce CN
def make_subject(cn):
    """Nome con la sola voce CN"""
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_csr(cn):
    """CSR in PEM come la crea il proprietario sul suo PC: chiave P-256 nuova e CN dato."""
    key = ec.generate_private_key(ec.SECP256R1())
    # firmata con la chiave privata: prova che chi chiede il certificato la possiede
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(make_subject(cn))
           .sign(key, hashes.SHA256()))
    # in PEM, come arriva a quasar-api; la chiave privata non passa mai da quasar
    return csr.public_bytes(serialization.Encoding.PEM)


def make_ca():
    """CA di prova auto-firmata: certificato e chiave in PEM, come ca.crt e ca.key."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    # auto-firmata: subject e issuer uguali, firmata con la sua stessa chiave
    cert = (x509.CertificateBuilder()
            .subject_name(make_subject("Quasar CA"))
            .issuer_name(make_subject("Quasar CA"))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    # chiave senza password
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    return cert_pem, key_pem


class SignCsrTest(unittest.TestCase):
    """sign_csr firma solo le CSR con il nome del dispositivo."""

    def setUp(self):
        """CA di prova nuova per ogni test."""
        self.ca_cert_pem, self.ca_key_pem = make_ca()

    def test_csr_con_nome_giusto_firmata_dalla_ca(self):
        """CN uguale al nome: esce un certificato con quel CN firmato dalla CA."""
        cert_pem = ca.sign_csr(make_csr("esp32-aula3"), "esp32-aula3",
                               self.ca_cert_pem, self.ca_key_pem)
        cert = x509.load_pem_x509_certificate(cert_pem)
        self.assertEqual(make_subject("esp32-aula3"), cert.subject)
        # da' errore se il certificato non e' firmato dalla CA di prova
        ca_cert = x509.load_pem_x509_certificate(self.ca_cert_pem)
        cert.verify_directly_issued_by(ca_cert)

    def test_csr_con_nome_diverso_rifiutata(self):
        """CN diverso dal nome: nessun certificato con il nome di un altro."""
        # la CSR chiede esp32-aula3, il dispositivo viene registrato come pippo
        # assertRaises: il test passa solo se sign_csr da' ValueError
        with self.assertRaises(ValueError):
            ca.sign_csr(make_csr("esp32-aula3"), "pippo",
                        self.ca_cert_pem, self.ca_key_pem)

    def test_csr_con_firma_sbagliata_rifiutata(self):
        """Firma della CSR non valida: chi la manda non prova di avere la chiave privata."""
        der = x509.load_pem_x509_csr(make_csr("esp32-aula3")).public_bytes(
            serialization.Encoding.DER)
        # cambia l'ultimo byte, che fa parte della firma: CN e chiave pubblica restano uguali
        bad = x509.load_der_x509_csr(der[:-1] + bytes([der[-1] ^ 1]))
        with self.assertRaises(ValueError):
            ca.sign_csr(bad.public_bytes(serialization.Encoding.PEM), "esp32-aula3",
                        self.ca_cert_pem, self.ca_key_pem)


class RevokeTest(unittest.TestCase):
    """revoke aggiunge un certificato alla CRL senza perdere quelli gia' revocati."""

    def test_revoca_due_certificati(self):
        """Due revoche di fila: nella CRL ci sono tutti e due i seriali, firmata dalla CA."""
        ca_cert_pem, ca_key_pem = make_ca()
        # CRL vuota, come quella che crea il plugin
        crl_pem = ca.make_crl([], ca_cert_pem, ca_key_pem)
        # due revoche: ogni volta si parte dalla CRL appena scritta
        crl_pem = ca.revoke(crl_pem, 1001, ca_cert_pem, ca_key_pem)
        crl_pem = ca.revoke(crl_pem, 1002, ca_cert_pem, ca_key_pem)

        crl = x509.load_pem_x509_crl(crl_pem)
        # i seriali dei certificati revocati, in qualsiasi ordine
        self.assertCountEqual([1001, 1002], [r.serial_number for r in crl])
        # la CRL e' firmata dalla CA di prova: mosquitto la accetta solo cosi'
        ca_cert = x509.load_pem_x509_certificate(ca_cert_pem)
        self.assertTrue(crl.is_signature_valid(ca_cert.public_key()))
