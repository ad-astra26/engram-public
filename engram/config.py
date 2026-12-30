"""User-settable configuration."""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


def machine_config_path() -> Path:
    """The machine-scope config file. `$ENGRAM_HOME` moves the whole engram home, `~/.engram` by default."""
    from engram.paths import private_home_path
    return private_home_path() / "config.toml"


#: where a file engram WRITES, or a message it prints, sends its reader for the settings: the command every
#: install has and the public page. The longer settings document is kept with the source and is in no release.
SEE = "`engram config` lists every setting; https://engram.is/docs/setup.html"


def machine_secrets_path() -> Path:
    """The machine-scope SECRETS file, `~/.engram/secrets.toml` — owner-only, never in the sync set."""
    from engram.paths import private_home_path
    return private_home_path() / "secrets.toml"


DEFAULT_SYNC_POLL_INTERVAL_SECONDS = 5.0

DEFAULT_ACCOUNT_SERVICE_ORIGIN = "https://engram.is"


MACHINE_LOCAL_KEYS = ("sync_enabled", "sync_transport", "sync_poll_interval",
                      "account_service_origin", "account_id",
                      "recall_eval_set",                                # a path on THIS box
                      "backup_enabled")                                 # off only where the machine is backed up whole

MACHINE_ONLY_KEYS = ("llm_before_call",)

MACHINE_LOCAL_SECTION_KEYS: dict[str, tuple[str, ...]] = {"llm": ("base_url",)}

#: `[section]` tables whose values are credentials. Kept as a table list rather than a key pattern
#: because "does this LOOK like a secret?" already has exactly one owner (`engram.secrets`), and a
#: second opinion about what is private is how one of them eventually ships a key.
_SECRET_TABLES = ("llm",)
_SECRET_KEYS = ("api_key", "ollama_cloud_api_key", "ollama_api_key", "token", "secret")


def machine_secret(table: str, *keys: str) -> str | None:
    """The first present value of `keys` in `[table]` of the machine secrets file, or `None`."""
    path = machine_secrets_path()
    if not path.exists():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8")).get(table, {})
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for k in keys:
        if data.get(k):
            return str(data[k])
    return None


def machine_section_value(section: str, key: str) -> object | None:
    """`[section] key` of this machine's own config file, or `None` when the file names none."""
    path = machine_config_path()
    if not path.exists():
        return None
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(section)
    except (OSError, tomllib.TOMLDecodeError):   # silent-ok: an unreadable machine file names no value; the next source answers
        return None
    return table.get(key) if isinstance(table, dict) else None


def is_machine_local(key: str) -> bool:
    """Is `key` (`name` or `section.name`) written to this machine's own file by `set_value`?"""
    section, _, name = key.rpartition(SECTION_SEP)
    return key in MACHINE_ONLY_KEYS or name in MACHINE_LOCAL_SECTION_KEYS.get(section, ())


def migrate_machine_local(root: Path) -> dict[str, list[str]]:
    """Move credentials and box wiring OUT of `<root>/config.toml` into machine scope. Idempotent."""
    root = Path(root)
    path = root / "config.toml"
    if not path.exists():
        return {"secrets": [], "wiring": []}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {"secrets": [], "wiring": []}

    secrets = {t: {k: v for k, v in data.get(t, {}).items() if k in _SECRET_KEYS and v}
               for t in _SECRET_TABLES if isinstance(data.get(t), dict)}
    secrets = {t: kv for t, kv in secrets.items() if kv}
    wiring = {k: data[k] for k in MACHINE_LOCAL_KEYS if k in data}
    # a section's machine-local settings move with the wiring. The machine's own answer is kept when it has
    # one (it is the one `machine_section_value` readers already use); the store's copy is then only removed.
    local = {t: {k: data[t][k] for k in keys if k in data[t]}
             for t, keys in MACHINE_LOCAL_SECTION_KEYS.items() if isinstance(data.get(t), dict)}
    local = {t: kv for t, kv in local.items() if kv}
    if not secrets and not wiring and not local:
        return {"secrets": [], "wiring": []}

    if secrets:
        # ONE key at a time through the one editor. This re-serialised the secrets file, dropping its
        # comments — and an UNPARSEABLE secrets file read as `{}`, so every credential in it was overwritten.
        # `edit_key` refuses that file instead (`ConfigEditRefused`): the store's copy stays where it is.
        for table, kv in secrets.items():
            for k, v in kv.items():
                set_machine_secret(table, k, v)            # the store's answer wins; it is the live one

    if wiring:
        for key, value in wiring.items():
            set_machine_value(key, value)

    for table, kv in local.items():
        for k, v in kv.items():
            if machine_section_value(table, k) is None:
                set_machine_section_value(table, k, v)

    _strip_from_store_config(path, {t: {**secrets.get(t, {}), **local.get(t, {})} for t in {*secrets, *local}},
                             tuple(wiring))
    return {"secrets": sorted(f"{t}.{k}" for t, kv in secrets.items() for k in kv),
            "wiring": sorted(wiring) + sorted(f"{t}{SECTION_SEP}{k}" for t, kv in local.items() for k in kv)}


