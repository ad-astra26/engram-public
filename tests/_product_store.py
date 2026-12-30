"""The ONE way a test puts a page into a store: the way the product saves one."""
from __future__ import annotations

from pathlib import Path


def write_page(path: Path | str, text: str, encoding: str = "utf-8") -> Path:
    """Write `text` to `path` (a `<store>/pages/<file>.md`) and seal it, as a product save does. Returns
    `path`.
    """
    from engram import pending

    path = Path(path)
    if encoding.lower().replace("_", "-") != "utf-8":
        raise ValueError(f"a page is UTF-8 (the product writes nothing else); asked for {encoding!r}")
    if path.parent.name != "pages":
        raise ValueError(f"write_page writes a page: `<store>/pages/<file>.md`, not {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending.write_page(path, text, credentials=pending.WRITER)   # a fixture answers for its own text · the product's ONE door: the write and the seal
    _leave_only_what_the_save_decided(path)
    return path


def _leave_only_what_the_save_decided(path: Path) -> None:
    """A test store holds the FACTS a save makes — the page and its seal — and no derived cache warmed by
    the sealing.
    """
    from engram import store as _store
    from engram.chain import Chain

    _store._forget_parses_in_memory()
    Chain._forget_cached_reads()
    (path.parent.parent / _store._PARSE_DIR / f"{path.stem}.json").unlink(missing_ok=True)


def hand_edit(path: Path | str, text: str, encoding: str = "utf-8") -> Path:
    """A PERSON edits (or adds) a page file in their editor: the bytes change and nothing is sealed until
    the worker's next slow cycle (`daemon.seal_changed`). A supported product path, unlike a fixture
    that never sealed anything — so it is refused on a store with no `log` chain: a hand edit changes a
    store the PRODUCT built, it never builds one. Use it where the test's subject is "the page changed
    and nothing else did" (an incremental index build, a sync delta); use `write_page` where the subject
    is a save.
    """
    from engram.store import Store

    path = Path(path)
    if encoding.lower().replace("_", "-") != "utf-8":
        raise ValueError(f"a page is UTF-8; asked for {encoding!r}")
    if path.parent.name != "pages":
        raise ValueError(f"hand_edit edits a page: `<store>/pages/<file>.md`, not {path}")
    if "log" not in Store(path.parent.parent).chain_names():
        raise ValueError(f"hand_edit on a store the product never built (no `log` chain at {path.parent.parent}) — "
                         f"build it with write_page first")
    path.write_text(text, encoding="utf-8")
    return path


def cards_on(root: Path | str) -> Path:
    """THIS STORE ASKS FOR ADVISOR CARDS, in its own `config.toml`, as a user who wants them does."""
    path = Path(root) / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    kept = "\n".join(line for line in before.split("\n") if not line.startswith("advisor_cards"))
    path.write_text("advisor_cards = true\n" + kept, encoding="utf-8")
    from engram import config
    assert config.load(Path(root)).advisor_cards is True, f"the store's config does not say cards are on:\n{path.read_text()}"
    return path
