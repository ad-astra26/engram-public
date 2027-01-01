"""A stored value is taken out of everything engram records, whatever it looks like."""
from __future__ import annotations

import io
import json
import sys

import pytest

from engram import cli, secrets, secrets_at_rest
from engram import session as _session
from engram import trace as _trace
from engram.chain import Chain
from engram.store import Store

#: No vendor's shape, no telling name beside it: only the store can know it is one.
VALUE = 'correct-horse "battery" 9'
IN_JSON = json.dumps(VALUE)[1:-1]
MARK = "[REDACTED:stored-secret]"


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ENGRAM_PERSIST", "off")
    monkeypatch.setenv("ENGRAM_DIGEST_NO_LLM", "1")
    r = tmp_path / "store"
    assert cli.main(["--store", str(r), "init"]) == 0
    return r


def _add(root, monkeypatch, value: str, name: str = "shop-mail") -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(value))
    return cli.main(["--store", str(root), "secret", "add", name])


def _hook(root, monkeypatch, **event) -> None:
    monkeypatch.setattr(cli, "_hook_stdin", lambda: {"session_id": "host-a", "cwd": str(root), **event})
    assert cli.main(["--store", str(root), "capture"]) == 0


def tmp_home(root):
    return root.parent / "home"


def _record() -> str:
    return "".join(p.read_text(encoding="utf-8") for p in _trace.path_for("x").parent.glob("*.jsonl"))


def test_a_stored_value_reaches_neither_the_record_nor_the_page(root, monkeypatch):
    """🔴 THE CLAIM: in what a person types, in what a program prints, and as it stands inside JSON."""
    assert _add(root, monkeypatch, VALUE) == 0
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="UserPromptSubmit", prompt=f"why does {VALUE} not work for the mail?")
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="Bash", tool_use_id="t1",
          tool_input={"command": "cat mail.json"}, tool_response={"stdout": json.dumps({"mail": VALUE, "port": 25})})
    record = _record()
    assert "why does" in record and "mail.json" in record, "control: the hooks recorded the turns"
    assert VALUE not in record and IN_JSON not in record and json.dumps(IN_JSON)[1:-1] not in record
    sid = _session.sessions_from(Chain(Store(root).chain_path("session")))[-1].id
    cli.end_session(root, sid)
    (page,) = Store(root).pages_dir.glob("discussion-*.md")
    text = page.read_text(encoding="utf-8")
    assert f"why does {MARK} not work" in text and "battery" not in text


def test_a_value_recorded_before_it_was_stored_is_gone_from_the_page_and_redact_keys_finds_the_rest(root, monkeypatch, capsys):
    """🔴 What somebody gave through an agent before: stored now, it leaves the open session and every saved
    page.
    """
    from _product_store import write_page
    write_page(Store(root).pages_dir / "discussion-old.md", f"---\nname: discussion-old\nkind: discussion\n---\n> it is {VALUE} 🎉\n")
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="UserPromptSubmit", prompt=f"store this one: {VALUE}")
    assert VALUE.split('"')[0] in _record(), "control: nobody could know it yet"
    assert _add(root, monkeypatch, VALUE) == 0
    cli.end_session(root, _session.sessions_from(Chain(Store(root).chain_path("session")))[-1].id)
    capsys.readouterr()
    assert cli.main(["--store", str(root), "redact-keys"]) == 0
    listed = capsys.readouterr().out
    assert "discussion-old" in listed and "stored secret" in listed and "battery" not in listed, listed
    assert cli.main(["--store", str(root), "redact-keys", "--apply"]) == 0
    assert not [p for p in Store(root).pages_dir.glob("*.md") if "battery" in p.read_text(encoding="utf-8")]


def test_a_value_of_several_lines_is_found_as_it_stands_and_in_a_quote(root, monkeypatch):
    from _product_store import write_page
    lines = ["first-line here", "", "second-line there"]         # no line of it could be known alone
    assert _add(root, monkeypatch, "\n".join(lines)) == 0
    for name, body in (("plain", "\n".join(lines)), ("quoted", "\n".join(f"> {ln}" if ln else ">" for ln in lines))):
        write_page(Store(root).pages_dir / f"{name}.md", f"---\nname: {name}\nkind: discussion\n---\nbefore\n{body}\nafter\n")
    assert cli.main(["--store", str(root), "redact-keys", "--apply"]) == 0
    for name in ("plain", "quoted"):
        text = (Store(root).pages_dir / f"{name}.md").read_text(encoding="utf-8")
        assert MARK in text and "-line" not in text and "before\n" in text and "\nafter\n" in text, text


