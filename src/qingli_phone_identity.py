"""Windows account protection and QR pairing for the built-in QingLi dialog."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import ssl
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import win32crypt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from qingli_store import _safe, require


def _new_identity():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "qingli.local")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("qingli.local")]), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(key, hashes.SHA256())
    )
    # SSLContext needs a path. Even the short-lived PEM file is encrypted.
    password = secrets.token_hex(32)
    pem = certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password.encode("ascii")),
    )
    return {
        "pem": pem.decode("ascii"),
        "password": password,
        "pin": certificate.fingerprint(hashes.SHA256()).hex().upper(),
        "grant": None,
        "address": None,
    }


class PhoneIdentity:
    def __init__(self, directory):
        self.path = directory / "qingli-phone.dat"
        directory.mkdir(parents=True, exist_ok=True)
        _safe(directory)
        _safe(self.path)
        if self.path.exists():
            require(self.path.stat().st_size < 16384)
            clear = win32crypt.CryptUnprotectData(self.path.read_bytes(), None, None, None, 1)[1]
            self.state = json.loads(clear)
        else:
            self._save(_new_identity())

    @classmethod
    def local(cls):
        return cls(Path(os.environ["LOCALAPPDATA"]) / "TwinSync")

    def _save(self, state):
        sealed = win32crypt.CryptProtectData(json.dumps(state).encode(), None, None, None, None, 1)
        temporary = self.path.with_suffix("." + secrets.token_hex(10))
        try:
            with temporary.open("xb") as file:
                file.write(sealed)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.state = state

    def context(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.options |= ssl.OP_NO_RENEGOTIATION
        with tempfile.TemporaryDirectory(dir=self.path.parent) as folder:
            path = Path(folder) / "session.pem"
            path.write_bytes(self.state["pem"].encode("ascii"))
            context.load_cert_chain(path, password=self.state["password"])
        return context

    def invite(self, name, address, token, expires):
        peer = {"Name": name, "Address": address, "Token": token, "Pin": self.state["pin"]}
        payload = json.dumps({"Peer": peer, "Expires": expires}, separators=(",", ":")).encode()
        return "QL1." + base64.b64encode(payload).decode("ascii")

    @property
    def paired(self):
        return self.state["grant"] is not None

    def grant(self, address):
        secret = secrets.token_bytes(32)
        self._save(dict(self.state, grant=hashlib.sha256(secret).hexdigest(), address=address))
        return secret.hex().upper()

    def allows(self, address, token):
        return (
            self.paired
            and self.state["address"] == address
            and hmac.compare_digest(
                self.state["grant"], hashlib.sha256(bytes.fromhex(token)).hexdigest()
            )
        )

    def forget(self):
        self._save(dict(self.state, grant=None, address=None))
