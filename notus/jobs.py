"""Background jobs for Notus Link: the phone hands over a chat request, the PC generates the answer on its own
(even if the phone goes to sleep or loses Wi-Fi) and the phone fetches the result later.

    POST /api/jobs                      body = chat-completions request  ->  202 {"id": ..., "status": "queued"}
    GET  /api/jobs/<id>?c=<n>&r=<n>&wait=<sec>   long poll: new answer / reasoning text since n characters
    POST /api/jobs/<id>/cancel
    GET  /api/jobs

Standard library only (no Qt). Used by gateway.py.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import uuid

KEEP_SECONDS = 3 * 3600          # finished jobs stay available for the phone this long
KEEP_MAX = 40
MAX_WAIT = 30.0
FINAL = ("done", "error", "cancelled")


class Job:
    def __init__(self, body: dict, client: str) -> None:
        self.id = uuid.uuid4().hex[:16]
        self.body = body
        self.model = body.get("model")
        self.client = client
        self.status = "queued"            # queued | running | done | error | cancelled
        self.content = ""
        self.reasoning = ""
        self.error = ""
        self.pieces = 0
        self.created = time.time()
        self.started = 0.0
        self.finished = 0.0
        self.cancel_requested = False
        self.sock: socket.socket | None = None        # connection to the model backend (to cut it on cancel)

    @property
    def final(self) -> bool:
        return self.status in FINAL


class JobManager:
    def __init__(self, gateway) -> None:
        self.gw = gateway
        self._jobs: dict[str, Job] = {}
        self._cond = threading.Condition()
        self._gen = threading.Semaphore(1)      # one generation at a time; the others show "queued"

    # ---- public -----------------------------------------------------------
    def submit(self, body: dict, client: str) -> Job:
        job = Job(body, client)
        with self._cond:
            self._cleanup()
            self._jobs[job.id] = job
        threading.Thread(target=self._run, args=(job,), name="notus-job", daemon=True).start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._cond:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        self._cancel(job)
        return True

    def cancel_all(self) -> int:
        with self._cond:
            live = [j for j in self._jobs.values() if not j.final]
        for j in live:
            self._cancel(j)
        return len(live)

    def running_count(self) -> int:
        with self._cond:
            return sum(1 for j in self._jobs.values() if not j.final)

    def generating_count(self) -> int:
        with self._cond:
            return sum(1 for j in self._jobs.values() if j.status == "running")

    def listing(self) -> list[dict]:
        with self._cond:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)
            return [{"id": j.id, "status": j.status, "created": int(j.created), "model": j.model, "chars": len(j.content)} for j in jobs]

    def snapshot(self, job: Job, c: int = 0, r: int = 0, wait: float = 0.0) -> dict:
        """State of a job with the text that arrived after the first `c` answer / `r` reasoning characters.
        With wait > 0 it blocks (long poll) until something new arrives or the job ends."""
        deadline = time.time() + min(max(wait, 0.0), MAX_WAIT)
        with self._cond:
            while not job.final and len(job.content) <= c and len(job.reasoning) <= r:
                left = deadline - time.time()
                if left <= 0:
                    break
                self._cond.wait(left)
            end = job.finished or time.time()
            return {
                "id": job.id, "status": job.status, "done": job.final,
                "content": job.content[c:], "reasoning": job.reasoning[r:],
                "c": len(job.content), "r": len(job.reasoning),
                "error": job.error, "tokens": job.pieces,
                "elapsed": round(max(0.0, end - (job.started or job.created)), 1),
            }

    # ---- internals ----------------------------------------------------------
    def _cleanup(self) -> None:
        now = time.time()
        for jid in [k for k, j in self._jobs.items() if j.final and now - j.finished > KEEP_SECONDS]:
            del self._jobs[jid]
        finished = sorted((j for j in self._jobs.values() if j.final), key=lambda j: j.finished)
        for j in finished[:max(0, len(finished) - KEEP_MAX)]:
            self._jobs.pop(j.id, None)

    def _cancel(self, job: Job) -> None:
        job.cancel_requested = True
        sock = job.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)            # wakes the worker blocked on the backend
            except OSError:
                pass
        with self._cond:
            if job.status == "queued":
                self._finish(job, "cancelled")

    def _finish(self, job: Job, status: str, error: str = "") -> None:
        """Caller holds the condition lock."""
        if job.final:
            return
        job.status, job.error, job.finished = status, error, time.time()
        self._cond.notify_all()

    def _set(self, job: Job, status: str, error: str = "") -> None:
        with self._cond:
            self._finish(job, status, error)

    def _feed(self, job: Job, line: bytes) -> bool:
        """One line of the backend's event stream. Returns False when the backend reported an error."""
        line = line.strip()
        if not line.startswith(b"data:"):
            return True
        data = line[5:].strip()
        if not data or data == b"[DONE]":
            return True
        try:
            obj = json.loads(data)
        except ValueError:
            return True
        err = obj.get("error") if isinstance(obj, dict) else None
        if err:
            self._set(job, "error", str(err.get("message", err)) if isinstance(err, dict) else str(err))
            return False
        try:
            delta = obj["choices"][0]["delta"]
        except (KeyError, IndexError, TypeError):
            return True
        content, reasoning = delta.get("content") or "", delta.get("reasoning_content") or ""
        if content or reasoning:
            with self._cond:
                job.content += content
                job.reasoning += reasoning
                if content:
                    job.pieces += 1
                self._cond.notify_all()
        return True

    def _run(self, job: Job) -> None:
        gw = self.gw
        with self._gen:
            if job.final or job.cancel_requested:
                self._set(job, "cancelled")
                return
            conn = None
            try:
                port, err = gw.controller.ensure_model(job.model, gw.allow_switch, gw.autoload, 900.0)
                if job.cancel_requested:
                    self._set(job, "cancelled")
                    return
                if port is None:
                    self._set(job, "error", err)
                    return
                with self._cond:
                    job.status, job.started = "running", time.time()
                    self._cond.notify_all()
                gw.controller.touch()
                gw._note(job.client)
                body = dict(job.body)
                body["stream"] = True
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3600)
                conn.connect()
                job.sock = conn.sock
                conn.request("POST", "/v1/chat/completions", json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
                resp = conn.getresponse()
                if resp.status != 200:
                    text = resp.read().decode("utf-8", "replace")
                    try:
                        msg = json.loads(text)["error"]["message"]
                    except (ValueError, KeyError, TypeError):
                        msg = "the model backend answered HTTP %d" % resp.status
                    self._set(job, "error", msg)
                    return
                buf = b""
                ok = True
                while ok:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while ok and b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        ok = self._feed(job, line)
                if ok:
                    self._set(job, "cancelled" if job.cancel_requested else "done")
            except (OSError, http.client.HTTPException) as e:
                if job.cancel_requested:
                    self._set(job, "cancelled")
                else:
                    self._set(job, "error", "The model on the computer stopped while answering (%s)." % e)
            finally:
                job.sock = None
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass
                if not job.final:
                    self._set(job, "error", "unexpected end")