def test_a_piece_of_a_key_of_several_lines_is_known_alone(root, monkeypatch):
    """`cat -n key.pem` puts a number before each line, so the value never stands there as it is."""
    lines = ["Q1xKk9madeUpOne7Zz", "W2yLl8madeUpTwo6Yy"]
    assert _add(root, monkeypatch, "\n".join(lines)) == 0
    with secrets_at_rest.of_store(root):
        out, _found = secrets.redact("".join(f"     {n}\t{ln}\n" for n, ln in enumerate(lines, 1)))
    assert out == f"     1\t{MARK}\n     2\t{MARK}\n"


def test_a_value_an_older_extend_wrote_beside_the_stored_one_is_reported_and_kept(root, monkeypatch, capsys):
    """🔴 `engram extend` used to put a new value in plain text beside the encrypted one. It is the only
    copy of what may be the current password: every other page loses it, its own page is named with what
    to run, and that command cures it.
    """
    from _product_store import write_page
    added = "Brand-new 7 value"
    assert _add(root, monkeypatch, VALUE) == 0
    (page,) = Store(root).pages_dir.glob("secret-*.md")
    text = page.read_text(encoding="utf-8")
    sealed = secrets_at_rest.find(root, "shop-mail").sealed
    write_page(page, text.replace(sealed, f"{sealed} {added}"))
    write_page(Store(root).pages_dir / "talk.md", f"---\nname: talk\nkind: discussion\n---\nit is {added} now\n")
    assert secrets_at_rest.value_of(root, "shop-mail") == VALUE
    capsys.readouterr()
    assert cli.main(["--store", str(root), "redact-keys", "--apply"]) == 1
    out = capsys.readouterr().out
    assert "engram secret add shop-mail --replace" in out and added not in out, out
    assert added in page.read_text(encoding="utf-8") and added not in (Store(root).pages_dir / "talk.md").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(added))
    assert cli.main(["--store", str(root), "secret", "add", "shop-mail", "--replace"]) == 0
    assert added not in page.read_text(encoding="utf-8") and secrets_at_rest.value_of(root, "shop-mail") == added
    assert cli.main(["--store", str(root), "redact-keys"]) == 0


def test_one_secret_that_does_not_open_hides_no_other_and_is_named(root, monkeypatch, capsys):
    """🔴 The values were opened in one go: the first that failed ended it, and every other was recorded in
    plain text.
    """
    from _product_store import write_page
    from cryptography.fernet import Fernet
    assert _add(root, monkeypatch, "From-another 1", "alpha") == 0 and _add(root, monkeypatch, VALUE) == 0
    page = secrets_at_rest.find(root, "alpha").page
    foreign = secrets_at_rest.PREFIX + Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    write_page(page, page.read_text(encoding="utf-8").replace(secrets_at_rest.find(root, "alpha").sealed, foreign))
    with secrets_at_rest.of_store(root):
        assert MARK in secrets.redact(f"look {VALUE}!")[0]
    capsys.readouterr()
    assert cli.main(["--store", str(root), "redact-keys"]) == 1, "an all-clear it cannot give"
    assert "alpha" in capsys.readouterr().out
    assert _add(root, monkeypatch, "Another 5 value", "third") == 0, "one that opens shows the key is the right one"
    secrets_at_rest.key_path().rename(root / "kept-key")
    assert cli.main(["--store", str(root), "redact-keys"]) == 1
    assert "shop-mail" in capsys.readouterr().out


def test_a_stored_value_reaches_no_chain_and_no_lesson(root, monkeypatch, capsys):
    """🔴 Doors that write beside the record: a lesson the agent voices, a claim, the reason a page is
    retired.
    """
    from _product_store import write_page
    value = "Zk7-stored!Val"
    assert _add(root, monkeypatch, value) == 0
    write_page(Store(root).pages_dir / "gotcha-x.md", "---\nname: gotcha-x\nkind: gotcha\nprojects: [p]\n---\ntext\n")
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="Stop",
          last_assistant_message=f"I was wrong about the mail server; note to self, {value} is right.")
    assert cli.main(["--store", str(root), "work-done", "--subsystem", "mail", "--note", f"the mail uses {value}", "--id", "host-a"]) == 0
    assert cli.main(["--store", str(root), "work-claim", "--subsystem", "mail", "--claim", f"editing: {value} goes in", "--id", "host-a"]) == 0
    assert cli.main(["--store", str(root), "retire", "gotcha-x", "--reason", f"{value} is the new one"]) == 0
    assert cli.main(["--store", str(root), "secret", "add", "other", "--about", f"like {value}"]) == 2
    held = [p for p in root.rglob("*") if p.is_file() and value.encode() in p.read_bytes()]
    assert not held, held
    assert any(MARK.encode() in p.read_bytes() for p in root.rglob("*.jsonl")), "control: the doors did write"


