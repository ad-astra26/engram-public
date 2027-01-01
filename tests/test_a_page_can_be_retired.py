"""A page that is no longer true can be retired: moved, never deleted, with its reason sealed, and the
retirement holds on a store that syncs.
"""
from datetime import date

import pytest
from _product_store import write_page

QUESTION = "how large is the root disk of the build machine"
OLD = "the-build-machine-has-a-forty-gigabyte-disk"
NEW = "the-build-machine-has-a-three-hundred-gigabyte-disk"
REASON = "the machine was replaced by a larger one"


def _page(root, name, body, links=""):
    write_page(root / "pages" / f"{name}.md",
               f"---\nschema_version: 1\nname: {name}\nkind: infra\nprojects: [alpha]\n{links}created: {date.today()}\n---\n{body}\n",
               encoding="utf-8")


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_HOME", str(tmp_path / "home"))
    from engram import cli, store as _store
    monkeypatch.setattr(_store, "_PRODUCT_RUN", True, raising=False)
    root = tmp_path / "store"
    assert cli.main(["--store", str(root), "init"]) == 0
    _page(root, OLD, "The root disk of the build machine is forty gigabytes large.")
    _page(root, NEW, "The root disk of the build machine is three hundred gigabytes large.")
    _page(root, "the-nightly-job-fills-the-disk", f"The nightly job fills the root disk of the build machine. See [[{OLD}]].",
          links=f"links: [{OLD}]\n")
    assert cli.main(["--store", str(root), "reindex"]) == 0
    return root


def _run(root, capsys, *argv) -> tuple[int, str, str]:
    from engram import cli
    capsys.readouterr()
    rc = cli.main(["--store", str(root), *argv])
    got = capsys.readouterr()
    return rc, got.out, got.err


def _cited(out: str) -> list[str]:
    return [ln[2:].split("]]")[0] for ln in out.splitlines() if ln.startswith("[[")]


def test_a_retired_page_no_longer_answers_and_its_bytes_are_kept(store, capsys):
    before = (store / "pages" / f"{OLD}.md").read_bytes()
    assert OLD in _cited(_run(store, capsys, "ask", QUESTION)[1]), "the premise: the outdated page answers the question"
    rc, out, err = _run(store, capsys, "retire", OLD, "--reason", REASON)
    assert rc == 0, err
    assert not (store / "pages" / f"{OLD}.md").exists()
    assert (store / "retired" / f"{OLD}.md").read_bytes() == before, "moved, never rewritten or deleted"
    cited = _cited(_run(store, capsys, "ask", QUESTION)[1])
    assert OLD not in cited and NEW in cited, cited


def test_a_retirement_needs_a_reason_and_an_existing_page(store, capsys):
    rc, _out, err = _run(store, capsys, "retire", OLD, "--reason", "   ")
    assert rc == 2 and "reason" in err, err
    assert (store / "pages" / f"{OLD}.md").exists(), "a refused retirement moves nothing"
    rc, _out, err = _run(store, capsys, "retire", "no-such-page", "--reason", REASON)
    assert rc == 2 and "no-such-page" in err, err


def test_opening_a_retired_name_says_when_and_why_and_what_replaced_it(store, capsys):
    assert _run(store, capsys, "retire", OLD, "--reason", REASON, "--by", NEW)[0] == 0
    rc, out, _err = _run(store, capsys, "ask", OLD)
    assert rc == 0
    assert "retired" in out and REASON in out and f"[[{NEW}]]" in out, out
    assert "forty gigabytes" not in out, f"the outdated text is shown under its name:\n{out}"


def test_with_a_newer_page_named_the_links_to_the_old_one_follow(store, capsys):
    assert _run(store, capsys, "retire", OLD, "--reason", REASON, "--by", NEW)[0] == 0
    text = (store / "pages" / "the-nightly-job-fills-the-disk.md").read_text(encoding="utf-8")
    assert f"[[{NEW}]]" in text and f"[[{OLD}]]" not in text, text
    assert f"links: [{NEW}]" in text, text


