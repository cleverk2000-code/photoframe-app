"""PhotoFrame -> GitHub signal transport. No note data is ever sent."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import tempfile
import time


# GitHub's published host key, not a key learned from the connection:
# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
GITHUB_HOST_KEY = (
    "github.com ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
)
SIGNAL_FILE = "photoframe-dot-wake.txt"
DEFAULT_BRANCH = "photoframe-dot-wake"
_KEY_DIR = ".photoframe-dot-relay"
_KEY_FILE = "deploy_ed25519"
_JOB_LIMIT_SECONDS = 24.0
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
_REPO = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,98}\Z")
_BRANCH = re.compile(r"(?:photoframe|pf)-dot-[a-z0-9](?:[a-z0-9-]{0,44}[a-z0-9])?\Z")
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_PUBLIC = re.compile(rb"ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [^\r\n]*)?\n?\Z")
_OID = re.compile(rb"[0-9a-f]{40}\n?\Z")


class RelayError(RuntimeError):
    """Short, nonsecret error code only."""


def validate_target(repository, branch=DEFAULT_BRANCH):
    """Return canonical repo/ref or fail closed; input is saved admin config."""
    if not isinstance(repository, str) or not isinstance(branch, str):
        raise RelayError("invalid_target")
    parts = repository.split("/")
    if (len(parts) != 2 or not _OWNER.fullmatch(parts[0])
            or not _REPO.fullmatch(parts[1]) or parts[1].endswith(".git")
            or not _BRANCH.fullmatch(branch)):
        raise RelayError("invalid_target")
    return repository, branch


def _runtime_env(home):
    # Drop parent SSH agents, git overrides, proxy variables and all HA secrets.
    return {
        "PATH": os.defpath + ":/usr/local/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "LANG": "C",
        "LC_ALL": "C",
    }


def _run(argv, *, cwd, env, deadline, data=None, output=False):
    timeout = deadline - time.monotonic()
    if timeout <= 0:
        raise RelayError("timed_out")
    try:
        p = subprocess.Popen(
            argv, cwd=cwd, env=env, close_fds=True, start_new_session=True,
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if output else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise RelayError("tool_unavailable") from None
    try:
        result, _ = p.communicate(input=data, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.communicate()
        raise RelayError("timed_out") from None
    if p.returncode:
        raise RelayError("command_failed")
    return result


def _checked_mode(info, isdir=False):
    allowed = stat.S_ISDIR if isdir else stat.S_ISREG
    if not allowed(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RelayError("unsafe_key_storage")


def _key_directory(data_dir, create):
    path = Path(data_dir) / _KEY_DIR
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    _checked_mode(path.lstat(), isdir=True)
    return path


@contextmanager
def _held_lock(path):
    fd = os.open(
        path / "lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600,
    )
    try:
        _checked_mode(os.fstat(fd))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RelayError("already_running") from None
        yield
    finally:
        os.close(fd)


def _public(key, home, deadline):
    _checked_mode(key.lstat())
    line = _run(
        ["ssh-keygen", "-y", "-f", str(key)], cwd=home,
        env=_runtime_env(home), deadline=deadline, output=True,
    )
    m = _PUBLIC.fullmatch(line)
    if not m:
        raise RelayError("unexpected_key_type")
    return "ssh-ed25519 " + m[1].decode("ascii")


def ensure_deploy_key(data_dir):
    """Return the public key; generate once on an explicit admin setup action."""
    deadline = time.monotonic() + 10
    try:
        home = _key_directory(data_dir, True)
        key = home / _KEY_FILE
        with _held_lock(home):
            if key.exists() or key.is_symlink():
                return _public(key, home, deadline)
            with tempfile.TemporaryDirectory(prefix=".key-", dir=home) as d:
                tempkey = Path(d) / "new"
                _run(
                    ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                     "photoframe-dot-wake", "-f", str(tempkey)],
                    cwd=d, env=_runtime_env(d), deadline=deadline,
                )
                pub = _public(tempkey, d, deadline)
                os.replace(tempkey, key)
                return pub
    except (OSError, ValueError):
        raise RelayError("key_unavailable") from None


def _remote(repository):
    return "ssh://git@github.com/" + repository + ".git"


def _git_env(home, identity):
    known = Path(home) / "known_hosts"
    known.write_text(GITHUB_HOST_KEY + "\n", encoding="ascii")
    ssh = [
        "ssh", "-F", "/dev/null",
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
        "-o", "ConnectionAttempts=1", "-o", "ServerAliveInterval=3",
        "-o", "ServerAliveCountMax=1", "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no", "-o", "IdentityAgent=none",
        "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no", "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile=" + str(known),
        "-i", str(identity),
    ]
    return {
        **_runtime_env(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "ssh",
        "GIT_SSH_COMMAND": shlex.join(ssh),
        "GIT_AUTHOR_NAME": "PhotoFrame relay",
        "GIT_COMMITTER_NAME": "PhotoFrame relay",
        "GIT_AUTHOR_EMAIL": "photoframe-relay@users.noreply.github.com",
        "GIT_COMMITTER_EMAIL": "photoframe-relay@users.noreply.github.com",
    }


def _git_signal(d, identity, repository, branch, nonce, deadline):
    env = _git_env(d, identity)

    def git(*args, data=None, output=False):
        return _run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", *args],
            cwd=d, env=env, deadline=deadline, data=data, output=output,
        )

    def oid(*args, data=None):
        raw = git(*args, data=data, output=True)
        if not _OID.fullmatch(raw):
            raise RelayError("unexpected_git_object")
        return raw.strip().decode("ascii")

    remote = _remote(repository)
    ref = "refs/heads/" + branch
    git("init", "--bare", "--quiet", "--template=")
    # Only an existing signal branch is accepted. No checkout, hooks, or filters.
    git("fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", remote, ref)
    parent = oid("rev-parse", "--verify", "FETCH_HEAD^{commit}")
    old_tree = oid("rev-parse", "--verify", parent + "^{tree}")
    git("read-tree", parent)
    blob = oid("hash-object", "-w", "--stdin", data=(nonce + "\n").encode("ascii"))
    git("update-index", "--add", "--cacheinfo", "100644," + blob + "," + SIGNAL_FILE)
    new_tree = oid("write-tree")
    if old_tree == new_tree:
        return True
    tip = oid("commit-tree", new_tree, "-p", parent, data=b"PhotoFrame wake\n")
    # A simultaneous update fails harmlessly: this is strictly fast-forward.
    git("push", "--quiet", "--no-verify", remote, tip + ":" + ref)
    return True


def push_signal(data_dir, repository, branch, nonce):
    """One bounded attempt; call in a separate background worker, not an HTTP handler.

    True means the configured branch has this nonce (push or same-head dedupe),
    not that Dot woke. False is safe to retry with the same nonce and bounded backoff.
    """
    if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        return False
    try:
        repository, branch = validate_target(repository, branch)
        home = _key_directory(data_dir, False)
        identity = home / _KEY_FILE
        deadline = time.monotonic() + _JOB_LIMIT_SECONDS
        with _held_lock(home):
            _checked_mode(identity.lstat())
            with tempfile.TemporaryDirectory(prefix="photoframe-dot-") as d:
                return _git_signal(d, identity, repository, branch, nonce, deadline)
    except (OSError, RelayError, ValueError):
        return False
