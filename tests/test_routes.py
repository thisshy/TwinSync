import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core as c
import network_info
import routes as r
from route_ui import ReturnChannel


class Routing(unittest.TestCase):
    def test_saved_settings_and_no_leak_between_modes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(c, "STATE", Path(tmp)):
            self.assertEqual(r.selected(r.preferences()), "auto")
            (Path(tmp) / "preferences.json").write_text(json.dumps({"link_mode": r.UU}))
            self.assertEqual(r.selected(r.preferences()), r.UU)
        self.assertEqual(r.candidates(r.TS, {r.UU, r.BACK}), [r.TS])
        self.assertEqual(r.candidates(r.UU, {r.BACK}), [r.BACK])
        self.assertEqual(r.candidates("auto", set()), [r.TS])
        self.assertEqual(r.candidates(r.UU, set()), [])

    def test_peer_identity_preserved_on_forward_and_reverse(self):
        with (
            patch.object(r, "peer", return_value="peer"),
            patch.object(r, "pin", return_value="peer-address"),
        ):
            for path in (r.UU, r.BACK):
                args = r.ssh_args(path, 10)
                self.assertIn("HostKeyAlias=peer-address", args)
                self.assertIn("StrictHostKeyChecking=yes", args)
                self.assertIn("UpdateHostKeys=no", args)
                self.assertIn("HostName=127.0.0.1", args)
                self.assertIn("ClearAllForwardings=yes", args)
                self.assertEqual(args[args.index("-p") + 1], str(r.PORTS[path]))
                self.assertEqual(args[-1], "peer")
                self.assertNotIn("-R", args)
            self.assertNotIn("HostName=127.0.0.1", r.ssh_args(r.TS, 10))
            args = r.ssh_args(r.UU, 10, share=True)
            self.assertIn("127.0.0.1:22223:127.0.0.1:22", args)
            self.assertIn("ExitOnForwardFailure=yes", args)
            with self.assertRaises(ValueError):
                r.ssh_args(r.BACK, 10, share=True)

    def test_fastest_authenticated_reply_cancels_slow_path(self):
        for winner in (r.TS, r.UU):
            stopped = threading.Event()

            def check(path, cancel, seconds):
                if path == winner:
                    time.sleep(0.04)
                    return r.Result(path, 40)
                if cancel.wait(1):
                    stopped.set()
                return r.Result(path, 500)

            with patch.object(r, "check", side_effect=check):
                result = r.race([r.TS, r.UU])
            self.assertEqual(r.best(result).path, winner)
            self.assertTrue(stopped.is_set())

    def test_unverified_host_never_wins(self):
        proc = MagicMock()
        proc.returncode = 0
        proc.poll.return_value = 0
        proc.communicate.return_value = (b"unexpected-host", b"")
        with (
            patch.object(r, "expected_host", return_value="paired-host"),
            patch.object(r, "ssh_args", return_value=["ssh.exe", "paired-host"]),
            patch("subprocess.Popen") as child,
        ):
            child.return_value.__enter__.return_value = proc
            result = r.check(r.UU, threading.Event(), 10)
        self.assertTrue(result.error)
        self.assertIsNone(r.best([result]))
        self.assertEqual(r.best([result, r.Result(r.TS, 220)]).path, r.TS)

    def test_reconnect_before_any_operations_only(self):
        with (
            patch.object(r, "preferences", return_value={}),
            patch.object(r, "listeners", return_value={r.UU}),
            patch.object(r, "race", return_value=[r.Result(r.UU, 90)]),
            patch.object(network_info, "probe", return_value="直连  10 ms"),
        ):
            constructor = MagicMock(side_effect=[ConnectionError(), "connected"])
            self.assertEqual(r.connect(constructor, lambda _: None)[0], "connected")
            self.assertEqual(
                [call.kwargs["path"] for call in constructor.call_args_list], [r.UU, r.TS]
            )
            rejected = MagicMock(side_effect=RuntimeError("版本不匹配"))
            with self.assertRaises(RuntimeError):
                r.connect(rejected, lambda _: None)
            self.assertEqual(rejected.call_count, 1)

    def test_forced_uu_missing_does_not_try_tailscale(self):
        with (
            patch.object(r, "preferences", return_value={"link_mode": r.UU}),
            patch.object(r, "listeners", return_value=set()),
        ):
            factory = MagicMock()
            with self.assertRaisesRegex(ConnectionError, "映射"):
                r.connect(factory, lambda _: None)
            factory.assert_not_called()

    def test_return_channel_never_recurses_and_closes(self):
        with (
            patch.object(r, "ssh_args", return_value=["ssh.exe"]),
            patch("subprocess.Popen") as proc,
        ):
            b = ReturnChannel()
            prefs = {"uu_return": True}
            b.update(prefs, {r.BACK})
            b.update({"uu_return": False}, {r.UU})
            proc.assert_not_called()
            proc.return_value.poll.return_value = None
            b.update(prefs, {r.UU})
            b.update(prefs, {r.UU})
            proc.assert_called_once()
            b.update({"link_mode": r.TS, "uu_return": True}, {r.UU})
            proc.return_value.kill.assert_called_once()
            self.assertIsNone(b.process)

    def test_known_host_config_reuse(self):
        r.pin.cache_clear()
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b"hostname host.test\nport 22\n"
            self.assertEqual(r.pin("alias"), "host.test")
            run.return_value.stdout = b"hostname host.test\nhostkeyalias stable-name\nport 22\n"
            self.assertEqual(r.pin("other"), "stable-name")
        r.pin.cache_clear()