def _strip_from_store_config(path: Path, secrets: dict, wiring: tuple[str, ...]) -> None:
    """Remove the migrated keys from the store config, preserving every other line verbatim."""
    gone = {k for kv in secrets.values() for k in kv} | set(wiring)
    out, table = [], ""
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            table = stripped[1:-1]
        elif (m := re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)):
            key = m.group(1)
            in_secret_table = table in secrets and key in secrets.get(table, {})
            if in_secret_table or (not table and key in wiring):
                continue
        out.append(line)
    # drop a section header left with no keys under it
    pruned: list[str] = []
    for i, line in enumerate(out):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            rest = [x.strip() for x in out[i + 1:]]
            nxt = next((x for x in rest if x and not x.startswith("#")), "")
            if not nxt or nxt.startswith("["):
                continue
        pruned.append(line)
    from engram.paths import atomic_write
    atomic_write(path, "\n".join(pruned).strip("\n") + "\n" if any(x.strip() for x in pruned) else "",
                 private=True)                       # aside then rename — a crash never empties it


class ConfigEditRefused(ValueError):
    """`edit_key` would have changed something other than the one key it was asked to set — nothing was
    written.
    """


_HEADER_LINE = re.compile(r"^[^\S\n]*\[")


def _toml_value(v: object) -> str:
    """A value `edit_key` may write: a scalar, or a list of scalars. Anything else is refused, never
    stringified — stringifying a list is how `[projects]` turned into `"['…']"`.
    """
    if isinstance(v, list):
        if not all(isinstance(x, (str, int, float, bool)) for x in v):
            raise ConfigEditRefused(f"cannot write {v!r}: a list of scalars only")
        return "[" + ", ".join(_toml_scalar(x) for x in v) + "]"
    if isinstance(v, (str, int, float, bool)):
        return _toml_scalar(v)
    raise ConfigEditRefused(f"cannot write a {type(v).__name__} as one TOML value")


def _comment_start(rest: str) -> int:
    """Where a trailing `# comment` begins in the text after `=` — the first `#` outside a string, or -1."""
    quote, i = "", 0
    while i < len(rest):
        c = rest[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "#":
            return i
        i += 1
    return -1


def edit_key(path: Path, key: str, value: object, table: str | None = None, header: str = "",
             adopt_default: bool = False) -> Path:
    """Set ONE key in a TOML file by editing its ONE line — the only writer of engram's config files."""
    import copy
    from engram import paths
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else header
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"{path} does not parse as TOML ({exc}) — fix it by hand; nothing was written") from exc
    rendered = _toml_value(value)
    lines = text.splitlines(keepends=True)
    if table is None:
        start = 0
        end = next((i for i, ln in enumerate(lines) if _HEADER_LINE.match(ln)), len(lines))
    else:
        head = re.compile(rf"^[^\S\n]*\[[^\S\n]*{re.escape(table)}[^\S\n]*\][^\S\n]*(#.*)?$")
        at = next((i for i, ln in enumerate(lines) if head.match(ln.rstrip("\r\n"))), None)
        if at is None:
            start = end = None
        else:
            start = at + 1
            end = next((i for i in range(start, len(lines)) if _HEADER_LINE.match(lines[i])), len(lines))
    keyline = re.compile(rf"^([^\S\n]*){re.escape(key)}([^\S\n]*=[^\S\n]*)(.*?)(\r?\n)?$")
    if start is None:                                             # the table does not exist yet: append it
        body = "".join(lines)
        if body and not body.endswith("\n"):
            body += "\n"
        new_text = body + ("\n" if body.strip() else "") + f"[{table}]\n{key} = {rendered}\n"
    else:
        hit = next((i for i in range(start, end) if keyline.match(lines[i])), None)
        if hit is not None:
            m = keyline.match(lines[hit])
            rest = m.group(3)
            c = _comment_start(rest)
            tail = ""
            if c >= 0:
                gap = rest[:c][len(rest[:c].rstrip()):]
                tail = (gap or " ") + rest[c:]
            lines[hit] = f"{m.group(1)}{key}{m.group(2)}{rendered}{tail}{m.group(4) or chr(10)}"
        else:
            default_line = re.compile(rf"^[^\S\n]*#[^\S\n]*{re.escape(key)}[^\S\n]*=")
            held = [i for i in range(start, end) if default_line.match(lines[i])] if adopt_default else []
            if held:
                eol = "\r\n" if lines[held[0]].endswith("\r\n") else "\n"
                lines[held[0]] = f"{key} = {rendered}{eol}"
            else:
                kv = [i for i in range(start, end) if lines[i].strip() and not lines[i].lstrip().startswith("#")]
                at = (kv[-1] + 1) if kv else start
                if at > 0 and not lines[at - 1].endswith("\n"):
                    lines[at - 1] += "\n"
                lines.insert(at, f"{key} = {rendered}\n")
        new_text = "".join(lines)
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"setting {key} in {path} would not parse ({exc}) — nothing was written") from exc
    expected = copy.deepcopy(before)
    (expected if table is None else expected.setdefault(table, {}))[key] = value
    if after != expected:
        raise ConfigEditRefused(f"setting {key} in {path} would have changed other settings too — nothing was written; "
                                f"edit the file by hand")
    path.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write(path, new_text, private=True)
    return path


