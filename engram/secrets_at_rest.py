"""A `secret`'s value is encrypted AT THE WRITE POINT, so plaintext never reaches disk."""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, NamedTuple

from engram import paths

#: The marker that makes an encrypted value self-describing on disk. A future reader (or a future
#: session with no context) must be able to tell ciphertext from a value that merely looks odd —
#: otherwise "is this encrypted?" is answered by guessing.
PREFIX = "enc:v1:"

#: Where the key lives. Deliberately NOT in the store: the store is synced, backed up and (one day)
#: shared, and a key travelling with its ciphertext is not a key. `~/.engram` is already the private
#: home for exactly this class of material.
KEY_NAME = "secret.key"
#: Says that this machine has made its key. Without the key beside it, the key is lost, in whichever store that is noticed.
MADE_NAME = "secret.key.made"


class SecretUnavailable(RuntimeError):
    """Encryption could not happen, so the write did not happen. Never degrade to plaintext."""


def key_path() -> Path:
    return paths.private_home_path() / KEY_NAME


def _load_key() -> bytes:
    """The key that is there. Reading a secret never makes one: a new key opens nothing, and it would stand
    where the lost one has to come back to.
    """
    try:
        key = key_path().read_bytes().strip()
    except FileNotFoundError:
        raise SecretUnavailable(
            f"the key that opens this machine's secrets is not here: {key_path()}. Bring that file back from where you "
            f"keep a copy of it; a secret saved on another machine opens with that machine's file") from None
    made = key_path().with_name(MADE_NAME)
    if not made.exists():                            # a key from before this mark was kept
        try:
            made.touch(mode=0o600)
        except OSError:                              # silent-ok: a home that cannot be written still opens its secrets
            pass
    return key


def _load_or_create_key() -> bytes:
    """The key, created `0600` BY THE SYSCALL THAT CREATES IT."""
    path, made = key_path(), key_path().with_name(MADE_NAME)
    if path.exists():
        return _load_key()
    if made.exists():
        raise SecretUnavailable(
            f"this machine had a key for its secrets, and it is not here: {path}. Bring that file back from where you keep a "
            f"copy. If it is lost for good, no stored value can be opened again: delete {made}, and a new key is made")

    from cryptography.fernet import Fernet

    key = Fernet.generate_key()
    paths.private_home()                             # creates 0700 if absent
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key + b"\n")
    finally:
        os.close(fd)
    made.touch(mode=0o600)
    return key


def _fernet(load=_load_key):
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:                       # the `secrets` extra; the installers include it
        raise SecretUnavailable(
            "storing a secret needs the `cryptography` package — add it with "
            "`engram extras add secrets`; refusing to write plaintext"
        ) from exc
    try:
        return Fernet(load())
    except SecretUnavailable:
        raise
    except (OSError, ValueError) as exc:
        raise SecretUnavailable(f"the secret key at {key_path()} is unusable: {exc}") from exc


def seal(value: str) -> str:
    """`value` → `enc:v1:<token>`. Idempotent: an already-sealed value is returned unchanged, so a re-save
    or a migration cannot double-encrypt and strand the credential.
    """
    return value if is_sealed(value) else _encrypt(value)


def _encrypt(value: str) -> str:
    """Whatever the value looks like: what a person gives is never taken for something encrypted already."""
    if not str(value).strip():
        raise SecretUnavailable("refusing to seal an empty secret — there is nothing to protect")
    token = _fernet(_load_or_create_key).encrypt(str(value).encode("utf-8"))
    return PREFIX + token.decode("ascii")


def is_sealed(value: str) -> bool:
    return str(value or "").startswith(PREFIX)


def unseal(value: str) -> str:
    """`enc:v1:<token>` → the plaintext. Raises rather than returning the ciphertext on failure: a caller
    that printed `enc:v1:…` as if it were the password would look like it worked.
    """
    if not is_sealed(value):
        raise SecretUnavailable("this value is not sealed — refusing to present it as decrypted")
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretUnavailable(
            f"the key in {key_path()} is not the one this secret was sealed with — it was sealed on another "
            f"machine, or the key file was replaced") from exc


#: What every door says that used to take a value: the one way in.
DOOR = ("a secret is given by a person, never through an agent or on a command line: a value passed that way stays in the "
        "conversation. Ask the person to run `engram secret add <name>` in a terminal of their own; it asks for the value "
        "and hides it. A program then uses it with `engram secret run <name> -- <command>`")

KIND = "secret"
_PAGE = "secret-"                              # what the page of a secret stored by `add` begins with


class Stored(NamedTuple):
    """One stored secret: everything but its value."""
    name: str
    about: str
    project: str
    changed: str                               # the day its value was given
    page: Path
    sealed: str
    beside: str                                # plain text next to it: an older `extend` put a new value there


class NoSuchSecret(KeyError):
    """No stored secret has this name."""