def test_a_project_named_like_a_key_or_a_stored_value_keeps_its_name(root, tmp_path, monkeypatch):
    """🔴 A chain's project and path are names, and rows are matched by them: redacted, every such project
    became one.
    """
    from engram import work
    assert _add(root, monkeypatch, "acme-shop1") == 0
    for project in ("sk-learn-experiments-2026", "acme-shop1"):
        folder = tmp_path / project
        folder.mkdir()
        assert cli.cmd_session_open(root, f"host-{project}", project, None) == 0
        sid = _session.sessions_from(Chain(Store(root).chain_path("session")))[-1].id
        monkeypatch.setattr(cli, "_hook_stdin", lambda: {"session_id": f"host-{project}", "cwd": str(folder),
                                                         "hook_event_name": "UserPromptSubmit", "prompt": "start"})
        assert cli.main(["--store", str(root), "capture"]) == 0
        assert cli.main(["--store", str(root), "work-claim", "--subsystem", "a", "--claim", "editing: x", "--id", f"host-{project}", "--project", project]) == 0
        cli.end_session(root, sid)
        (page,) = [p for p in Store(root).pages_dir.glob("discussion-*.md") if f"session: {sid}" in p.read_text(encoding="utf-8")]
        assert f"projects: [{project}]" in page.read_text(encoding="utf-8")
    sealed = "".join(p.read_text(encoding="utf-8") for p in (root / "chains").rglob("*.jsonl"))
    assert sealed.count("sk-learn-experiments-2026") >= 2 and "acme-shop1" in sealed and "REDACTED" not in sealed


@pytest.mark.parametrize("rest", ["shop {}", "shop --value {}", "shop -- {}", "shop --about 'the mail' {}", "--about mail shop {}", "shop --about=mail {} && ls"])
def test_a_value_typed_after_secret_add_is_not_recorded(rest):
    for value in ("Plum-tree", "'Plum-tree 7'"):
        assert "Plum" not in _trace._scrub({"command": "engram secret add " + rest.format(value)})["command"]


def test_secret_add_as_it_is_meant_is_recorded_whole():
    for command in ("engram secret add shop --about \"the shop's mail\" --project p", "engram secret add deploy-key < key.pem && ls", "engram secret add a --replace"):
        assert _trace._scrub({"command": command})["command"] == command


def test_a_settings_file_as_a_value_takes_no_ordinary_line_out(root, monkeypatch):
    key = "Q1xKk9madeUpOne7Zz4pL"
    assert _add(root, monkeypatch, f"apiVersion: v1\nexport LANG=en_US.UTF-8\nNODE_ENV=production1\ntoken-data: {key}\n", "kube") == 0
    text = "A Deployment begins with apiVersion: v1, and export LANG=en_US.UTF-8 is set, NODE_ENV=production1 too."
    with secrets_at_rest.of_store(root):
        assert secrets.redact(text) == (text, [])
        assert key not in secrets.redact(f"it holds {key} there")[0]


def test_the_page_of_a_session_holds_no_piece_of_a_value_cut_off(root, monkeypatch):
    """🔴 The title is the first 70 letters of a prompt: cut first and redacted then, it kept most of the
    value.
    """
    value = "kQ7zR2wX9pL4mN8vB3tY6"
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="UserPromptSubmit", prompt=f"Please put the new credential of the newsletter mailer {value} in")
    assert _add(root, monkeypatch, value) == 0
    with secrets_at_rest.of_store(root):               # as every command runs
        cli.end_session(root, _session.sessions_from(Chain(Store(root).chain_path("session")))[-1].id)
    (page,) = Store(root).pages_dir.glob("discussion-*.md")
    assert value[:8] not in page.read_text(encoding="utf-8") and value[:8].lower() not in page.name.lower()


