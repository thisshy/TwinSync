"""Pin the PC in the APK and allow one chosen, same-owner Android Tailscale node."""

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import ssl
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import win32crypt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from qingli_store import _safe, require

TAILNET = ipaddress.ip_network("100.64.0.0/10")


def _tailscale(*args):
    # Only talk to the installed client. Never send a probe to the handset.
    client = Path(os.environ["ProgramFiles"]) / "Tailscale" / "tailscale.exe"
    result = subprocess.run(
        [str(client), *args],
        capture_output=True,
        timeout=3,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return json.loads(result.stdout)


def android_nodes():
    status = _tailscale("status", "--json")
    local = status["Self"]
    owner = local["UserID"]
    require(status["BackendState"] == "Running" and owner and not local.get("Tags"))
    result = []
    for node in status["Peer"].values():
        if (
            node.get("OS") != "android"
            or node.get("UserID") != owner
            or not node.get("ID")
            or node.get("Tags")
            or node.get("ShareeNode")
            or node.get("Expired")
            or not node.get("InNetworkMap")
        ):
            continue
        for address in node["TailscaleIPs"]:
            if ipaddress.ip_address(address) in TAILNET:
                result.append(
                    {
                        "name": node["HostName"],
                        "address": address,
                        "owner": owner,
                        "id": node["ID"],
                        "online": bool(node.get("Online")),
                    }
                )
                break
    return result


def verified_node(device, peer):
    # Re-check the live mapping, never trust a host name or an old IP alone.
    if not device or peer != device["address"]:
        return False
    try:
        identity = _tailscale("whois", "--json", peer)
        node = identity["Node"]
        return (
            node["StableID"] == device["id"]
            and node["User"] == identity["UserProfile"]["ID"] == device["owner"]
            and node["Hostinfo"]["OS"] == "android"
            and peer + "/32" in node["Addresses"]
            and not node.get("Tags")
            and not node.get("Expired")
        )
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        return False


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
        "device": None,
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
    def local(cls, create=True):
        directory = Path(os.environ["LOCALAPPDATA"]) / "TwinSync"
        if not create and not (directory / "qingli-phone.dat").is_file():
            return None
        return cls(directory)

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

    @property
    def device(self):
        return self.state.get("device")

    def profile(self, name, ip):
        require(ipaddress.ip_address(ip) in TAILNET)
        return {"Name": name, "Address": ip, "Pin": self.state["pin"]}

    def select(self, device):
        # The grant is installation-specific and never shipped in the APK.
        self._save(dict(self.state, grant=None, device=device))

    def allows(self, peer, token, *, first_read=False):
        if not verified_node(self.device, peer):
            return False
        digest = hashlib.sha256(bytes.fromhex(token)).hexdigest()
        if self.state["grant"] is None and first_read:
            self._save(dict(self.state, grant=digest))
        return hmac.compare_digest(self.state["grant"] or "", digest)