class Taken(ValueError):
    """The name is stored already, or one that gives the same environment variable is."""


def variable(name: str) -> str:
    """The environment variable `run` puts a secret in: `shop-mail` is `SHOP_MAIL`."""
    var = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()
    return f"_{var}" if var[:1].isdigit() else var


def _page_names(root: Path) -> list[str]:
    """The pages that can hold a secret, without reading the store: the rows of its index, and what is
    still owed one.
    """
    from engram import pending, router
    from engram.store import Store
    index = Store(root).index_path_for("secrets")
    names = [n for n, _row in router._index_rows(index.read_text(encoding="utf-8"))] if index.exists() else \
        [p.stem for p in Store(root).pages_dir.glob(f"{_PAGE}*.md")]
    return list(dict.fromkeys(names + [e.get("page", "") for e in pending.entries(root)
                                       if str(e.get("page", "")).startswith(_PAGE)]))


def _read(path: Path) -> "Stored | None":
    """The secret on this page, or `None` when the page is something else. Its value stays sealed."""
    from engram import schema
    front, body = (re.split(r"(?m)^---[ \t]*$", path.read_text(encoding="utf-8"), maxsplit=2) + ["", ""])[1:3]
    fm = dict(re.findall(r"(?m)^(\w+):[ \t]*(.*?)\s*$", front))
    if fm.get("kind") != KIND:
        return None
    slots = schema.parse_slots(KIND, body)
    value = slots.get("value", "")
    sealed, beside = (value.split(None, 1) + [""])[:2] if is_sealed(value) else ("", value)
    return Stored(slots.get("id", ""), slots.get("ask", ""), fm.get("projects", "").strip("[]"),
                  fm.get("changed") or fm.get("created", ""), path, sealed, beside.strip())


def stored(root: Path) -> list[Stored]:
    """Every stored secret, by name."""
    from engram.store import Store
    paths_ = (Store(root).pages_dir / f"{page}.md" for page in _page_names(Path(root)))
    return sorted(filter(None, (_read(p) for p in paths_ if p.is_file())), key=lambda s: s.name.lower())


#: A line of a key file, or the value on a line of a settings file: 16 letters and digits or more in one piece.
_PIECE = re.compile(r"""(?:[\w.-]+\s*[:=]\s*)?["']?([A-Za-z0-9+/_-]{16,}={0,2})["']?""")


def spellings(value: str) -> tuple[str, ...]:
    """How a value can stand in a text: as it is, as it is written inside JSON and inside JSON in JSON,
    and, for one of several lines, quoted as on a page, and each piece of a key in it alone. Never a
    whole line of words: a settings file is a value too, and `apiVersion: v1` stands in many a page.
    """
    def _json(v: str) -> list[str]:
        return [json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1]]
    out = [value, *_json(value), *(w for v in _json(value) for w in _json(v))]
    if "\n" in value:
        lines = value.split("\n")
        out.append("\n".join(f"> {ln}" if ln else ">" for ln in lines)[2:])
        for m in filter(None, (_PIECE.fullmatch(ln.strip()) for ln in lines)):
            piece = m.group(1)
            if all(re.search(p, piece) for p in ("[a-z]", "[A-Z]", "[0-9]")) and ("/" not in piece or len(piece) >= 40):
                out.append(piece)
    return tuple(dict.fromkeys(out))


def _opened(root: Path) -> "Iterator[tuple[Stored, str | SecretUnavailable]]":
    """Each stored secret with its value, or with why it does not open. One that fails says nothing about
    the next.
    """
    for s in stored(root):
        try:
            yield s, unseal(s.sealed) if s.sealed else ""
        except SecretUnavailable as exc:       # silent-ok: handed on; every caller says it
            yield s, exc


def unopened(root: Path) -> dict[str, str]:
    """The stored secrets that do not open here, and why: nobody can look for their values."""
    return {s.name: str(v) for s, v in _opened(root) if isinstance(v, SecretUnavailable)}


def find(root: Path, name: str) -> Stored:
    """The stored secret with exactly this name. A part of a name never matches: `db` is not `a-db-test`."""
    for s in stored(root):
        if s.name == name:
            return s
    raise NoSuchSecret(name)


def value_of(root: Path, name: str) -> str:
    """The plaintext of one stored secret, for the code that hands it on: `run` to a program, `copy` to a
    clipboard.
    """
    return unseal(find(root, name).sealed)


def recognisable(value: str) -> bool:
    """May `value` be looked for in text? Not when it is short, or one plain word or number: a password
    `postgres` would take that word out of everything that is recorded.
    """
    kinds = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]"))
    return len(value) >= 8 and (kinds >= 2 or len(value) >= 16)


#: The store the running command works on; without one, the store this machine is configured for.
_ROOT: "Path | None" = None
_KNOWN: "tuple[object, tuple[str, ...]]" = (None, ())