def test_a_link_to_a_retired_page_is_not_reported_as_rot(store, capsys):
    assert _run(store, capsys, "lint")[0] == 0, "the premise: the store lints clean"
    assert _run(store, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    rc, out, _err = _run(store, capsys, "lint")
    assert rc == 0, f"a link to a page retired on purpose fails the lint:\n{out}"
    assert f"retired-link: the-nightly-job-fills-the-disk -> {OLD}" in out, out
    _page(store, "the-weekly-job", "The weekly job reads [[a-page-nobody-ever-wrote]].",      # the control: a link to a
          links="links: [a-page-nobody-ever-wrote]\n")                                           # name that never was IS rot
    rc, out, _err = _run(store, capsys, "lint")
    assert rc == 1 and "missing: the-weekly-job -> a-page-nobody-ever-wrote" in out, out


def test_undo_brings_the_page_back_and_it_answers_again(store, capsys):
    assert _run(store, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    rc, out, err = _run(store, capsys, "retire", OLD, "--undo")
    assert rc == 0, err
    assert (store / "pages" / f"{OLD}.md").exists() and not (store / "retired" / f"{OLD}.md").exists()
    assert OLD in _cited(_run(store, capsys, "ask", QUESTION)[1])
    from engram import retire
    from engram.store import Store
    assert OLD not in retire.departed(Store(store)), "the chain still says the page is gone"


# ── on a store that syncs ───────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture()
def two(tmp_path, monkeypatch):
    """Two devices of one user and the transport between them; `store` (device A) holds the three pages."""
    pytest.importorskip("nacl", reason="the `sync` extra is not installed")
    from engram import cli, store as _store
    from engram.sync import engine, keyring, transport
    monkeypatch.setattr(_store, "_PRODUCT_RUN", True, raising=False)
    homes = {"A": tmp_path / "homeA", "B": tmp_path / "homeB"}
    for h in homes.values():
        h.mkdir()
    roots = {"A": tmp_path / "A", "B": tmp_path / "B"}
    tp = transport.FilesystemTransport(tmp_path / "wire")

    def be(dev):
        monkeypatch.setenv("ENGRAM_HOME", str(homes[dev]))
        return roots[dev]

    a = be("A")
    assert cli.main(["--store", str(a), "init"]) == 0
    _page(a, OLD, "The root disk of the build machine is forty gigabytes large.")
    _page(a, NEW, "The root disk of the build machine is three hundred gigabytes large.")
    assert cli.main(["--store", str(a), "seal"]) == 0
    engine.push(a, tp)
    be("B")
    pub = keyring.device_public_key()
    be("A")
    keyring.enroll(tp, pub)
    b = be("B")
    (b / "pages").mkdir(parents=True)
    assert engine.pull(b, tp)["written"] > 0 and (b / "pages" / f"{OLD}.md").exists(), "the premise: B holds the page"
    return be, tp, engine


def test_a_retired_page_does_not_come_back_with_the_next_pull(two, capsys):
    be, tp, engine = two
    a = be("A")
    assert _run(a, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    engine.push(a, tp)
    got = engine.pull(a, tp)
    assert not (a / "pages" / f"{OLD}.md").exists(), "the pull wrote the retired page back into pages/"
    assert f"pages/{OLD}.md" in got["departed"], got


def test_a_merged_page_does_not_come_back_with_the_next_pull(two, capsys):
    be, tp, engine = two
    a = be("A")
    _page(a, "a-copy", "The root disk of the build machine is three hundred gigabytes large.")
    engine.push(a, tp)
    assert _run(a, capsys, "dedupe", "a-copy", "--into", NEW, "--apply")[0] == 0
    engine.push(a, tp)
    got = engine.pull(a, tp)
    assert not (a / "pages" / "a-copy.md").exists(), "the pull wrote the merged duplicate back into pages/"
    assert "pages/a-copy.md" in got["departed"], got


def test_another_device_that_holds_the_page_retires_its_copy_at_its_pull(two, capsys):
    be, tp, engine = two
    a = be("A")
    assert _run(a, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    engine.push(a, tp)
    b = be("B")
    held = (b / "pages" / f"{OLD}.md").read_bytes()
    got = engine.pull(b, tp)
    assert not (b / "pages" / f"{OLD}.md").exists(), "device B still serves the page device A retired"
    assert (b / "retired" / f"{OLD}.md").read_bytes() == held and got["retired"] == [f"pages/{OLD}.md"], got
    assert (b / "pages" / f"{NEW}.md").exists(), "the control: a page nobody retired stays"


def test_a_page_sealed_again_after_its_retirement_is_not_taken_away(two, capsys):
    """Device B edits and seals the page AFTER device A retired it, before B has heard of the retirement.
    The later statement wins on both devices: nothing a device wrote after a retirement is hidden by it.
    """
    be, tp, engine = two
    a = be("A")
    assert _run(a, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    engine.push(a, tp)
    b = be("B")
    _page(b, OLD, "The root disk of the build machine is forty gigabytes large. Checked again today.")
    assert _run(b, capsys, "seal")[0] == 0
    engine.pull(b, tp)
    assert (b / "pages" / f"{OLD}.md").exists(), "a page sealed after its retirement was taken out of pages/"
    engine.push(b, tp)
    a = be("A")
    engine.pull(a, tp)
    assert (a / "pages" / f"{OLD}.md").exists(), "device A does not receive the page device B sealed after the retirement"


# ── what an independent reading of the release found in the retirement itself ──────────────────────────────

SECOND = "The root disk of the build machine is eighty gigabytes large."


def _retired_twice(store, capsys, *second_retirement):
    """The name is retired, saved again with another text, and retired again. Returns both texts."""
    first = (store / "pages" / f"{OLD}.md").read_bytes()
    assert _run(store, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    _page(store, OLD, SECOND)
    second = (store / "pages" / f"{OLD}.md").read_bytes()
    assert first != second
    rc, _out, err = _run(store, capsys, "retire", OLD, "--reason", "it was replaced once more", *second_retirement)
    assert rc == 0, err
    return first, second


def _kept(store) -> list[bytes]:
    return sorted(p.read_bytes() for p in (store / "retired").glob(f"{OLD}*.md"))


def test_a_name_retired_twice_keeps_both_texts_and_undo_brings_back_the_last(store, capsys):
    first, second = _retired_twice(store, capsys)
    assert _kept(store) == sorted([first, second]), "a text that was kept in retired/ is gone"
    rc, _out, err = _run(store, capsys, "retire", OLD, "--undo")
    assert rc == 0, err
    assert (store / "pages" / f"{OLD}.md").read_bytes() == second, "undo brought back an older text than the one retired last"


def test_a_page_replaced_by_a_newer_one_does_not_write_over_an_older_copy_of_its_name(store, capsys):
    first, second = _retired_twice(store, capsys, "--by", NEW)
    assert _kept(store) == sorted([first, second]), "the copy kept from the first retirement was written over"
    rc, _out, err = _run(store, capsys, "retire", OLD, "--undo")
    assert rc == 0, err
    assert (store / "pages" / f"{OLD}.md").read_bytes() == second


def test_undo_of_a_page_that_is_not_retired_says_so_in_the_commands_own_words(store, capsys):
    rc, _out, err = _run(store, capsys, "retire", NEW, "--undo")
    assert rc != 0
    assert "is not a retired page" in err and "unmerge" not in err, err
    assert (store / "pages" / f"{NEW}.md").exists()


def test_every_page_a_pull_moves_out_leaves_the_answers_at_once(two, capsys):
    """Two pages retired on device A. On device B the pull moves both out, and both leave B's answers
    before its index is rebuilt (the suite leaves the queue undrained: that is the moment the claim is
    about).
    """
    be, tp, engine = two
    b = be("B")
    assert _run(b, capsys, "reindex")[0] == 0
    assert {OLD, NEW} <= set(_cited(_run(b, capsys, "ask", QUESTION, "-k", "5")[1])), "the premise: B answers with both"
    a = be("A")
    assert _run(a, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    assert _run(a, capsys, "retire", NEW, "--reason", "the machine is gone")[0] == 0
    engine.push(a, tp)
    b = be("B")
    got = engine.pull(b, tp)
    assert sorted(got["retired"]) == sorted([f"pages/{OLD}.md", f"pages/{NEW}.md"]), got
    cited = set(_cited(_run(b, capsys, "ask", QUESTION, "-k", "5")[1]))
    assert not cited & {OLD, NEW}, f"device B still answers with a page the pull moved out: {sorted(cited & {OLD, NEW})}"


def test_a_link_to_a_page_retired_on_ANOTHER_device_is_not_rot_on_a_device_that_never_held_it(two, capsys):
    """The `retired/` folder is not synced; the log is. Device A writes a page, links to it, retires it and
    only then pushes: device B gets the linking page and the log, never the retired page. B's lint reads
    the log.
    """
    be, tp, engine = two
    gone, linker = "the-spare-disk-of-the-build-machine", "the-nightly-job-fills-the-disk"
    a = be("A")
    _page(a, gone, "The spare disk of the build machine is ten gigabytes large.")
    _page(a, linker, f"The nightly job fills the spare disk. See [[{gone}]].", links=f"links: [{gone}]\n")
    assert _run(a, capsys, "seal")[0] == 0
    assert _run(a, capsys, "retire", gone, "--reason", "the spare disk was removed")[0] == 0
    engine.push(a, tp)
    b = be("B")
    engine.pull(b, tp)
    assert (b / "pages" / f"{linker}.md").exists(), "the premise: B has the page that links"
    assert not (b / "pages" / f"{gone}.md").exists() and not (b / "retired" / f"{gone}.md").exists(), "the premise: B never held it"
    _rc, out, _err = _run(b, capsys, "lint")
    assert f"retired-link: {linker} -> {gone}" in out and f"missing: {linker} -> {gone}" not in out, out


def test_a_stale_link_to_a_RENAMED_name_whose_page_is_gone_is_still_rot(store, capsys, monkeypatch):
    """The log also says a renamed name departed. That is no retirement: when the page it was renamed to is
    missing, a link that still carries the old name leads nowhere, and lint says missing.
    """
    moved = "the-build-machine-has-a-root-disk"
    assert _run(store, capsys, "seal")[0] == 0
    assert _run(store, capsys, "rename", OLD, moved)[0] == 0
    _page(store, "the-weekly-job", f"The weekly job reads [[{OLD}]].", links=f"links: [{OLD}]\n")   # a link written later, by the old name
    (store / "pages" / f"{moved}.md").unlink()                                                     # and the page is gone, unretired
    rc, out, _err = _run(store, capsys, "lint")
    assert rc == 1 and f"missing: the-weekly-job -> {OLD}" in out and "retired-link: the-weekly-job" not in out, out
    # and when the linter cannot read the rename map, the link is judged by its own name: renamed is still not retired
    from engram import rename
    from engram.linter import Linter
    from engram.store import Store
    pages = Store(store).pages()                      # a caller that already holds the pages hands them in

    def _unreadable(_store):
        raise ValueError("the rename map could not be read")
    monkeypatch.setattr(rename, "rename_map", _unreadable)
    said = {(d.kind, d.page, d.detail) for d in Linter(Store(store), pages).run()}
    assert ("missing", "the-weekly-job", OLD) in said and ("retired-link", "the-weekly-job", OLD) not in said, said


def test_a_link_by_an_OLDER_name_of_a_retired_page_is_a_retired_link_too(store, capsys):
    """A link is judged by the page its name leads to today: renamed, then retired, the old name's link is
    no rot.
    """
    moved = "the-build-machine-has-a-root-disk"
    assert _run(store, capsys, "seal")[0] == 0
    assert _run(store, capsys, "rename", OLD, moved)[0] == 0
    _page(store, "the-weekly-job", f"The weekly job reads [[{OLD}]].", links=f"links: [{OLD}]\n")   # written later, by the old name
    assert _run(store, capsys, "seal")[0] == 0
    assert _run(store, capsys, "retire", moved, "--reason", REASON)[0] == 0
    _rc, out, _err = _run(store, capsys, "lint")
    assert f"retired-link: the-weekly-job -> {OLD}" in out and "missing: the-weekly-job" not in out, out


def test_a_log_the_retirements_cannot_be_read_from_does_not_stop_the_lint(store, capsys, monkeypatch):
    assert _run(store, capsys, "retire", OLD, "--reason", REASON)[0] == 0
    from engram import retire

    def _unreadable(_store):
        raise ValueError("an event of an unexpected shape")
    monkeypatch.setattr(retire, "departed", _unreadable)
    rc, out, _err = _run(store, capsys, "lint")
    assert rc == 0 and f"retired-link: the-nightly-job-fills-the-disk -> {OLD}" in out, out   # the kept copy still says it
