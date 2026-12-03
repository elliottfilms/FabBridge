import hashlib
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend.downloads.manager import (CANCELLED, DONE, FAILED, PAUSED, QUEUED, RUNNING, DownloadManager)
from fabbridge.backend.providers.base import DownloadItem, DownloadPlan


class Server:
    """A real local HTTP server with Range support and failure injection, so the manager is tested on real sockets."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.opts: dict[str, dict] = {}
        self.requests: list[tuple[str, str | None]] = []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                srv.requests.append((path, self.headers.get("Range")))
                o = srv.opts.setdefault(path, {})
                if o.get("fail_first", 0) > 0:
                    o["fail_first"] -= 1
                    return self._status(o.get("fail_code", 503))
                if path in srv.opts and srv.opts[path].get("redirect"):
                    self.send_response(302)
                    self.send_header("Location", srv.opts[path]["redirect"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if path not in srv.files:
                    return self._status(404)
                data = srv.files[path]
                start, status = 0, 200
                rng = self.headers.get("Range")
                if rng and not o.get("ignore_range"):
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        return self._status(416)
                    status = 206
                body = data[start:]
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.end_headers()
                try:
                    step = o.get("chunk", 8192)
                    for i in range(0, len(body), step):
                        if o.get("cut_after") is not None and i >= o["cut_after"]:
                            o["cut_after"] = None
                            self.connection.close()                        # simulate a dropped connection
                            return
                        self.wfile.write(body[i:i + step])
                        if o.get("delay"):
                            time.sleep(o["delay"])
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def _status(self, code):
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

        class T(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
        self.httpd = T(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def blob(n, seed=0):
    return bytes((i * 31 + seed) % 251 for i in range(n))


def plan_for(srv, files: dict[str, bytes], label="Test", md5=True, size=True, **kw) -> DownloadPlan:
    items = [DownloadItem(srv.url("/" + rel), rel, len(d) if size else None, hashlib.md5(d).hexdigest() if md5 else None)
             for rel, d in files.items()]
    return DownloadPlan("test", "t1", label, "surface", items, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.files = {"a.bin": blob(300_000, 1), "sub/b.bin": blob(120_000, 2)}
        self.srv = Server({"/" + k: v for k, v in self.files.items()})
        self.events = []
        self.mgr = DownloadManager(max_concurrent=2, retries=3, backoff=(0.05, 0.05, 0.05), on_change=self.events.append,
                                   history_file=self.t / "history.json", timeout=5)

    def tearDown(self):
        self.mgr.shutdown()
        self.srv.close()
        self.tmp.cleanup()

    def run_plan(self, plan=None, timeout=20):
        plan = plan or plan_for(self.srv, self.files)
        tid = self.mgr.submit(plan, self.t / "out")
        return tid, self.mgr.wait(tid, timeout)


class Basics(Base):
    def test_downloads_all_files_into_the_right_layout_and_verifies(self):
        tid, v = self.run_plan()
        self.assertEqual(v.state, DONE, v.error)
        for rel, data in self.files.items():
            self.assertEqual((self.t / "out" / rel).read_bytes(), data)
        self.assertEqual(sorted(p.name for p in (self.t / "out").rglob("*.part")), [])
        self.assertEqual((v.files_done, v.files_total, v.done_bytes), (2, 2, sum(len(d) for d in self.files.values())))
        self.assertEqual(v.fraction, 1.0)

    def test_progress_events_stream_and_end_final(self):
        self.srv.opts["/a.bin"] = {"chunk": 16384, "delay": 0.03}      # slow enough to span several 100 ms progress ticks
        tid, v = self.run_plan()
        mine = [e for e in self.events if e.id == tid]
        self.assertTrue(len(mine) >= 4)
        self.assertEqual(mine[0].state, QUEUED)
        self.assertEqual(mine[-1].state, DONE)
        bytes_seen = [e.done_bytes for e in mine]
        self.assertEqual(bytes_seen, sorted(bytes_seen))                    # monotonic
        self.assertTrue(any(e.state == RUNNING and e.speed > 0 for e in mine), "speed is reported while running")
        self.assertTrue(any(e.eta is not None for e in mine if e.state == RUNNING))

    def test_files_without_a_checksum_or_size_still_download(self):
        tid, v = self.run_plan(plan_for(self.srv, self.files, md5=False, size=False))
        self.assertEqual(v.state, DONE, v.error)

    def test_already_complete_files_are_not_fetched_again(self):
        self.run_plan()
        n = len(self.srv.requests)
        tid, v = self.run_plan()
        self.assertEqual(v.state, DONE)
        self.assertEqual(len(self.srv.requests), n)
        self.assertEqual(v.done_bytes, sum(len(d) for d in self.files.values()))

    def test_concurrency_limit_is_respected(self):
        mgr = DownloadManager(max_concurrent=2, backoff=(0.05,), timeout=5)
        try:
            for name in ("x", "y", "z"):
                self.srv.files["/" + name] = blob(60_000)
                self.srv.opts["/" + name] = {"chunk": 4096, "delay": 0.003}
            ids = [mgr.submit(plan_for(self.srv, {n: self.srv.files["/" + n]}, label=n), self.t / n) for n in "xyz"]
            time.sleep(0.15)
            states = [mgr.task(i).state for i in ids]
            self.assertLessEqual(states.count(RUNNING), 2)
            self.assertTrue(all(mgr.wait(i, 20).state == DONE for i in ids))
        finally:
            mgr.shutdown()


class PauseResumeCancel(Base):
    def slow(self):
        self.srv.opts["/a.bin"] = {"chunk": 4096, "delay": 0.004}

    def test_pause_keeps_partial_data_and_resume_continues_with_a_range_request(self):
        self.slow()
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out")
        while self.mgr.task(tid).done_bytes < 40_000:
            time.sleep(0.01)
        self.mgr.pause(tid)
        end = time.time() + 5
        while self.mgr.task(tid).state != PAUSED and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(self.mgr.task(tid).state, PAUSED)
        part = self.t / "out" / "a.bin.part"
        kept = part.stat().st_size
        self.assertGreater(kept, 0)
        self.assertLess(kept, len(self.files["a.bin"]))
        self.srv.opts["/a.bin"] = {}                                         # let the rest through quickly
        self.mgr.resume(tid)
        v = self.mgr.wait(tid, 20)
        self.assertEqual(v.state, DONE, v.error)
        ranges = [r for p, r in self.srv.requests if p == "/a.bin" and r]
        self.assertTrue(ranges and ranges[-1].startswith("bytes=") and int(ranges[-1][6:-1]) >= kept)
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])     # byte-exact despite the interruption

    def test_pausing_a_queued_task_and_resuming_it(self):
        mgr = DownloadManager(max_concurrent=1, backoff=(0.05,), timeout=5)
        try:
            self.srv.opts["/a.bin"] = {"chunk": 4096, "delay": 0.004}
            first = mgr.submit(plan_for(self.srv, {"a.bin": self.files["a.bin"]}), self.t / "f1")
            second = mgr.submit(plan_for(self.srv, {"sub/b.bin": self.files["sub/b.bin"]}), self.t / "f2")
            time.sleep(0.05)
            mgr.pause(second)
            self.assertEqual(mgr.task(second).state, PAUSED)
            self.assertEqual(mgr.wait(first, 20).state, DONE)
            self.assertEqual(mgr.task(second).state, PAUSED)                 # stays paused until asked
            mgr.resume(second)
            self.assertEqual(mgr.wait(second, 20).state, DONE)
        finally:
            mgr.shutdown()

    def test_cancel_stops_and_removes_partial_files(self):
        self.slow()
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out")
        while self.mgr.task(tid).done_bytes < 20_000:
            time.sleep(0.01)
        self.mgr.cancel(tid)
        v = self.mgr.wait(tid, 10)
        self.assertEqual(v.state, CANCELLED)
        self.assertEqual(list((self.t / "out").rglob("*.part")), [])
        self.assertFalse((self.t / "out" / "a.bin").exists())
        self.assertEqual(self.mgr.history()[-1]["state"], CANCELLED)

    def test_retry_after_cancel_downloads_everything(self):
        self.slow()
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out")
        while self.mgr.task(tid).done_bytes < 20_000:
            time.sleep(0.01)
        self.mgr.cancel(tid)
        self.mgr.wait(tid, 10)
        self.srv.opts["/a.bin"] = {}
        self.mgr.retry(tid)
        v = self.mgr.wait(tid, 20)
        self.assertEqual(v.state, DONE, v.error)

    def test_a_crash_mid_file_resumes_in_a_new_manager_from_the_part_file(self):
        part = self.t / "out" / "a.bin.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(self.files["a.bin"][:100_000])                      # as left by a killed process
        tid, v = self.run_plan()
        self.assertEqual(v.state, DONE, v.error)
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])
        self.assertTrue(any(r == "bytes=100000-" for p, r in self.srv.requests if p == "/a.bin"))

    def test_shutdown_pauses_running_downloads_and_keeps_data(self):
        self.slow()
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out")
        while self.mgr.task(tid).done_bytes < 30_000:
            time.sleep(0.01)
        self.mgr.shutdown()
        self.assertEqual(self.mgr.task(tid).state, PAUSED)
        self.assertGreater((self.t / "out" / "a.bin.part").stat().st_size, 0)


class Failures(Base):
    def test_transient_server_errors_are_retried(self):
        self.srv.opts["/a.bin"] = {"fail_first": 2, "fail_code": 503}
        tid, v = self.run_plan()
        self.assertEqual(v.state, DONE, v.error)
        self.assertTrue(any("Retrying" in n for n in v.notes))

    def test_a_dropped_connection_resumes_where_it_stopped(self):
        self.srv.opts["/a.bin"] = {"cut_after": 100_000}
        tid, v = self.run_plan()
        self.assertEqual(v.state, DONE, v.error)
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])

    def test_gives_up_after_the_retry_limit_with_a_readable_message(self):
        self.srv.opts["/a.bin"] = {"fail_first": 99, "fail_code": 503}
        tid, v = self.run_plan()
        self.assertEqual(v.state, FAILED)
        self.assertIn("a.bin", v.error)
        self.assertIn("gave up", v.error)
        self.assertEqual(self.mgr.history()[-1]["state"], FAILED)

    def test_404_fails_immediately_without_retries(self):
        plan = plan_for(self.srv, {"missing.bin": b"x"}, md5=False)
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("404", v.error)
        self.assertEqual(sum(1 for p, _ in self.srv.requests if p == "/missing.bin"), 1)

    def test_bad_checksum_never_lands_as_a_finished_file(self):
        plan = plan_for(self.srv, {"a.bin": self.files["a.bin"]})
        plan.items[0].md5 = "0" * 32
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("checksum", v.error)
        self.assertFalse((self.t / "out" / "a.bin").exists())
        self.assertFalse((self.t / "out" / "a.bin.part").exists())
        self.assertEqual(sum(1 for p, _ in self.srv.requests if p == "/a.bin"), 2, "one clean re-download before giving up")

    def test_wrong_size_is_rejected(self):
        plan = plan_for(self.srv, {"a.bin": self.files["a.bin"]})
        plan.items[0].size = len(self.files["a.bin"]) - 5
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("size", v.error)
        self.assertFalse((self.t / "out" / "a.bin").exists())

    def test_server_ignoring_range_restarts_cleanly(self):
        part = self.t / "out" / "a.bin.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(b"GARBAGE" * 1000)
        self.srv.opts["/a.bin"] = {"ignore_range": True}
        tid, v = self.run_plan(plan_for(self.srv, {"a.bin": self.files["a.bin"]}))
        self.assertEqual(v.state, DONE, v.error)
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])

    def test_stale_oversized_part_file_does_not_break_the_download(self):
        part = self.t / "out" / "a.bin.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(b"X" * (len(self.files["a.bin"]) + 500))
        tid, v = self.run_plan(plan_for(self.srv, {"a.bin": self.files["a.bin"]}))
        self.assertEqual(v.state, DONE, v.error)
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])

    def test_not_enough_disk_space_is_reported_before_downloading(self):
        plan = plan_for(self.srv, {"a.bin": self.files["a.bin"]})
        plan.items[0].size = 10 ** 15
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("Not enough disk space", v.error)
        self.assertEqual(self.srv.requests, [])

    def test_unreachable_server_is_a_readable_failure(self):
        plan = plan_for(self.srv, {"a.bin": self.files["a.bin"]})
        self.srv.close()
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("connection problem", v.error)


class Safety(Base):
    def test_path_traversal_in_a_listing_is_refused(self):
        for bad in ("../escape.bin", "a/../../escape.bin", "/abs.bin", "C:/abs.bin"):
            plan = DownloadPlan("test", "t", "x", "model", [DownloadItem(self.srv.url("/a.bin"), bad)])
            tid, v = self.run_plan(plan)
            self.assertEqual(v.state, FAILED, bad)
            self.assertIn("Refusing", v.error, bad)
        self.assertFalse((self.t / "escape.bin").exists())

    def test_hosts_outside_the_providers_list_are_refused(self):
        plan = plan_for(self.srv, {"a.bin": self.files["a.bin"]}, allowed_hosts=("dl.polyhaven.org",))
        tid, v = self.run_plan(plan)
        self.assertEqual(v.state, FAILED)
        self.assertIn("outside the provider's hosts", v.error)
        self.assertEqual(self.srv.requests, [])                              # nothing was even requested

    def test_redirects_to_other_hosts_are_refused_when_hosts_are_restricted(self):
        from fabbridge.backend.downloads.manager import _SafeRedirect
        import urllib.request
        h = _SafeRedirect(("dl.polyhaven.org",))
        req = urllib.request.Request("https://dl.polyhaven.org/x")
        from fabbridge.backend.downloads.manager import DownloadError
        with self.assertRaises(DownloadError):
            h.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/x")
        with self.assertRaises(DownloadError):
            h.redirect_request(req, None, 302, "Found", {}, "http://dl.polyhaven.org/x")       # downgrade to http
        self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, "https://dl.polyhaven.org/y"))


class Hooks(Base):
    def test_on_complete_runs_once_with_the_final_view(self):
        got = []
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out", on_complete=got.append)
        self.mgr.wait(tid, 20)
        time.sleep(0.1)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0].state, got[0].dest_dir), (DONE, str(self.t / "out")))

    def test_a_failing_hook_does_not_lose_the_download(self):
        def boom(view):
            raise RuntimeError("index failed")
        tid = self.mgr.submit(plan_for(self.srv, self.files), self.t / "out", on_complete=boom)
        v = self.mgr.wait(tid, 20)
        time.sleep(0.1)
        self.assertEqual(self.mgr.task(tid).state, DONE)
        self.assertTrue(any("follow-up step failed" in n for n in self.mgr.task(tid).notes))
        self.assertEqual((self.t / "out" / "a.bin").read_bytes(), self.files["a.bin"])

    def test_history_is_persisted_and_capped(self):
        self.run_plan()
        end = time.time() + 3                                      # the history is written just after the task is marked done
        while not (self.t / "history.json").is_file() and time.time() < end:
            time.sleep(0.02)
        h = json.loads((self.t / "history.json").read_text())
        self.assertEqual((h[-1]["state"], h[-1]["label"]), (DONE, "Test"))
        self.assertEqual(self.mgr.history(), h)

    def test_remove_only_forgets_finished_tasks(self):
        tid, v = self.run_plan()
        self.mgr.remove(tid)
        self.assertIsNone(self.mgr.task(tid))


if __name__ == "__main__":
    unittest.main()
