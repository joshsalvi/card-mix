"""Background jobs in threads. One job of a kind at a time."""
import logging
import threading
import time
import uuid

log = logging.getLogger("cardmix")
_jobs: dict[str, "Job"] = {}
_lock = threading.Lock()


class UserError(Exception):
    """A message meant for the person using the page."""


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, kind):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.state = "running"
        self.done = 0
        self.total = 0
        self.message = ""
        self.warnings: list[str] = []
        self.result = None
        self.error = ""
        self.started = time.time()
        self.ended = 0.0
        self.stop = threading.Event()

    def step(self, message=None, done=None, total=None):
        if self.stop.is_set():
            raise Cancelled
        if message is not None:
            self.message = message
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total

    def view(self):
        return {k: getattr(self, k) for k in
                ("id", "kind", "state", "done", "total", "message", "warnings", "result", "error")}


def start(kind, fn, *args) -> Job:
    with _lock:
        for j in _jobs.values():
            if j.kind == kind and j.state == "running":
                raise UserError({"scan": "A library scan is already running.",
                                 "icons": "Icons are already being drawn.",
                                 "icon": "One icon is still being drawn. Wait a moment.",
                                 "match": "Icons are already being looked up.",
                                 "export": "A download is already being prepared.",
                                 "yoto": "A Yoto upload is already running."}.get(kind, "Already running."))
        for k in [k for k, j in _jobs.items() if j.ended and time.time() - j.ended > 86400]:
            del _jobs[k]
        job = Job(kind)
        _jobs[job.id] = job

    def run():
        try:
            job.result = fn(job, *args)
            job.state = "done"
        except Cancelled:
            job.state = "cancelled"
        except UserError as e:
            job.state, job.error = "failed", str(e)
        except Exception as e:  # noqa: BLE001
            log.exception("job %s failed", kind)
            job.state, job.error = "failed", f"{type(e).__name__}: {e}"
        finally:
            job.ended = time.time()

    threading.Thread(target=run, daemon=True, name=kind).start()
    return job


def get(job_id):
    return _jobs.get(job_id)


def running(kind):
    return next((j for j in _jobs.values() if j.kind == kind and j.state == "running"), None)
