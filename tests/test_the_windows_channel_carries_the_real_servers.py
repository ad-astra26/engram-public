"""The daemon's control API and the advisor answer over the Windows channel — the PRODUCT's servers,
not a fake.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography", reason="the `secrets` extra is not installed")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_LOCALSOCK", "tcp")
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "h"))
    (tmp_path / "s" / "pages").mkdir(parents=True)
    return tmp_path / "s"


def test_the_daemon_control_api_answers(root):
    from engram import control
    server = control.listen(root)
    assert server is not None, f"the control API could not listen: {control.unavailable_reason(root)}"
    import threading
    serving = threading.Thread(target=control.serve_forever, args=(server, root, lambda op: None), daemon=True)
    serving.start()
    try:
        reply = control.call(root, "ops", timeout=5)
        assert reply and reply.get("ok") is not False and "ops" in str(reply), reply
        assert control.is_listening(root, timeout=2)
    finally:
        server.close()
        serving.join(10)            # the claim that this ENDS it has its own proof, where the thread is in accept()


def test_the_real_advisor_process_answers(root):
    from engram import advisor_server as adv
    pkg = str(Path(__import__("engram").__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": pkg}
    proc = subprocess.Popen([sys.executable, "-m", "engram.cli", "--store", str(root), "advisor-serve"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        end = time.monotonic() + 30
        while time.monotonic() < end and not adv.is_listening(root):
            if proc.poll() is not None:
                pytest.fail(f"the advisor exited ({proc.returncode}): {proc.stderr.read().decode(errors='replace')}")
            time.sleep(0.2)
        assert adv.is_listening(root), "the real advisor never answered its health probe over the channel"
        reply = adv.ask(root, '{"prompt": "a question about anything"}')
        assert reply is not None, "the advisor is listening but did not answer an advise"
    finally:
        proc.kill()
        proc.wait(10)
