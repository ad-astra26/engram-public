"""One install path per OS, and what each must do on a real machine."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2] if (Path(__file__).resolve().parents[1].name == "tests") else Path(__file__).resolve().parents[1]
SH, PS = REPO / "install.sh", REPO / "install.ps1"
UN_SH, UN_PS = REPO / "uninstall.sh", REPO / "uninstall.ps1"


def _code(path: Path) -> str:
    return "\n".join(ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))


def test_there_is_one_installer_per_os():
    assert not (REPO / "plugin" / "setup.sh").exists() and not (REPO / "plugin" / "setup.ps1").exists(), \
        "a second installer is back in the plugin — two paths means 'is it installed?' has no reliable answer"
    for f in (SH, PS, UN_SH, UN_PS):
        assert f.exists(), f"{f.name} is missing"


@pytest.mark.parametrize("path", [PS, UN_PS], ids=lambda p: p.name)
def test_a_windows_script_is_pure_ascii(path):
    """"""
    bad = [i for i, b in enumerate(path.read_bytes()) if b > 0x7F]
    assert not bad, f"{path.name} has non-ASCII bytes at {bad[:5]}"


@pytest.mark.parametrize("path", [PS, UN_PS], ids=lambda p: p.name)
def test_a_windows_script_never_exits_the_users_window(path):
    """Piped into `iex` a script runs inside the user's session: `exit` closes their window and hides the
    error. Only a run from a FILE (CI) may set an exit code, and only behind `$PSCommandPath`.
    """
    for ln in _code(path).splitlines():
        if "exit" in ln.split():
            assert "$PSCommandPath" in ln, f"{path.name}: a bare exit would close the user's window: {ln.strip()}"


def test_the_windows_installer_never_turns_stderr_into_a_fatal_error():
    """"""
    code = _code(PS)
    assert "$ErrorActionPreference = 'Stop'" not in code
    assert "$LASTEXITCODE" in code, "each program's success must be read from its exit code"


@pytest.mark.parametrize("path", [SH, PS], ids=lambda p: p.name)
def test_an_installer_always_installs_never_trusts_an_existing_engram(path):
    """"""
    code = _code(path)
    assert "already installed" not in code
    assert "venv-" in code, "each install builds its own fresh venv"


@pytest.mark.parametrize("path", [SH, PS], ids=lambda p: p.name)
def test_an_installer_enforces_the_python_floor_to_the_patch(path):
    """3.11.0 lacks the tarfile filter `restore` depends on; only the patch level tells it from 3.11.4."""
    assert "(3,11,4)" in path.read_text(encoding="utf-8").replace(" ", "")


def test_the_windows_installer_offers_real_python_and_skips_the_store_alias():
    ps = PS.read_text(encoding="utf-8")
    assert "winget install" in ps and "Python.Python.3.12" in ps
    assert "WindowsApps" in ps, "the Store's python alias looks installed and is not — it must be skipped"
    assert "Read-Host" in ps, "installing Python is offered, never done silently"


def test_the_unix_installer_offers_python_on_macos_with_consent():
    sh = SH.read_text(encoding="utf-8")
    assert "Darwin" in sh and "brew install python" in sh and "/dev/tty" in sh


@pytest.mark.skipif(not shutil.which("sh"), reason="no POSIX sh")
@pytest.mark.parametrize("path", [SH, UN_SH], ids=lambda p: p.name)
def test_a_unix_script_is_valid_sh(path):
    r = subprocess.run(["sh", "-n", str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("path", [UN_SH, UN_PS], ids=lambda p: p.name)
def test_uninstall_runs_engram_uninstall_and_keeps_the_store(path):
    text = path.read_text(encoding="utf-8")
    assert "uninstall" in _code(path) and "store" in text.lower()
    assert "--delete-all" not in _code(path), "deleting the store is the user's own explicit command, never the script's"


@pytest.mark.parametrize("path", [SH, PS], ids=lambda p: p.name)
def test_an_installer_never_hides_an_interactive_step(path):
    """`engram init` asks a question when a person is there. Captured — `$(...)`, `2>&1 | ...` — the
    question is invisible and the install looks hung. It must run with its output live.
    """
    code = _code(path)
    assert "engram init" in code or "$engram init" in code
    for ln in code.splitlines():
        if "init" in ln and ("engram" in ln):
            assert "$(" not in ln and "2>&1 |" not in ln and "| ForEach-Object" not in ln, \
                f"{path.name} captures init's output, hiding its question: {ln.strip()}"


def test_the_windows_installer_sends_every_program_a_person_must_see_to_the_host():
    """Inside `Install-Engram`, a program's output is the function's return value unless it goes to
    `Out-Host`. A call is either shown (`| Out-Host`) or explicitly discarded (`*> $null`, `| Out-Null`)
    — never silently captured.
    """
    import re
    for ln in _code(PS).splitlines():
        if re.match(r"\s*& \$(engram|exe|vpy)\b", ln):
            assert re.search(r"\| Out-Host\b|\*> \$null|\| Out-Null\b", ln), \
                f"install.ps1 neither shows nor discards this program's output: {ln.strip()}"


def test_every_install_ends_by_pointing_at_the_getting_started_page():
    """A new user is told where to learn what happens next — one URL, the same everywhere, to a page the
    site builds.
    """
    from engram import cli
    url = cli.GETTING_STARTED_URL
    for path in (SH, PS):
        assert url in path.read_text(encoding="utf-8"), f"{path.name} does not end by pointing at {url}"
    docs = REPO / "site" / "docs" if (REPO / "site" / "docs").is_dir() else REPO / "docs"
    page = url.rsplit("/", 1)[1].replace(".html", ".md")
    assert (docs / page).exists(), f"{url} points at a page this repository does not build: {page}"
