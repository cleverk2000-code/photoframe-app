"""Private durable jobs. Only random identifiers are passed to the signal transport."""
from datetime import timedelta
from pathlib import Path
import json, os, re, secrets, threading
from control import parse_ts

KINDS = {"kids", "art", "probe"}
OUTCOMES = {"done", "no_updates", "failed"}
NONCE = re.compile(r"[a-f0-9]{32}")

class DotQueue:
    def __init__(self, folder):
        self.path = Path(folder) / "dot-queue.json"
        self.lock = threading.RLock()
        try:
            data = json.loads(self.path.read_text())
            self.jobs = data if isinstance(data, list) else []
        except (OSError, ValueError):
            self.jobs = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.jobs, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, self.path)

    def _expire(self, now):
        changed = False
        for job in self.jobs:
            if job["status"] in OUTCOMES:
                continue
            if now >= parse_ts(job["created"]) + timedelta(hours=3):
                job["status"] = "failed"
                changed = True
        if changed:
            self._save()

    def enqueue(self, kind, now, daily=None):
        if kind not in KINDS:
            raise ValueError("요청 종류가 올바르지 않습니다.")
        with self.lock:
            self._expire(now)
            for job in reversed(self.jobs):
                if job["kind"] == kind and ((daily and job.get("daily") == daily) or job["status"] not in OUTCOMES):
                    return self._view(job)
            active = [x for x in self.jobs if x["status"] not in OUTCOMES]
            if len(active) >= len(KINDS):
                raise ValueError("이미 요청을 처리 중입니다.")
            job = {"id": secrets.token_hex(16), "kind": kind, "status": "queued",
                   "created": now.isoformat(), "daily": daily, "attempts": 0}
            self.jobs = self.jobs[-23:] + [job]
            self._save()
            return self._view(job)

    def _view(self, row):
        return {k: row[k] for k in ("id", "kind", "status", "created")}

    def public_state(self, now):
        with self.lock:
            self._expire(now)
            return {r["kind"]: self._view(r) for r in self.jobs if r["kind"] != "probe"}

    def next_signal(self, now):
        with self.lock:
            self._expire(now)
            for row in self.jobs:
                if row["status"] not in ("queued", "signalled"):
                    continue
                if row.get("retry_at") and now < parse_ts(row["retry_at"]):
                    continue
                if row["attempts"] >= 3:
                    row["status"] = "failed"
                    self._save()
                    continue
                row["attempts"] += 1
                row["retry_at"] = (now + timedelta(minutes=5)).isoformat()
                self._save()
                return row["id"]
        return None

    def signalled(self, nonce, success):
        with self.lock:
            for row in self.jobs:
                if row["id"] == nonce and row["status"] == "queued" and success:
                    row["status"] = "signalled"
                    self._save()
                    return

    def claim(self, nonce, now):
        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            raise ValueError("요청 번호가 올바르지 않습니다.")
        with self.lock:
            self._expire(now)
            row = next((r for r in self.jobs if r["id"] == nonce), None)
            if not row or row["status"] not in ("queued", "signalled") or row["attempts"] == 0:
                return {"status": "ignored"}
            row["status"] = "running"
            self._save()
            return self._view(row)

    def finish(self, nonce, status):
        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce) or status not in OUTCOMES:
            raise ValueError("처리 결과가 올바르지 않습니다.")
        with self.lock:
            row = next((r for r in self.jobs if r["id"] == nonce), None)
            if not row or row["status"] != "running":
                return {"status": "ignored"}
            row["status"] = status
            self._save()
            return self._view(row)
