import base64
import hashlib
import os
from pathlib import Path
import shlex
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import dot_relay as m


class ConfigTests(unittest.TestCase):
    def test_destination_and_request_format(self):
        self.assertEqual(
            m.validate_target("Owner/Signal_Repo", "photoframe-dot-wake"),
            ("Owner/Signal_Repo", "photoframe-dot-wake"),
        )
        for repository, branch in [
            ("Owner/Repo", "main"), ("Owner/Repo", "photoframe-dot-wake/other"),
            ("Owner/Repo", "--upload-pack"), ("Owner/Repo", "photoframe-dot-abc\n"),
            ("https://github.com/Owner/Repo", "photoframe-dot-wake"),
            ("Owner/Repo.git", "photoframe-dot-wake"),
            ("../Repo", "photoframe-dot-wake"),
            ("Owner/Repo?x=1", "photoframe-dot-wake"),
            ("evil.example/Owner/Repo", "photoframe-dot-wake"),
        ]:
            with self.subTest(repository=repository, branch=branch):
                with self.assertRaisesRegex(m.RelayError, "invalid_target"):
                    m.validate_target(repository, branch)
        with patch.object(m, "_git_signal") as git:
            for nonce in ("kidsnote", "A" * 32, "0" * 31, "0" * 32 + "\n", None):
                self.assertFalse(m.push_signal("/unused", "Owner/Repo", m.DEFAULT_BRANCH, nonce))
            git.assert_not_called()

    def test_pinned_transport_and_isolated_env(self):
        key = base64.b64decode(m.GITHUB_HOST_KEY.rsplit(" ", 1)[1])
        self.assertEqual(
            base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("="),
            "+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU",
        )
        with tempfile.TemporaryDirectory() as d:
            with patch.dict(os.environ, {"HA_TOKEN": "do not leak", "SSH_AUTH_SOCK": "/wrong"}):
                e = m._git_env(d, Path(d) / "fictional key")
            self.assertNotIn("HA_TOKEN", e)
            self.assertNotIn("SSH_AUTH_SOCK", e)
            self.assertEqual(e["GIT_ALLOW_PROTOCOL"], "ssh")
            self.assertEqual((Path(d) / "known_hosts").read_text(), m.GITHUB_HOST_KEY + "\n")
            args = shlex.split(e["GIT_SSH_COMMAND"])
            for expected in ("StrictHostKeyChecking=yes", "IdentityAgent=none", "HostKeyAlgorithms=ssh-ed25519"):
                self.assertIn(expected, args)

    def test_subprocess_deadline_kills_the_process_group(self):
        with tempfile.TemporaryDirectory() as d:
            started = time.monotonic()
            with self.assertRaisesRegex(m.RelayError, "timed_out"):
                m._run(
                    ["sh", "-c", "sleep 4; echo late"], cwd=d,
                    env=m._runtime_env(d), deadline=started + 0.12, output=True,
                )
            self.assertLess(time.monotonic() - started, 1.3)

    def test_creation_is_explicit_and_private(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / m._KEY_DIR
            self.assertFalse(m.push_signal(d, "Owner/Repo", m.DEFAULT_BRANCH, "0" * 32))
            self.assertFalse(home.exists())
            public = m.ensure_deploy_key(d)
            self.assertRegex(public, r"^ssh-ed25519 [A-Za-z0-9+/]{68}$")
            identity = home / m._KEY_FILE
            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(identity.stat().st_mode), 0o600)
            self.assertEqual(m.ensure_deploy_key(d), public)
            self.assertFalse((home / (m._KEY_FILE + ".pub")).exists())
            self.assertFalse(any(x.name.startswith(".key-") for x in home.iterdir()))
            identity.chmod(0o644)
            with self.assertRaisesRegex(m.RelayError, "unsafe_key_storage"):
                m.ensure_deploy_key(d)
            self.assertFalse(m.push_signal(d, "Owner/Repo", m.DEFAULT_BRANCH, "0" * 32))

    def test_symlink_key_dir_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "elsewhere").mkdir(mode=0o700)
            (p / m._KEY_DIR).symlink_to(p / "elsewhere", target_is_directory=True)
            with self.assertRaisesRegex(m.RelayError, "unsafe_key_storage"):
                m.ensure_deploy_key(p)


class GitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.d = Path(self.tmp.name)
        (d / "ha").mkdir()
        m.ensure_deploy_key(d / "ha")
        self.remote = d / "remote.git"
        self.start = d / "source"
        self.start.mkdir()
        self.git(d, "init", "--bare", str(self.remote))
        self.git(self.start, "init", "-b", m.DEFAULT_BRANCH)
        (self.start / "example.txt").write_text("fixture\n")
        self.git(self.start, "add", "example.txt")
        self.git(self.start, "commit", "-m", "Fixture")
        self.git(self.start, "push", self.remote.as_uri(), "HEAD:refs/heads/" + m.DEFAULT_BRANCH)
        self.git(self.start, "push", self.remote.as_uri(), "HEAD:refs/heads/main")
        self.initial = self.at(m.DEFAULT_BRANCH)

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, timeout=5,
            env={
                **m._runtime_env(cwd), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            },
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ).stdout.strip()

    def at(self, branch):
        return self.git(self.remote, "rev-parse", "refs/heads/" + branch)

    def send(self, nonce, branch=m.DEFAULT_BRANCH):
        env = m._git_env

        def local_env(*args):
            return dict(env(*args), GIT_ALLOW_PROTOCOL="file")

        with patch.object(m, "_remote", return_value=self.remote.as_uri()), patch.object(m, "_git_env", side_effect=local_env):
            return m.push_signal(self.d / "ha", "Fixture/Signal", branch, nonce)

    def test_only_relay_file_changes_on_signal_branch_and_retries_idempotently(self):
        self.assertTrue(self.send("1" * 32))
        a = self.at(m.DEFAULT_BRANCH)
        self.assertNotEqual(a, self.initial)
        self.assertEqual(self.git(self.remote, "rev-parse", a + "^"), self.initial)
        self.assertEqual(self.git(self.remote, "diff-tree", "--no-commit-id", "--name-only", "-r", a), m.SIGNAL_FILE)
        self.assertEqual(self.git(self.remote, "show", a + ":" + m.SIGNAL_FILE), "1" * 32)
        self.assertEqual(self.git(self.remote, "show", "-s", "--format=%B", a), "PhotoFrame wake")
        self.assertEqual(self.at("main"), self.initial)
        self.assertTrue(self.send("1" * 32))
        self.assertEqual(self.at(m.DEFAULT_BRANCH), a)
        self.assertTrue(self.send("2" * 32))
        self.assertEqual(self.git(self.remote, "rev-parse", self.at(m.DEFAULT_BRANCH) + "^"), a)

    def test_cannot_create_the_missing_branch(self):
        self.assertFalse(self.send("1" * 32, "pf-dot-not-seeded"))
        refs = self.git(self.remote, "for-each-ref", "--format=%(refname)", "refs/heads")
        self.assertNotIn("pf-dot-not-seeded", refs)

    def test_concurrent_new_head_is_never_overwritten(self):
        run = m._run

        def race(argv, **kwargs):
            if argv[:1] == ["git"] and "push" in argv:
                (self.start / "other").write_text("other\n")
                self.git(self.start, "add", "other")
                self.git(self.start, "commit", "-m", "Concurrent legitimate change")
                self.git(self.start, "push", self.remote.as_uri(), "HEAD:refs/heads/" + m.DEFAULT_BRANCH)
            return run(argv, **kwargs)

        with patch.object(m, "_run", side_effect=race):
            self.assertFalse(self.send("1" * 32))
        self.assertEqual(self.git(self.remote, "show", "-s", "--format=%s", self.at(m.DEFAULT_BRANCH)), "Concurrent legitimate change")


if __name__ == "__main__":
    unittest.main()