@contextmanager
def of_store(root: Path) -> Iterator[None]:
    """For the length of a command, the stored values to recognise are those of `root`."""
    global _ROOT
    before, _ROOT = _ROOT, Path(root)
    try:
        yield
    finally:
        _ROOT = before


def _stamp(path: Path) -> "tuple[int, int] | None":
    try:
        st = path.stat()
    except OSError:                            # silent-ok: not there is an answer
        return None
    return st.st_mtime_ns, st.st_size


def known_values() -> tuple[str, ...]:
    """Every stored value that may be looked for, in each of its spellings, the longest first. A machine
    with no secret pays one `stat`; the values are opened once for a process, and again when what is
    stored has changed.
    """
    global _KNOWN
    key = _stamp(key_path())
    if key is None:
        return ()
    from engram import config, pending
    root = _ROOT or config.default_store()
    now = (str(key_path()), key, str(root), _stamp(root / "index-secrets.md"), _stamp(pending.path(root)))
    if _KNOWN[0] != now:
        values: set[str] = set()
        failed: "Exception | None" = None
        try:
            for s, opened in _opened(root):
                if isinstance(opened, SecretUnavailable):
                    failed = opened
                for value in ("" if isinstance(opened, SecretUnavailable) else opened, s.beside):
                    if recognisable(value):
                        values.update(spellings(value))
        except (OSError, ValueError) as exc:
            failed = exc
        if failed:
            from engram import logs
            logs.swallowed("secrets", "opening the stored values that are kept out of what is recorded", failed, advisory=False)
        _KNOWN = (now, tuple(sorted(values, key=len, reverse=True)))
    return _KNOWN[1]


def add(root: Path, name: str, value: str, *, about: str = "", project: str = "", replace: bool = False) -> Stored:
    """Store `value` under `name`, sealed before a byte of it is written. A stored name needs `replace`,
    and keeps what was said about it unless something new is.
    """
    from datetime import date
    from engram import pending, projects, schema
    from engram.store import Store
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) and not any(s.name == name for s in stored(root)):
        raise ValueError("a name is letters, digits, `-`, `_` and `.`, at most 64 of them: for example `shop-mail`")
    from engram import secrets
    if (value and value in f"{name}\n{about}") or (secrets.stored_values(f"{name}\n{about}")[1]):
        raise ValueError("the name and what is said about a secret are readable: no secret's value may stand in them")
    here = stored(root)
    old = next((s for s in here if s.name == name), None)
    if not old and re.fullmatch(r"PATH|HOME|SHELL|USER|PWD|IFS|TMPDIR|TEMP|TMP|(LD|DYLD)_.*|PYTHON(PATH|HOME|STARTUP)", variable(name)):
        raise ValueError(f"a program would get it as ${variable(name)}, which means something else to it: choose another name")
    same = next((s for s in here if s is not old and variable(s.name) == variable(name)), None)
    if same:
        raise Taken(f"{same.name!r} is stored, and both would be ${variable(name)} for a program: choose another name")
    if old and not replace:
        raise Taken(f"{name!r} is stored already: `--replace` puts the new value in its place. Once replaced, the old value "
                    f"is not known any more: run `engram redact-keys --apply` first if it may stand in saved pages")
    shut = unopened(root)
    if shut and len(shut) == sum(1 for s in here if s.sealed):     # a second key beside the first: half the store would open with neither
        raise SecretUnavailable(f"nothing was stored, because the secrets already here cannot be opened: {next(iter(shut.values()))}. "
                                f"Given up on them? `engram secret remove <name>` each ({', '.join(shut)})")
    page, n = old.page if old else None, 1
    while page is None or (not old and page.exists()):             # a page of that name is somebody else's
        if page and _read(page) and _read(page).name == name:
            raise Taken(f"{name!r} is stored already, and the index does not list it: run `engram reindex`, then look again")
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + (f"-{n}" if n > 1 else "")
        page, n = Store(root).pages_dir / f"{_PAGE}{slug}.md", n + 1
    today = date.today().isoformat()
    front = re.search(r"(?m)^created:\s*(\S+)", page.read_text(encoding="utf-8")) if old else None
    text = schema.render(KIND, {"id": name, "ask": about or (old.about if old else "") or name, "value": _encrypt(value)},
                         name=page.stem, projects=[project or (old.project if old else "") or projects.resolve_here(root)],
                         created=front.group(1) if front else today, extra={"writer": schema.WRITER_OPERATOR, "changed": today})
    pending.write_page(page, text, credentials=pending.WRITER)
    pending.owe_index(root, page.stem)
    return find(root, name)


def remove(root: Path, name: str) -> None:
    """Take a secret out of the store: its sealed value is deleted, and its page's name reads as retired."""
    from engram import retire
    retire.retire(Path(root), find(root, name).page.stem, "the secret was removed")["kept"].unlink()


def held(root: Path) -> int:
    """How many secrets the store holds: the pages whose value only this machine's key opens."""
    return len(stored(root))
