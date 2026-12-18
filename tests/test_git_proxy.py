import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import core
import git_proxy


class TestGithubProxy(unittest.TestCase):
    def setUp(self):
        self.start(patch.object(os, "environ", {}))
        self.registry = self.start(patch("urllib.request.getproxies_registry"))
        self.registry.return_value = {"https": "http://127.0.0.1:7890"}
        self.bypass = self.start(patch("urllib.request.proxy_bypass_registry", return_value=False))
        self.connect = self.start(patch("socket.create_connection"))

    def start(self, mock):
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def test_windows_proxy_is_checked_for_each_github_operation(self):
        env = {}
        git_proxy.apply_github_proxy(env, "github.com")
        self.assertEqual(env, {"HTTPS_PROXY": "http://127.0.0.1:7890"})
        self.connect.assert_called_once_with(("127.0.0.1", 7890), timeout=0.35)
        self.assertNotIn("HTTPS_PROXY", os.environ)
        self.registry.return_value = {}
        env = {}
        git_proxy.apply_github_proxy(env, "github.com")
        self.assertEqual(env, {})

    def test_skip_stale_or_unsupported_proxy(self):
        for value in ("http://10.0.0.2:80", "http://127.0.0.1:65536", "http://user@localhost:80"):
            self.registry.return_value = {"https": value}
            env = {}
            git_proxy.apply_github_proxy(env, "github.com")
            self.assertEqual(env, {})
        self.connect.assert_not_called()
        self.registry.return_value = {"https": "http://localhost:8888"}
        self.connect.side_effect = TimeoutError
        git_proxy.apply_github_proxy(env, "github.com")
        self.assertEqual(env, {})

    def test_preserve_explicit_proxies_and_bypass(self):
        for key in ("https_proxy", "ALL_PROXY"):
            env = {key: "http://localhost:8080"}
            git_proxy.apply_github_proxy(env, "github.com")
            self.assertEqual(env, {key: "http://localhost:8080"})
        with patch.dict(os.environ, NO_PROXY="github.com"):
            git_proxy.apply_github_proxy({}, "github.com")
        self.bypass.return_value = True
        git_proxy.apply_github_proxy({}, "api.github.com")
        self.connect.assert_not_called()

    def test_only_github_network_commands_get_proxy(self):
        self.start(patch.object(core, "REPOS", {"a": "github.com/u/a", "b": "gitlab.com/u/b"}))
        self.start(patch.object(core, "check", return_value=Path.cwd()))
        run = self.start(
            patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b""))
        )
        for repo, args, proxied in [
            ("a", ["fetch", "--no-tags", "origin", "main"], True),
            ("a", ["push", "origin", "HEAD:refs/heads/main"], True),
            ("a", ["fetch", "--no-tags", "file.bundle", "HEAD"], False),
            ("a", ["remote", "get-url", "origin"], False),
            ("b", ["fetch", "origin"], False),
        ]:
            core.git(repo, *args)
            self.assertEqual("HTTPS_PROXY" in run.call_args.kwargs["env"], proxied)
