"""Run offline JavaScript regressions in an installed headless browser."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import html
import re
from pathlib import Path
import shutil
import subprocess
import threading

import pytest


def installed_browser():
    candidates = [shutil.which("google-chrome"), shutil.which("chromium")]
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.environ.get(key):
            candidates.extend(str(Path(os.environ[key]) / relative) for relative in (
                "Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"))
    browser = next((p for p in candidates if p and Path(p).is_file()), None)
    if browser is None:
        pytest.skip("Chrome/Chromium/Edge is required for widget regression tests")
    return browser


@contextmanager
def local_pages(routes):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = self.path.split("?", 1)[0]
            if route not in routes:
                self.send_error(404)
                return
            content, mime = routes[route]
            body = content.encode("utf-8") if isinstance(content, str) else content
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_browser_page(tmp_path, routes):
    browser = installed_browser()
    with local_pages(routes) as url:
        result = subprocess.run([
            browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
            "--host-resolver-rules=MAP * 127.0.0.1,EXCLUDE localhost",
            f"--user-data-dir={tmp_path / 'browser-profile'}", "--virtual-time-budget=20000", "--dump-dom", url,
        ], capture_output=True, encoding="utf-8", errors="replace", timeout=40)
    assert result.returncode == 0, result.stderr
    match = re.search(r'<pre id="result">(.*?)</pre>', result.stdout, re.S)
    report = html.unescape(match.group(1)) if match else result.stdout[:1500]
    (tmp_path / "browser-dom.html").write_text(result.stdout, encoding="utf-8")
    assert report == "PASS", report + "\n" + result.stderr[-1500:]
