"""An asyncio loop on a background thread that owns the Runner."""
import asyncio
import threading

from .runner import Runner


class Worker:
    def __init__(self, emit, store, vault, runner: Runner | None = None):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.emit = emit
        self.runner = runner or Runner(emit, store, vault)
        self.runner.emit = emit
        self.future = None
        self._start_lock = threading.Lock()   # two requests at once must never start two runs

    def busy(self):
        return self.future is not None and not self.future.done()

    def start(self, url, dry, before=None):
        """Start a run unless one is going. Returns False when busy. before() runs under the lock, just before."""
        with self._start_lock:
            if self.busy():
                return False
            if before:
                before()
            self.future = asyncio.run_coroutine_threadsafe(self.runner.run(url, dry), self.loop)

        def finished(fut):
            try:
                outcome = fut.result()
            except Exception as e:  # run() catches everything; this is a last resort
                outcome = f"error: {e}"
            self.emit({"type": "finished", "outcome": outcome})
        self.future.add_done_callback(finished)
        return True

    def resume(self):
        self.loop.call_soon_threadsafe(self.runner.resume)

    def stop(self):
        self.loop.call_soon_threadsafe(self.runner.stop)

    def park(self):
        self.loop.call_soon_threadsafe(self.runner.park)

    def teach(self, row_id, frame, question, instruction):
        fut = asyncio.run_coroutine_threadsafe(self.runner.teach(row_id, frame, question, instruction), self.loop)
        return fut.result(timeout=200)

    def show_run(self, url):
        fut = asyncio.run_coroutine_threadsafe(self.runner.show_run(url), self.loop)
        return fut.result(timeout=15)

    def close_run(self, urls):
        fut = asyncio.run_coroutine_threadsafe(self.runner.close_run(urls, busy=self.busy()), self.loop)
        return fut.result(timeout=15)

    def linkedin_signed(self, term, hours, remote):
        """The user's signed-in LinkedIn search for one keyword: (rows, trouble). See linkedin_signed.py."""
        from . import linkedin_signed
        fut = asyncio.run_coroutine_threadsafe(
            linkedin_signed.search(self.runner, term, hours, remote, busy=self.busy), self.loop)
        return fut.result(timeout=140)

    def close(self):
        fut = asyncio.run_coroutine_threadsafe(self.runner.shutdown(), self.loop)
        try:
            fut.result(timeout=10)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
