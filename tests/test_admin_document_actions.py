"""Exercise document delete buttons in an installed headless browser."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


def test_document_titles_are_data_in_delete_buttons(tmp_path):
    candidates = [shutil.which("google-chrome"), shutil.which("chromium")]
    for root in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.environ.get(root):
            candidates.extend(
                str(Path(os.environ[root]) / relative)
                for relative in (
                    "Google/Chrome/Application/chrome.exe",
                    "Microsoft/Edge/Application/msedge.exe",
                )
            )
    browser = next((path for path in candidates if path and Path(path).is_file()), None)
    if browser is None:
        pytest.skip("Chrome or Chromium is required for the Admin DOM regression test")

    source = (Path(__file__).resolve().parents[1] / "static/js/admin.js").read_text(encoding="utf-8")
    functions = []
    for name in ("renderDocumentsTable", "escapeHtml"):
        match = re.search(rf"^function {name}\([^\n]*\) \{{.*?^\}}", source, re.M | re.S)
        assert match, f"Missing Admin function: {name}"
        functions.append(match.group())

    script = "\n".join(functions) + "\n" + r"""
const selectedDocIds = new Set();
const syncSelectAllState = () => {};
const updateBulkActionBar = () => {};
const calls = [];
const deleteDocument = (...args) => calls.push(args);
const titles = ["Policy's guide", "');window.titleExecuted=true;//", '<img src=x onerror="window.titleExecuted=true">'];
const docs = titles.map((title, i) => ({ id: String(i), title, status: 'active', topic: 'Policy' }));
function check(condition, message) { if (!condition) throw new Error(message); }
try {
  // Compile the whole production script as well as exercising the render functions.
  new Function(PRODUCTION_SOURCE);
  renderDocumentsTable(docs);
  const buttons = [...document.querySelectorAll('.btn-delete')];
  check(buttons.length === docs.length, 'Missing delete buttons');
  buttons.forEach((button, i) => {
    check(!button.hasAttribute('onclick'), 'Inline JavaScript handler found');
    button.click();
    check(calls[i][0] === docs[i].id, 'Wrong document ID');
    check(calls[i][1] === docs[i].title, 'Document title changed');
    check(calls[i][2] === button, 'Wrong button reference');
  });
  check(!window.titleExecuted, 'Title executed as JavaScript');
  check(!document.querySelector('#documentsTableBody img'), 'Title rendered as HTML');
  document.getElementById('tableSearchInput').value = titles[1];
  renderDocumentsTable(docs);
  document.querySelector('.btn-delete').click();
  check(calls.at(-1)[0] === docs[1].id, 'Filtered button selected the wrong document');
  document.getElementById('result').textContent = 'PASS';
} catch (error) {
  document.getElementById('result').textContent = 'FAIL: ' + error.message;
}
"""
    script = "const PRODUCTION_SOURCE = " + json.dumps(source) + ";\n" + script
    (tmp_path / "probe.js").write_text(script, encoding="utf-8")
    page = tmp_path / "probe.html"
    page.write_text(
        '<!doctype html><meta charset="utf-8"><input id="tableSearchInput">'
        '<select id="topicFilter"><option value=""></option></select>'
        '<select id="statusFilter"><option value=""></option></select>'
        '<span id="documentCountLabel"></span><table><tbody id="documentsTableBody"></tbody></table>'
        '<pre id="result">PENDING</pre><script src="probe.js"></script>',
        encoding="utf-8",
    )
    result = subprocess.run(
        [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
         f"--user-data-dir={tmp_path / 'browser-profile'}", "--dump-dom", page.as_uri()],
        capture_output=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert '<pre id="result">PASS</pre>' in result.stdout, result.stdout + result.stderr