def append_section(path: Path, section: str, block: str) -> bool:
    """Append `[section]`'s commented `block` once, after everything else. Returns whether it was added."""
    import copy
    from engram import paths
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"{path} does not parse as TOML ({exc}) — fix it by hand; nothing was written") from exc
    if section in before:
        return False
    new_text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + block
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"appending [{section}] to {path} would not parse ({exc})") from exc
    expected = copy.deepcopy(before)
    expected[section] = after.get(section, {})
    if after != expected:
        raise ConfigEditRefused(f"appending [{section}] to {path} would have changed other settings — nothing written")
    paths.atomic_write(path, new_text, private=True)
    return True


def damaged_project_lists(root: Path) -> dict[str, list[str]]:
    """`[projects]` declarations an old `engram config-set` turned into text, with the list each one was."""
    import ast
    path = Path(root) / "config.toml"
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("projects") or {}
    except (OSError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    for name, v in table.items() if isinstance(table, dict) else ():
        if not (isinstance(v, str) and v.startswith("[") and v.endswith("]")):
            continue
        try:
            got = ast.literal_eval(v)
        except (ValueError, SyntaxError):          # silent-ok: not the damage's shape — the reader names it as it is
            continue
        if isinstance(got, list) and got and all(isinstance(x, str) and x for x in got):
            out[str(name)] = got
    return out


def set_machine_value(key: str, value: object) -> Path:
    """Set ONE machine-scope key in `~/.engram/config.toml` — its top-level line only (`edit_key`)."""
    return edit_key(machine_config_path(), key, value,
                    header=f"# engram machine config — WHERE the store is, and how THIS BOX is wired. {SEE}\n")


def set_machine_section_value(section: str, key: str, value: object) -> Path:
    """Set ONE key in `[section]` of this machine's own config file, through `edit_key`."""
    return edit_key(machine_config_path(), key, value, table=section,
                    header=f"# engram machine config — WHERE the store is, and how THIS BOX is wired. {SEE}\n")


def set_machine_secret(table: str, key: str, value: str) -> Path:
    """Set ONE key in `[table]` of `~/.engram/secrets.toml`, preserving the rest of the file (`edit_key`)."""
    return edit_key(machine_secrets_path(), key, value, table=table,
                    header="# engram machine SECRETS — never synced, never in a backup of the store. https://engram.is/docs/setup.html\n")


def default_store() -> Path:
    """WHERE the store is, when the caller names none — **the ONE resolver**."""
    env = os.environ.get("ENGRAM_STORE")
    if env:
        return Path(env).expanduser()
    from engram.paths import private_home_path
    return configured_store() or private_home_path() / "store"


def configured_store(path: Path | None = None) -> Path | None:
    """The configured store location, or `None` if the user has not set one."""
    path = path or machine_config_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:      # noqa: BLE001 — this is read on every hook; the promise above
                           # is what every caller relies on, so it may not depend on the exception
                           # type a future config format raises. `ValueError` covers today's
                           # `TOMLDecodeError`; it does not cover tomorrow's.
        return None
    value = data.get("store")
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser()


def set_configured_store(root: Path, path: Path | None = None) -> Path:
    """Record `root` as the machine's store location, preserving any other keys in the file."""
    path = path or machine_config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    # the one editor — its top-level `store` line only (a `store` key inside a table is another key), the
    # rest of the file byte-for-byte, aside then rename. TOML-escaped there: `"C:\Users"` is an escape sequence.
    return edit_key(path, "store", str(root),
                    header=f"# engram machine config — WHERE the store is. {SEE}\n")


#: Keys that WERE settings and are gone, each with the reason — a config still setting one is told why.
RETIRED_KEYS = {
    "daemon_background_mode": "no lane is gated on activity — the token lane spends whenever there is work and budget",
    "site_origin": "the engine checks no web site any more; remove the line with `engram config-unset site_origin`",
    "site_host": "the engine checks no web site any more; remove the line with `engram config-unset site_host`",
}


@dataclass(frozen=True)
class Config:
    #: how many pages `engram ask` returns by default. Higher = more recall per query, more bytes read.
    ask_default_k: int = 5
    disk_floor_mb: int = 2048

    daemon_memory_max: str = "1.5G"

    daemon_cpu_quota: str = "200%"

    project_strategy: str = "repo"
    context_dispute_threshold: int = 5
    queue_record_ttl_h: int = 504
    #: The work lane's period. Declared here because the queue's claim timeout DERIVES from it
    #: (`queue.claim_timeout_minutes`).
    daemon_work_interval_s: int = 300
    #: the FAST lane's period. Its cycle: for each session with pending `raw/` records, read
    #: that session's trace ONCE and enrich all of them. Bounded by WALL TIME (~5 s), never by tokens.
    daemon_fast_interval_s: int = 60
    llm_tokens_per_day: int = 350000
    frames_enabled: bool = False
    llm_price_in_per_mtok: float = 0.0
    #: USD per MILLION OUTPUT tokens. Separate from the input rate because providers charge
    #: the two directions differently — often 3-5x more for output — so one blended number
    #: cannot price a real bill. `0.0` means UNKNOWN and `engram stats` says so.
    llm_price_out_per_mtok: float = 0.0
    #: missed periods before a lane, or a claim, is considered stalled. *"One miss can be a long
    #: cycle; two is a pattern"* — a natural boundary rather than a tuned value.
    lane_stall_periods: int = 2
    dispute_verdict_ttl_days: int = 30

    max_contexts_per_page: int = 0
    #: distinct projects that must independently link a page before it earns an auto `cross-ref`
    #: attestation. Higher = stronger independent corroboration required, fewer
    #: auto-cross-refs. Links from within ONE project never count — corroboration must be independent.
    cross_ref_min_projects: int = 2
    #: how many live sessions on one (overlapping) subsystem count as CONTENTION in the work ledger.
    #: Higher = only busier collisions are flagged; 2 flags any two sessions on one subsystem.
    work_contention_min_sessions: int = 2
    session_presumed_dead_after_hours: int = 48
    profile: str = "minimal"

    #: How often the daemon runs one maintenance cycle, in seconds. Was a literal `3600` in THREE
    #: places (the watchdog, the systemd unit, and the CLI default), so changing the cadence meant
    #: editing code in every one of them and hoping none was missed.
    daemon_interval: float = 3600.0

    idea_synthesis: bool = False

    advisor_cards: bool = False

    hot_index_max_bytes: int = 98304


    backup_dir: str = ""
    #: whether the daily run writes its encrypted snapshot. ON by default: on a stranger's machine it may be the
    #: only copy. Turned off per MACHINE (machine config), where something else already backs the whole machine up.
    backup_enabled: bool = True
    recall_eval_set: str = ""
    llm_before_call: str = ""

    sync_enabled: bool = False

    sync_transport: str = ""

    sync_poll_interval: float = DEFAULT_SYNC_POLL_INTERVAL_SECONDS

    #: the origin of this machine's account service.
    account_service_origin: str = DEFAULT_ACCOUNT_SERVICE_ORIGIN

    account_id: str = ""

    def enables(self, feature: str) -> bool:
        """Is a heavy, opt-in feature active under this profile? Core recall/lint/daemon are always on; the
        heavy pieces (`llm` / `embeddings` / `anchor`) run only under the `full` profile, so nothing costly
        turns on by accident just because a dependency or an API key happens to exist.
        """
        if feature not in _HEAVY_FEATURES:
            return True
        return self.profile == "full"


#: the opt-in, resource-heavy features gated by the `full` profile — every other feature is always on.
_HEAVY_FEATURES = {"llm", "embeddings", "anchor"}


def load(root: Path) -> Config:
    """The defaults, overridden by `<root>/config.toml` when present. Unknown keys warn (never fatal); each
    override is coerced to its field's type so a mistyped value fails loudly, not silently.
    """
    path = Path(root) / "config.toml"
    data: dict[str, object] = {}
    if path.exists():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    _travelled = [k for k in MACHINE_ONLY_KEYS if k in data]
    data = {k: v for k, v in data.items() if k not in MACHINE_ONLY_KEYS}     # the store may never name code to run
    for k in _travelled:
        print(f"engram config: {k!r} in {path} is ignored — it is read from this machine's own file only "
              f"({machine_config_path()})", file=sys.stderr)
    mpath = machine_config_path()
    if mpath.exists():
        try:
            machine = tomllib.loads(mpath.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            machine = {}
        data.update({k: v for k, v in machine.items() if k in MACHINE_LOCAL_KEYS})
        data.update({k: v for k, v in machine.items() if k in MACHINE_ONLY_KEYS})
        for key in machine:                              # a RETIRED key is reported from this file too: one machine's settings
            if key in RETIRED_KEYS and not isinstance(machine[key], dict):
                print(f"engram config: retired key {key!r} in {mpath} — ignored ({RETIRED_KEYS[key]})", file=sys.stderr)
    if not data:
        return Config()
    known = {f.name: f.type for f in fields(Config)}
    defaults = Config()
    overrides: dict[str, object] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            continue  # a [section] table (e.g. [llm]) is section-scoped config read by its owning
                      # module, not a flat tunable — never a false "unknown key" warning.
        if key not in known:
            why = RETIRED_KEYS.get(key)
            print(f"engram config: {'retired' if why else 'unknown'} key {key!r} in {path} — ignored"
                  f"{' (' + why + ')' if why else ' (`engram config` lists the known ones)'}", file=sys.stderr)
            continue
        overrides[key] = type(getattr(defaults, key))(value)   # coerce to the default's type
    return Config(**overrides) if overrides else defaults


def describe() -> list[tuple[str, object, str]]:
    """`(name, default, help)` for EVERY setting — the whole user-facing surface, derived."""
    helps: dict[str, str] = {}
    buf: list[str] = []
    for line in Path(__file__).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#:"):
            buf.append(stripped[2:].strip())
        elif (m := re.match(r"^([a-z_][a-z0-9_]*)\s*:\s*[A-Za-z]", stripped)) and buf:
            helps[m.group(1)] = " ".join(x for x in buf if x)
            buf = []
        elif stripped and not stripped.startswith("#"):
            buf = []
    d = Config()
    return [(f.name, getattr(d, f.name), helps.get(f.name, "")) for f in fields(Config)]


class ConfigKeyError(ValueError):
    """An unknown setting name, or a value that cannot be its field's type."""


def _unknown_setting(key: str, known) -> ConfigKeyError:
    """What an unknown top-level name is told: its dotted name when a section declares it (the bare
    `heavy_max_output_tokens` is what its own description invites a person to type), else every known
    setting.
    """
    meant = [dotted for dotted, _d, _m in describe_sections() if dotted.split(SECTION_SEP, 1)[1] == key]
    if meant:
        return ConfigKeyError(f"unknown setting {key!r} — did you mean {' or '.join(meant)}? "
                              f"A section's setting is named <section>{SECTION_SEP}<key>.")
    return ConfigKeyError(f"unknown setting {key!r}. Known: {', '.join(sorted(known))} — and the section settings "
                          f"`engram config` lists (<section>{SECTION_SEP}<key>)")


def set_value(root: Path, key: str, raw: str) -> object:
    """Set ONE setting in `<root>/config.toml` and return the stored value."""
    if SECTION_SEP in key:
        return set_section_value(root, key, raw)          # `llm.heavy_max_output_tokens` — a section's setting
    if key in MACHINE_ONLY_KEYS:
        return set_machine_only(key, raw)                 # this machine's file, never the store's
    known = {f.name: getattr(Config(), f.name) for f in fields(Config)}
    if key not in known:
        raise _unknown_setting(key, known)
    default = known[key]
    try:
        if isinstance(default, bool):                 # MUST precede int — bool is a subclass of int
            low = raw.strip().lower()
            if low not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                raise ValueError(f"expected a boolean (true/false), got {raw!r}")
            value: object = low in ("true", "1", "yes", "on")
        else:
            value = type(default)(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigKeyError(
            f"{key} must be {type(default).__name__}: {exc}") from exc

    edit_key(Path(root) / "config.toml", key, value,
             header=f"# engram store config — HOW this store behaves. {SEE}\n"
                    "# Written by `engram config-set`; hand-editing is fine too.\n")
    return value


def remove_key(path: Path, key: str) -> Path:
    """Remove ONE top-level key from a TOML file by removing its ONE line; every other byte stays
    (`edit_key`'s rule).
    """
    from engram import paths
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"{path} does not parse as TOML ({exc}) — fix it by hand; nothing was written") from exc
    lines = text.splitlines(keepends=True)
    end = next((i for i, ln in enumerate(lines) if _HEADER_LINE.match(ln)), len(lines))
    keyline = re.compile(rf"^[^\S\n]*{re.escape(key)}[^\S\n]*=")
    hit = next((i for i in range(end) if keyline.match(lines[i])), None)
    if hit is None or isinstance(before.get(key), dict):
        raise ConfigKeyError(f"{path} sets no {key!r} at its top level: nothing to remove")
    new_text = "".join(lines[:hit] + lines[hit + 1:])
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditRefused(f"removing {key!r} would leave {path} unreadable ({exc}): its value spans more than "
                                "one line — remove it by hand; nothing was written") from exc
    if after != {k: v for k, v in before.items() if k != key}:
        raise ConfigEditRefused(f"removing {key!r} would change another setting of {path} — nothing was written")
    paths.atomic_write(path, new_text, private=True)        # written aside and renamed over, as the editor writes
    return path


def unset_value(root: Path, key: str) -> list[Path]:
    """`engram config-unset`: remove `key` from the store's file and from this machine's file, wherever it
    is set, and say which. The key may be one engram no longer knows, which is the case the command
    exists for: a RETIRED key is ignored with a line on stderr at every command until its line is gone.
    Set in neither file: refused.
    """
    done = []
    for path in (Path(root) / "config.toml", machine_config_path()):
        try:
            done.append(remove_key(path, key))
        except ConfigKeyError:
            continue                                   # silent-ok: not set in this file; refused below when in neither
    if not done:
        raise ConfigKeyError(f"{key!r} is set neither in {Path(root) / 'config.toml'} nor in {machine_config_path()}: "
                             "nothing to remove")
    return done


def set_machine_only(key: str, raw: str) -> str:
    """Set a `MACHINE_ONLY_KEYS` setting in the machine's file; an empty value clears it."""
    value = raw.strip()
    if value:
        file, _, name = value.rpartition(":")
        target = Path(file).expanduser() if file else None
        if target is None or not name.isidentifier() or not target.is_absolute() or not target.is_file():
            raise ConfigKeyError(f"{key} is written `<whole path of a Python file>:<function in it>`, and the file "
                                 f"must exist; got {raw!r}")
        value = f"{target}:{name}"
    set_machine_value(key, value)
    return value


def _toml_scalar(v: object) -> str:
    """Render a scalar as TOML. `bool` before `int` again — `True` would otherwise emit `1`, which reads
    back as a truthy int and quietly stops being the boolean the user set.
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'


OWNED_SECTIONS = ("threads", "frames", "llm")        # `[llm]` is owned by `llm.config_block`


#: what joins a section to its setting in the name the config commands take: `llm.heavy_max_output_tokens`.
#: No top-level setting holds one, so the two kinds of name cannot collide.
SECTION_SEP = "."


def _owned_settings() -> dict:
    """Each owned section's declared `SETTINGS` — named STATICALLY (see `owned_block`)."""
    from engram import frames as _frames, llm as _llm, threads as _threads
    return {"threads": _threads.SETTINGS, "frames": _frames.SETTINGS, "llm": _llm.SETTINGS}


def _owned_values(root: Path, name: str) -> dict:
    """A section's settings as its owner reads them now. Each reader is named STATICALLY: a call through a
    module picked at run time is one `check_wiring` cannot see, and the reader would count as an orphan.
    """
    from engram import frames as _frames, llm as _llm, threads as _threads
    return {"threads": _threads.settings, "frames": _frames.settings, "llm": _llm.settings}[name](root)


def describe_sections() -> list[tuple[str, object, str]]:
    """`(section.key, default, meaning)` for every setting a section declares — beside `describe()`, which
    lists the top-level ones. Derived from each owner's `SETTINGS`, so a setting added there is
    settable, readable and listed.
    """
    owned = _owned_settings()
    return [(f"{name}{SECTION_SEP}{key}", default, meaning)
            for name in OWNED_SECTIONS for key, default, meaning in owned[name]]


def _section_key(dotted: str) -> tuple[str, str]:
    """`(section, key)` of a dotted name, or `ConfigKeyError` naming what there is."""
    section, _sep, key = dotted.partition(SECTION_SEP)
    if section not in OWNED_SECTIONS:
        raise ConfigKeyError(f"unknown section {section!r} in {dotted!r}. Sections: {', '.join(OWNED_SECTIONS)} "
                             f"(`engram config` lists every setting)")
    known = [k for k, _d, _m in _owned_settings()[section]]
    if key not in known:
        raise ConfigKeyError(f"unknown setting {dotted!r}. [{section}] has: "
                             f"{', '.join(f'{section}{SECTION_SEP}{k}' for k in known)}")
    return section, key


def section_value(root: Path, dotted: str) -> object:
    """ONE section setting as the product reads it now — through its owner's own reader."""
    section, key = _section_key(dotted)
    return _owned_values(root, section)[key]


def set_section_value(root: Path, dotted: str, raw: str) -> object:
    """Set ONE section setting in `<root>/config.toml` and return the stored value."""
    section, key = _section_key(dotted)
    try:
        if section == "llm":
            from engram import llm as _llm
            value: object = _llm.parse_setting(key, raw)
        else:
            try:
                value = int(raw.strip())
            except ValueError:
                raise ValueError(f"[{section}] {key} must be an integer, got {raw!r}") from None
    except ValueError as exc:
        raise ConfigKeyError(str(exc)) from exc
    if key in MACHINE_LOCAL_SECTION_KEYS.get(section, ()):
        set_machine_section_value(section, key, value)          # this machine's own file, never the store's
    else:
        edit_key(Path(root) / "config.toml", key, value, table=section, adopt_default=True)
    return value


def section_values(root, name: str, settings) -> dict[str, int]:
    """`[name]` of `<root>/config.toml`, validated against `settings` = `((key, default, meaning), …)`."""
    import sys
    out = {k: d for k, d, _m in settings}
    path = Path(root) / "config.toml"
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(name) or {} if path.exists() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: unreadable TOML, so [{name}] cannot be read: {exc}") from exc
    for key, value in table.items():
        if key not in out:
            print(f"engram config: unknown key {key!r} in [{name}] of {path} — ignored "
                  f"(known: {', '.join(out)})", file=sys.stderr)
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"[{name}] {key} must be an integer, got {value!r} in {path}")
        out[key] = value
    return out


def section_block(name: str, header: list[str], settings, values: dict | None = None) -> str:
    """The COMMENTED `[name]` section: a key the user did not set is written at its default, commented out
    (a pinned default cannot be told from a choice); only `values` are written live.
    """
    values = values or {}
    lines = [f"[{name}]", *[f"# {h}" for h in header],
             "# Each key is shown at its DEFAULT, commented out — a commented key follows engram's default",
             "# when it changes. Remove the leading '# ' to set your own value."]
    for key, default, meaning in settings:
        lines.append("")
        lines += [f"# {chunk}" for chunk in _wrap(meaning, 96)]
        lines.append(f"{key} = {values[key]}" if key in values else f"# {key} = {default}")
    return "\n".join(lines) + "\n"


def _wrap(text: str, width: int) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        out.append(cur)
    return out


def owned_block(name: str, values: dict | None = None) -> str:
    """The owning module's rendered section — for `init` and `config-set` alike. Named STATICALLY, never
    via `importlib`: a dynamic import hides the call from `check_wiring`, and the owners read as
    orphans.
    """
    from engram import frames as _frames, llm as _llm, threads as _threads
    return {"threads": _threads.config_block, "frames": _frames.config_block, "llm": _llm.config_block}[name](values)