def test_redact_keys_reaches_what_stands_beside_the_pages(root, monkeypatch, capsys):
    beside = [root / "context" / "failure" / "ab" / "abcd.json", root / ".engram-internal" / "lesson_candidates.json",
              tmp_home(root) / "queue" / "ready" / "r1.json"]
    sealed = root / "chains" / "work" / "old.jsonl"
    from _product_store import write_page
    page = Store(root).pages_dir / "gotcha-y.md"
    write_page(page, f"---\nname: gotcha-y\nkind: gotcha\n---\nname: {VALUE}\n")
    for p in (*beside, sealed):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"id": "abcd", "ask": f"why {VALUE}"}) + "\n", encoding="utf-8")   # fabricated: none of these is a page
    assert _add(root, monkeypatch, VALUE) == 0
    capsys.readouterr()
    assert cli.main(["--store", str(root), "redact-keys", "--apply"]) == 1
    assert "old.jsonl" in capsys.readouterr().out, "a sealed chain is named: it cannot be cleaned"
    for p in (*beside, page):
        assert "battery" not in p.read_text(encoding="utf-8"), p


def test_redact_keys_names_what_is_still_in_use_and_holds_one(root, monkeypatch, capsys):
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="UserPromptSubmit", prompt=f"store this one: {VALUE}")
    assert _add(root, monkeypatch, VALUE) == 0
    capsys.readouterr()
    assert cli.main(["--store", str(root), "redact-keys"]) == 1
    assert "session is still open" in capsys.readouterr().out


def test_a_short_or_plain_word_is_not_looked_for_and_add_says_so(root, monkeypatch, capsys):
    """🟢 The other direction: `postgres` as a password must not take the word out of every page."""
    for name, value in (("db", "postgres"), ("pin", "90210")):
        capsys.readouterr()
        assert _add(root, monkeypatch, value, name) == 0
        assert "not recognise" in capsys.readouterr().out
    assert secrets.redact("the postgres port is 90210") == ("the postgres port is 90210", [])


def test_a_value_an_agent_tries_to_save_is_refused_and_not_recorded(root, monkeypatch):
    assert cli.cmd_session_open(root, "host-a", "engram", None) == 0
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="mcp__engram__engram_save", tool_use_id="t2",
          tool_input={"kind": "secret", "slots": {"id": "m", "ask": "q", "value": "plain-words-only"}},
          tool_response="refused")
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="mcp__engram__engram_save", tool_use_id="t3",
          tool_input={"kind": "secret", "slots": json.dumps({"password": "plain-words-only"})}, tool_response="refused")
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="Bash", tool_use_id="t4",
          tool_input={"command": "engram save secret --id m --value 'plain-words-only'"}, tool_response={"stdout": ""})
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="mcp__engram__engram_extend", tool_use_id="t5",
          tool_input={"page": "m", "slots": {"value": "plain-words-only"}}, tool_response="refused")
    _hook(root, monkeypatch, hook_event_name="PostToolUse", tool_name="Bash", tool_use_id="t6",
          tool_input={"command": "engram secret add m 'plain-words-only' && ls"}, tool_response={"stdout": ""})
    assert _record().count("engram_save") >= 2 and "save secret" in _record() and "plain-words-only" not in _record()


@pytest.mark.parametrize("text", ["the mail password is {} now", "password: {}", "**Password:** `{}`", 'say "password": "{}"', "NEW PASSWORD: `{}`", "Heslo:  {}",
                                  "the API key for the shop is: {}"])
def test_a_password_said_in_a_sentence_is_redacted(text):
    value = "Zq7" + "madeUp" + "9931xK"
    out, found = secrets.redact(text.format(value))
    assert value not in out and [f.kind for f in found] == ["said-password"] and out.startswith(text.split("{")[0].rstrip("`"))


@pytest.mark.parametrize("text", ["the password is stored in the keychain", "password: <the deploy token>",
                                  "the token is base64url-encoded", "password: os.environ['Mail2Pass']", "the password is wrong",
                                  "the api key is in ~/.engram/Keys1.toml", "token: ${GITHUB_Token2}",
                                  "token: " + "0x" + "Da82F10F0b953F5d98a3" * 2])
def test_a_sentence_about_a_password_is_left_alone(text):
    """🟢 The other direction, which costs knowledge."""
    assert secrets.redact(text) == (text, [])
