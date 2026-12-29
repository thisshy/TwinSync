"""Only synthetic journals, private temporary Windows credentials and loopback sockets."""

import hashlib
import json
import secrets
import socket
import ssl
import struct
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from qingli_calendar import CalendarStore
from qingli_phone import PhoneSession, receive, send
from qingli_phone_identity import PhoneIdentity, android_nodes, verified_node
from qingli_phone_store import PhoneStore
from qingli_store import FORMAT


def entry(title="研讨会 🎈"):
    return {
        "Revision": str(uuid.uuid4()),
        "Parents": [],
        "Id": str(uuid.uuid4()),
        "Kind": "agenda",
        "Value": {
            "Title": title,
            "Category": "科研",
            "Start": "2026-10-21T15:00:00",
            "End": "2026-10-21T16:00:00",
            "AllDay": False,
            "Done": [],
            "Todo": False,
            "Reminder": 10,
            "Repeat": 0,
        },
    }


class Pairing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.secret = self.root / "identity"
        self.identity = PhoneIdentity(self.secret)
        self.events = []
        self.store = PhoneStore(self.root)
        self.server = PhoneSession(self.identity, self.store, self.events.append)
        self.addCleanup(self.server.close)
        self.folder = self.root / "Sync"
        self.folder.mkdir()
        self.calendar = self.folder / "calendar-data.json"
        self.cycle = self.folder / "cycle-data.json"
        (self.folder / "calendar-schema.json").write_text(json.dumps(CalendarStore.schema))
        (self.folder / "schema.json").write_text(json.dumps(FORMAT))
        self.options = self.root / "cycle-options.json"
        self.options.write_text('{"Enabled":true}')
        self.item = entry()
        self.calendar.write_text(json.dumps([self.item]))
        self.stamp = {"Calendar": "9" * 64, "Cycles": None}

        self.device = {"id": "n123", "owner": 20, "address": "127.0.0.1", "name": "Android"}
        self.node = {
            "StableID": "n123",
            "User": 20,
            "Hostinfo": {"OS": "android"},
            "Addresses": ["127.0.0.1/32"],
        }
        self.lookup = self.enterContext(patch("qingli_phone_identity._tailscale"))
        self.lookup.return_value = {"Node": self.node, "UserProfile": {"ID": 20}}

    def start(self):
        self.identity.select(self.device)
        self.server._open("127.0.0.1", 0)
        self.target = self.server.listener.getsockname()

    def ask(self, action, token, stamp=None, changes=None):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        pem = self.identity.state["pem"].split("-----BEGIN ENCRYPTED")[0]
        context.load_verify_locations(cadata=pem)
        with socket.create_connection(self.target, timeout=4) as raw:
            with context.wrap_socket(raw, server_hostname="qingli.local") as stream:
                self.assertEqual(
                    hashlib.sha256(stream.getpeercert(True)).hexdigest().upper(),
                    self.identity.state["pin"],
                )
                send(stream, {"Action": action, "Token": token, "Stamp": stamp, "Changes": None})
                reply = receive(stream)
                if reply["Status"] == "ready":
                    send(stream, changes)
                    return receive(stream)
                return reply

    def authorize(self):
        self.start()
        token = secrets.token_hex(32)
        self.assertEqual(self.ask("read", token, self.stamp)["Status"], "ok")
        return token

    def test_never_bind_public_or_wildcard(self):
        self.assertIsNone(self.server.listener)
        with self.assertRaises(ValueError):
            self.server.start("100.66.4.8")
        self.identity.select(self.device)
        for ip in ("0.0.0.0", "127.0.0.1", "192.168.1.1", "100.128.1.2"):
            with self.assertRaises(ValueError):
                self.server.start(ip)

    def test_device_identity_and_installation(self):
        token = self.authorize()
        self.assertEqual(self.ask("read", "0" * 64, self.stamp)["Status"], "denied")
        self.assertNotIn(token.encode(), self.identity.path.read_bytes())
        second = PhoneIdentity(self.secret)
        self.assertTrue(second.allows("127.0.0.1", token))
        self.assertFalse(second.allows("127.0.0.2", token))
        self.server.close()
        second.select(None)
        self.assertFalse(PhoneIdentity(self.secret).device)
        self.assertEqual(list(self.secret.iterdir()), [second.path])

    def test_wrong_node_cannot_claim_first_read(self):
        self.start()
        for change in (
            {"StableID": "reassigned"},
            {"User": 22},
            {"Hostinfo": {"OS": "windows"}},
            {"Tags": ["tag:other"]},
            {"Addresses": ["100.74.0.1/32"]},
            {"Expired": True},
        ):
            self.lookup.return_value = {
                "Node": dict(self.node, **change),
                "UserProfile": {"ID": 20},
            }
            self.assertEqual(self.ask("read", "a" * 64, self.stamp)["Status"], "denied")
            self.assertIsNone(self.identity.state["grant"])
        self.lookup.side_effect = OSError()
        self.assertFalse(verified_node(self.device, "127.0.0.1"))
        self.assertIsNone(self.identity.state["grant"])

    def test_approved_nodes_only(self):
        phone = {
            "ID": "phone",
            "OS": "android",
            "HostName": "Android",
            "InNetworkMap": True,
            "TailscaleIPs": ["100.66.4.8"],
            "UserID": 20,
        }
        peers = [
            phone,
            dict(phone, UserID=30),
            dict(phone, Tags=["other"]),
            dict(phone, Expired=True),
            dict(phone, OS="windows"),
            dict(phone, InNetworkMap=False),
            dict(phone, ShareeNode=True),
        ]
        self.lookup.return_value = {
            "BackendState": "Running",
            "Self": {"UserID": 20},
            "Peer": dict(enumerate(peers)),
        }
        self.assertEqual([p["id"] for p in android_nodes()], ["phone"])
        profile = self.identity.profile("电脑", "100.66.4.9")
        self.assertEqual(set(profile), {"Name", "Address", "Pin"})
        self.assertEqual(profile["Pin"], self.identity.state["pin"])

    def test_no_session_after_close_or_expiry(self):
        self.start()
        self.server.deadline = time.monotonic() - 1
        self.server.worker.join(2)
        self.assertFalse(self.server.active())
        self.assertIn("expired", self.events)
        self.server.close()
        with self.assertRaises(OSError):
            socket.create_connection(self.target, timeout=0.3)

    def test_close_incomplete_request(self):
        self.start()
        with socket.create_connection(self.target, timeout=1):
            self.server.close()
        self.assertFalse(self.server.worker.is_alive())
        self.assertIsNone(self.identity.state["grant"])

    def test_only_enabled_sections(self):
        grant = self.authorize()
        reply = self.ask("read", grant, self.stamp)
        self.assertEqual(reply["Changes"], {"Calendar": [self.item], "Cycles": None})
        all_sections = dict(self.stamp, Cycles="1" * 64)
        self.assertEqual(self.ask("read", grant, all_sections)["Changes"]["Cycles"], [])
        self.options.write_text('{"Enabled":false}')
        denied = self.ask("read", grant, all_sections)
        self.assertIsNone(denied["Changes"]["Cycles"])
        self.assertIsNone(denied["Stamp"]["Cycles"])
        self.assertEqual(
            self.ask("write", grant, denied["Stamp"], {"Calendar": None, "Cycles": []})["Status"],
            "invalid",
        )

    def test_write_requires_matching_read_and_preserves_deletions(self):
        grant = self.authorize()
        deletion = dict(
            self.item, Revision=str(uuid.uuid4()), Value=None, Parents=[self.item["Revision"]]
        )
        payload = {"Calendar": [self.item, deletion], "Cycles": None}
        self.assertEqual(self.ask("write", grant, self.stamp, payload)["Status"], "retry")
        snapshot = self.ask("read", grant, self.stamp)["Stamp"]
        self.assertEqual(self.ask("write", grant, snapshot, payload)["Status"], "ok")
        self.assertEqual(self.ask("write", grant, snapshot, payload)["Status"], "retry")
        self.assertEqual(json.loads(self.calendar.read_bytes()), payload["Calendar"])
        current = self.ask("read", grant, self.stamp)["Stamp"]
        self.assertEqual(
            self.ask("read", grant, current)["Changes"], {"Calendar": None, "Cycles": None}
        )

    def test_preflight_whole_batch_before_writes(self):
        stamp = self.store.read(dict(self.stamp, Cycles="8" * 64))["Stamp"]
        with self.assertRaises(ValueError):
            self.store.write(
                stamp,
                {"Calendar": [self.item, entry()], "Cycles": [{"Unexpected": True}]},
                lambda: True,
            )
        self.assertEqual(json.loads(self.calendar.read_bytes()), [self.item])

    def test_no_stale_overwrite(self):
        grant = self.authorize()
        stamp = self.ask("read", grant, self.stamp)["Stamp"]
        fresh = [self.item, entry("刚刚修改")]
        self.calendar.write_text(json.dumps(fresh))
        reply = self.ask("write", grant, stamp, {"Calendar": [self.item, entry()], "Cycles": None})
        self.assertEqual(reply["Status"], "retry")
        self.assertEqual(json.loads(self.calendar.read_bytes()), fresh)

    def test_drop_duplicate_tamper_and_unrelated_fields(self):
        stamp = self.store.read(self.stamp)["Stamp"]
        unexpected = entry()
        unexpected["Value"]["Notified"] = True
        for invalid in (
            [],
            [self.item, self.item],
            [dict(self.item, Value=None)],
            [self.item, unexpected],
        ):
            with self.assertRaises(ValueError):
                self.store.write(stamp, {"Calendar": invalid, "Cycles": None}, lambda: True)
        self.assertEqual(json.loads(self.calendar.read_bytes()), [self.item])

    def test_close_between_read_and_write(self):
        stamp = self.store.read(self.stamp)["Stamp"]
        with self.assertRaises(ValueError):
            self.store.write(
                stamp, {"Calendar": [self.item, entry()], "Cycles": None}, lambda: False
            )
        self.assertEqual(json.loads(self.calendar.read_bytes()), [self.item])

    def test_oversize_and_duplicate_json_keys(self):
        for payload in (b'{"x":2,"x":3}', b""):
            left, right = socket.socketpair()
            with left, right:
                left.sendall(struct.pack("!I", len(payload) or 5000) + payload)
                with self.assertRaises(ValueError):
                    receive(right, 2048)

    def test_construction_does_not_connect(self):
        with patch("socket.socket", side_effect=AssertionError):
            session = PhoneSession(self.identity, self.store, self.events.append)
            self.assertIsNone(session.listener)
            session.close()
