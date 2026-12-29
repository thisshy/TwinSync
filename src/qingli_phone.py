"""A short-lived, manual-only QingLi endpoint. Never started by a worker or at boot."""

import hmac
import ipaddress
import json
import re
import secrets
import socket
import struct
import threading
import time

from qingli_store import CHANGED, _unique, require

TAILNET = ipaddress.ip_network("100.64.0.0/10")
PORT = 42651
MAX_PACKET = 24 * 1024 * 1024
TOKEN = re.compile("[0-9a-fA-F]{64}")


def _take(stream, length):
    data = bytearray()
    while len(data) < length:
        block = stream.recv(min(65536, length - len(data)))
        if not block:
            raise EOFError
        data.extend(block)
    return data


def receive(stream, limit=MAX_PACKET):
    size = struct.unpack("!I", _take(stream, 4))[0]
    require(1 < size <= limit)
    return json.loads(_take(stream, size).decode("utf-8"), object_pairs_hook=_unique)


def send(stream, obj):
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    require(len(raw) <= MAX_PACKET)
    stream.sendall(struct.pack("!I", len(raw)) + raw)


def valid_stamp(value):
    return (
        isinstance(value, dict)
        and value.keys() == {"Calendar", "Cycles"}
        and isinstance(value["Calendar"], str)
        and TOKEN.fullmatch(value["Calendar"])
        and (
            value["Cycles"] is None
            or isinstance(value["Cycles"], str)
            and TOKEN.fullmatch(value["Cycles"])
        )
    )


class PhoneSession:
    """One dialog, one adapter, one paired phone. Nothing runs after close."""

    def __init__(self, identity, store, notify):
        self.identity = identity
        self.store = store
        self.notify = notify
        self.stopped = threading.Event()
        self.listener = None
        self.current = None
        self.worker = None
        self.ticket = None
        self.code = None
        self.deadline = 0.0
        self.observed = None

    def start(self, name, ip):
        require(ipaddress.ip_address(ip) in TAILNET, "请先连接 Tailscale")
        self._open(name, ip, ip, PORT, TAILNET)

    def _open(self, name, bind, advertised, port, network):
        require(self.listener is None)
        self.network = network
        self.tls = self.identity.context()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            self.listener.bind((bind, port))
            self.listener.listen(4)
            self.listener.settimeout(0.25)
            self.deadline = time.monotonic() + 300
            if not self.identity.paired:
                self.ticket = secrets.token_hex(32).upper()
                self.code = self.identity.invite(
                    name, advertised, self.ticket, int(time.time()) + 300
                )
            self.worker = threading.Thread(target=self._run, name="QingLiPhone", daemon=True)
            self.worker.start()
        except Exception:
            self.close()
            raise

    def active(self):
        return not self.stopped.is_set() and time.monotonic() < self.deadline

    def close(self):
        self.stopped.set()
        self.ticket = self.code = self.observed = None
        if self.listener is not None:
            self.listener.close()
        stream = self.current
        if stream is not None:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass
        if self.worker and self.worker.is_alive() and self.worker is not threading.current_thread():
            self.worker.join(4)

    def _run(self):
        try:
            while self.active():
                try:
                    sock, (peer, _) = self.listener.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with sock:
                    if ipaddress.ip_address(peer) not in self.network:
                        continue
                    if self.ticket is None and self.identity.state["address"] != peer:
                        continue
                    try:
                        with self.tls.wrap_socket(
                            sock, server_side=True, do_handshake_on_connect=False
                        ) as stream:
                            self.current = stream
                            if not self.active():
                                break
                            stream.settimeout(8)
                            stream.do_handshake()
                            self._serve(stream, peer)
                    except (EOFError, ValueError, TypeError, OSError, RecursionError):
                        # Do not log connection parameters, QR codes or calendar contents.
                        pass
                    finally:
                        self.current = None
        finally:
            self.listener.close()
            if not self.stopped.is_set():
                self.stopped.set()
                self.ticket = self.code = None
                self.notify("expired")

    def _serve(self, stream, peer):
        req = receive(stream, 2048)
        require(isinstance(req, dict) and set(req) <= {"Action", "Token", "Stamp", "Changes"})
        require(req.get("Changes") is None)
        token, action, stamp = req.get("Token"), req.get("Action"), req.get("Stamp")
        if not self.active() or not isinstance(token, str) or not TOKEN.fullmatch(token):
            send(stream, {"Status": "denied"})
            return
        if action == "pair" and self.ticket and hmac.compare_digest(self.ticket, token):
            grant = self.identity.grant(peer)
            self.ticket = self.code = None
            send(stream, {"Status": "ok", "Grant": grant})
            self.notify("paired")
            return
        if not self.identity.allows(peer, token) or not valid_stamp(stamp):
            send(stream, {"Status": "denied"})
            return
        try:
            if action == "read":
                self.observed = None
                result = self.store.read(stamp)
                if not self.active():
                    return
                self.observed = result["Stamp"]
                send(stream, result)
                self.notify("read")
                return
            if action != "write" or self.observed is None or self.observed != stamp:
                send(stream, {"Status": "retry"})
                return
            self.observed = None
            send(stream, {"Status": "ready"})
            updates = receive(stream)
            require(self.active() and self.identity.allows(peer, token), CHANGED)
            send(stream, self.store.write(stamp, updates, self.active))
            self.notify("written")
        except (ValueError, RecursionError, TypeError, KeyError) as exc:
            send(stream, {"Status": "retry" if str(exc) == CHANGED else "invalid"})
            self.notify("changed" if str(exc) == CHANGED else "invalid")
        except OSError:
            send(stream, {"Status": "busy"})
            self.notify("busy")
