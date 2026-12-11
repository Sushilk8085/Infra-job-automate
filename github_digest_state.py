"""Persist only the job SQLite state on a dedicated private GitHub ref."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

STATE_REF = "refs/heads/job-digest-state"
STATE_FILE = "digest.sqlite3"
MAX_STATE_SIZE = 45 * 1024 * 1024


def git(*args, env=None, valid=(0,)):
    result = subprocess.run(["git", *args], env=env, check=False, capture_output=True, timeout=90)
    if result.returncode not in valid:
        # Git stderr can include a remote URL. Do not put it into digest logs.
        raise RuntimeError(f"GitHub digest state: git {args[0]} failed ({result.returncode})")
    return result


def sha(value):
    oid = value.decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{40}", oid):
        raise RuntimeError("Invalid GitHub digest state object id")
    return oid


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def verify_db(path):
    if not 0 < path.stat().st_size <= MAX_STATE_SIZE:
        raise RuntimeError("Unexpected GitHub digest database size")
    with closing(readonly(path)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("GitHub digest database failed integrity check")
        conn.execute("SELECT source, job_id FROM jobs LIMIT 0")


class GitHubDigestState:
    def __init__(self, db_path):
        self.db = Path(db_path)
        self.tip = None
        self.restored = False

    def remote_tip(self):
        result = git("ls-remote", "--exit-code", "--refs", "origin", STATE_REF, valid=(0, 2))
        if result.returncode == 2:
            return None
        fields = result.stdout.strip().split()
        if len(fields) != 2 or fields[1].decode() != STATE_REF:
            raise RuntimeError("Unexpected response for GitHub digest state ref")
        return sha(fields[0])

    def restore(self):
        self.tip = self.remote_tip()
        if self.tip:
            git("fetch", "--no-tags", "origin", STATE_REF)
            if sha(git("rev-parse", "FETCH_HEAD").stdout) != self.tip:
                raise RuntimeError("GitHub digest state changed while restoring")
            obj = f"{self.tip}:{STATE_FILE}"
            if not 0 < int(git("cat-file", "-s", obj).stdout) <= MAX_STATE_SIZE:
                raise RuntimeError("Unexpected GitHub digest database size")
            with tempfile.TemporaryDirectory(dir=self.db.parent) as tmp:
                snapshot = Path(tmp) / STATE_FILE
                snapshot.write_bytes(git("show", obj).stdout)
                verify_db(snapshot)
                if any(Path(f"{self.db}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal")):
                    raise RuntimeError("Refusing to overwrite an active local digest DB")
                os.replace(snapshot, self.db)
        self.restored = True
        return bool(self.tip)

    def publish(self):
        if not self.restored:
            raise RuntimeError("GitHub digest state must be restored before publishing")
        if self.remote_tip() != self.tip:
            raise RuntimeError("GitHub digest state moved; no email sent")
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / STATE_FILE
            with closing(readonly(self.db)) as local, closing(sqlite3.connect(snapshot)) as backup:
                local.backup(backup)
            verify_db(snapshot)
            blob = sha(git("hash-object", "-w", str(snapshot)).stdout)
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index"),
                   "GIT_AUTHOR_NAME": "github-actions[bot]",
                   "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
                   "GIT_COMMITTER_NAME": "github-actions[bot]",
                   "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com"}
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{STATE_FILE}", env=env)
            tree = sha(git("write-tree", env=env).stdout)
            if self.tip and sha(git("rev-parse", f"{self.tip}^{{tree}}").stdout) == tree:
                return self.tip
            parent = ("-p", self.tip) if self.tip else ()
            commit = sha(git("commit-tree", tree, *parent, "-m", "Save job digest history", env=env).stdout)
            git("push", "origin", f"{commit}:{STATE_REF}")
            return commit
