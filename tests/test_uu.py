import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import routes
import uu_mapping as uu


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.prefs = {"uu_auto": True, "uu_peer": " test PC "}
        self.stop = threading.Event()

    def test_no_side_effects_when_not_requested(self):
        with patch.object(uu, "invoke") as invoke, patch.object(routes, "listeners") as ports:
            for extra in ({"link_mode": routes.TS}, {"uu_auto": False}, {"uu_peer": " "}):
                mapping = uu.Mapping({**self.prefs, **extra})
                mapping.open(self.stop)
                mapping.close()
            self.stop.set()
            uu.Mapping(self.prefs).open(self.stop)
            ports.assert_not_called()
            invoke.assert_not_called()

    def test_manual_and_return_channels_are_not_owned(self):
        for path in (routes.BACK, routes.UU):
            with patch.object(routes, "listeners", return_value={path}), patch.object(uu, "invoke") as invoke:
                mapping = uu.Mapping(self.prefs)
                mapping.open(self.stop)
                mapping.close()
                invoke.assert_not_called()

    def test_only_one_release_using_same_token(self):
        with (
            patch.object(routes, "listeners", side_effect=[set(), {routes.UU}]),
            patch.object(uu, "invoke", return_value="opened") as invoke,
        ):
            mapping = uu.Mapping(self.prefs)
            mapping.open(self.stop)
            self.assertIn("已开启", mapping.status)
            token = mapping.token
            mapping.close()
            mapping.close()
            self.assertEqual(len(token), 32)
            self.assertEqual(
                [c.args for c in invoke.call_args_list],
                [("open", "test PC", token, True), ("close", "test PC", token, True)],
            )

    def test_keep_existing_or_shared_window(self):
        for outcome in ("existing", "shared", "controlled"):
            with (
                patch.object(routes, "listeners", return_value=set()),
                patch.object(uu, "invoke", return_value=outcome) as invoke,
            ):
                mapping = uu.Mapping(self.prefs)
                mapping.open(self.stop)
                mapping.close()
                self.assertEqual(invoke.call_count, 1)
                self.assertTrue(mapping.status)

    def test_timeout_cleanup_is_scoped(self):
        with (
            patch.object(routes, "listeners", return_value=set()),
            patch.object(uu, "invoke", side_effect=subprocess.TimeoutExpired("uu", 1)) as invoke,
        ):
            mapping = uu.Mapping(self.prefs)
            mapping.open(self.stop)
            mapping.close()
            self.assertIn("未就绪", mapping.status)
            self.assertEqual(invoke.call_args_list[0].args[2], invoke.call_args_list[1].args[2])

    def test_close_during_launch(self):
        def interrupted(*args):
            self.stop.set()
            return "opened"

        with (
            patch.object(routes, "listeners", return_value=set()) as ports,
            patch.object(uu, "invoke", side_effect=interrupted) as invoke,
        ):
            mapping = uu.Mapping(self.prefs)
            mapping.open(self.stop)
            mapping.close()
            self.assertEqual(ports.call_count, 1)
            self.assertEqual([c.args[0] for c in invoke.call_args_list], ["open", "close"])

    def test_peer_name_is_data(self):
        peer = 'PC " $(echo test)'
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"opened")) as run:
            self.assertEqual(uu.invoke("open", peer, "a" * 32, False), "opened")
            args, kwargs = run.call_args
            self.assertEqual(kwargs["env"]["TS_UU_PEER"], peer)
            self.assertEqual(kwargs["env"]["TS_UU_MIN"], "0")
            self.assertNotIn(peer, str(args))
            self.assertNotIn(peer.encode(), kwargs["input"])
