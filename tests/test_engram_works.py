"""Engram, installed: the commands a new user runs first, run for real."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import engram as engram_pkg


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file() and (parent / "plugin").is_dir():
            return parent
    raise RuntimeError("could not find the repository root")


ROOT = _repo_root()


def _engram_cmd() -> list[str]:
    """The `engram` entry point of the interpreter running these tests — the code under test. A bare
    `engram` from PATH could be a different install (an older release, a daemon's own copy).
    """
    return [sys.executable, "-c", "import sys; from engram.fastpath import main; sys.exit(main())"]


@pytest.fixture
def engram(tmp_path):
    """Run `engram …` in an isolated home. Returns a function: engram(*args) -> CompletedProcess."""
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("ENGRAM_") and k not in ("OLLAMA_CLOUD_API_KEY", "OLLAMA_API_KEY")}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home),
        "ENGRAM_PERSIST": "off",                        # no background service from a test
        "ENGRAM_LLM_BASE_URL": "http://127.0.0.1:9",    # any model call fails fast: none is expected
        "PYTHONIOENCODING": "utf-8",
        # the subprocess imports `engram` from where THIS process did — one subject, never a second install
        "PYTHONPATH": str(Path(engram_pkg.__file__).resolve().parents[1]),
    })

    def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run([*_engram_cmd(), *args], cwd=project, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=180)
        if check and proc.returncode != 0:
            raise AssertionError(f"engram {' '.join(args)} exited {proc.returncode}\n"
                                 f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc

    run.home = home
    run.env = env
    return run


def test_version_names_the_installed_release(engram, tmp_path):
    out = engram("--version").stdout.strip()
    assert out == f"engram {engram_pkg.__version__}", "`--version` does not report the version of the code it runs"
    assert engram_pkg.__version__[0].isdigit()
    # The installed package's own record is DERIVED from that line when the package is built, so a real install (one an
    # installer wrote, not an editable one) agrees with it. A development checkout keeps the record of the day it was
    # installed, or a build's leftover beside the source — nothing reads either.
    probe = ("import json; from importlib import metadata\n"
             "try:\n    d = metadata.distribution('engram-ai-memory')\n"
             "except metadata.PackageNotFoundError:\n    print(json.dumps(None))\n"
             "else:\n    print(json.dumps([d.version, bool(d.read_text('INSTALLER'))"
             " and 'editable' not in (d.read_text('direct_url.json') or '')]))")
    record = json.loads(subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, env=engram.env,
                                       capture_output=True, text=True, check=True).stdout)
    if record and record[1]:
        assert record[0] == engram_pkg.__version__, "the installed package's version is not the code's"


def test_init_sets_up_a_store_and_says_what_to_do_next(engram):
    out = engram("init").stdout
    assert "engram is ready" in out
    assert "scripts/" not in out, "init points a pip user at a file a pip install does not ship"
    store = Path(engram("store-path").stdout.strip())
    assert store.is_dir()
    assert store.is_relative_to(engram.home)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_store_is_readable_by_its_owner_only(engram):
    engram("init")
    store = Path(engram("store-path").stdout.strip())
    assert stat.S_IMODE(store.stat().st_mode) == 0o700


def test_a_saved_gotcha_is_found_by_a_question_in_other_words(engram):
    engram("init")
    engram("save", "gotcha",
           "--trap", "pushing while the credential scanner pre-push hook is installed",
           "--tell", "push rejected: gitleaks found 1 leak in tests/fixtures",
           "--fix", "mark the fixture line as allowed; never skip the hook")
    answer = engram("ask", "my push keeps getting blocked by the secret scanner").stdout
    assert "credential-scanner" in answer


def test_the_store_lints_seals_and_verifies_without_a_model(engram):
    engram("init")
    engram("save", "gotcha", "--trap", "a trap", "--tell", "how you notice it", "--fix", "what to do")
    engram("lint")
    engram("seal")
    assert "chain OK" in engram("verify-chain").stdout


def test_the_store_exports_as_an_open_knowledge_format_bundle(engram, tmp_path):
    engram("init")
    engram("save", "gotcha", "--trap", "a trap", "--tell", "how you notice it", "--fix", "what to do")
    bundle = tmp_path / "okf"
    engram("export", "--okf", str(bundle))
    assert (bundle / "index.md").is_file()
    assert (bundle / "log.md").is_file()
    assert len(list(bundle.glob("*.md"))) >= 3


def test_every_plugin_hook_calls_a_command_that_exists():
    from engram.cli import build_parser
    parser = build_parser()
    commands = set()
    for action in parser._actions:                       # the subcommand table argparse built
        if getattr(action, "choices", None) and isinstance(action.choices, dict):
            commands.update(action.choices)
    hooks = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    called = {(event, h["args"][0]) for event, groups in hooks.items()
              for group in groups for h in group["hooks"] if h.get("command") == "engram"}
    assert called, "no engram hook found in the plugin"
    missing = sorted(f"{event}: engram {cmd}" for event, cmd in called if cmd not in commands)
    assert missing == []


def test_the_plugin_manifest_points_at_the_public_repository():
    manifest = json.loads((ROOT / "plugin" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    for key in ("homepage", "repository"):
        assert manifest[key].startswith(("https://github.com/ad-astra26/engram-public", "https://engram.is"))
