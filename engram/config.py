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


def machine_secrets_path() -> Path:
    """The machine-scope SECRETS file, `~/.engram/secrets.toml` — owner-only, never in the sync set."""
    from engram.paths import private_home_path
    return private_home_path() / "secrets.toml"


DEFAULT_SYNC_POLL_INTERVAL_SECONDS = 5.0

DEFAULT_ACCOUNT_SERVICE_ORIGIN = "https://engram.is"


MACHINE_LOCAL_KEYS = ("sync_enabled", "sync_transport", "sync_poll_interval",
                      "account_service_origin", "account_id",
                      "site_origin", "site_host",                       # only the box that deploys the site
                      "recall_eval_set",                                # a path on THIS box
                      "backup_enabled")                                 # off only where the machine is backed up whole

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
    if not secrets and not wiring:
        return {"secrets": [], "wiring": []}

    if secrets:
        dest = machine_secrets_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing: dict = {}
        if dest.exists():
            try:
                existing = tomllib.loads(dest.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError:
                existing = {}
        for table, kv in secrets.items():
            existing.setdefault(table, {}).update(kv)      # the store's answer wins; it is the live one
        from engram.paths import open_private_write
        lines = ["# engram machine SECRETS — never synced, never backed up with the store.",
                 "# Machine-scope settings: never synced, never in the store.", ""]
        for table, kv in existing.items():
            lines.append(f"[{table}]")
            lines += [f"{k} = {_toml_scalar(v)}" for k, v in kv.items()]
            lines.append("")
        with open_private_write(dest) as f:                # 0600 on the CREATING syscall
            f.write("\n".join(lines))

    if wiring:
        for key, value in wiring.items():
            set_machine_value(key, value)

    _strip_from_store_config(path, secrets, tuple(wiring))
    return {"secrets": sorted(f"{t}.{k}" for t, kv in secrets.items() for k in kv),
            "wiring": sorted(wiring)}


def _strip_from_store_config(path: Path, secrets: dict, wiring: tuple[str, ...]) -> None:
    """Remove the migrated keys from the store config, preserving every other line verbatim."""
    from engram.paths import open_private_write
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
    with open_private_write(path) as f:
        f.write("\n".join(pruned).strip("\n") + "\n" if any(x.strip() for x in pruned) else "")


def set_machine_value(key: str, value: object) -> Path:
    """Set ONE machine-scope key in `~/.engram/config.toml`, preserving the rest of the file."""
    path = machine_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from engram.paths import open_private_write
    text = path.read_text(encoding="utf-8") if path.exists() else \
        "# engram machine config — WHERE the store is, and how THIS BOX is wired. See docs/CONFIG.md.\n"
    line = f"{key} = {_toml_scalar(value)}"
    if re.search(rf"(?m)^\s*{re.escape(key)}\s*=", text):
        text = re.sub(rf"(?m)^\s*{re.escape(key)}\s*=.*$", line, text)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    with open_private_write(path) as f:
        f.write(text)
    return path


def set_machine_secret(table: str, key: str, value: str) -> Path:
    """Set ONE key in `[table]` of `~/.engram/secrets.toml`, preserving the rest of the file."""
    path = machine_secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from engram.paths import open_private_write
    text = path.read_text(encoding="utf-8") if path.exists() else \
        "# engram machine SECRETS — never synced, never in a backup of the store. See docs/CONFIG.md.\n"
    line = f"{key} = {_toml_scalar(value)}"
    section = re.search(rf"(?m)^\[{re.escape(table)}\]\s*$", text)
    if section is None:
        text = text.rstrip("\n") + f"\n\n[{table}]\n{line}\n"
    else:
        start = section.end()
        nxt = re.search(r"(?m)^\[", text[start:])
        end = start + (nxt.start() if nxt else len(text) - start)
        body = text[start:end]
        if re.search(rf"(?m)^[^\S\n]*{re.escape(key)}[^\S\n]*=", body):
            body = re.sub(rf"(?m)^[^\S\n]*{re.escape(key)}[^\S\n]*=.*$", line, body)
        else:
            body = body.rstrip("\n") + "\n" + line + "\n"
        text = text[:start] + body + text[end:]
    with open_private_write(path) as f:
        f.write(text)
    return path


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
                           # `TOMLDecodeError`; it does not cover tomorrow's. # missing, unreadable, or malformed TOML
        return None
    value = data.get("store")
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser()


def set_configured_store(root: Path, path: Path | None = None) -> Path:
    """Record `root` as the machine's store location, preserving any other keys in the file."""
    from engram.paths import open_private_write
    path = path or machine_config_path()
    # Owner-only, and the mode rides the create. This file names the live store, so a
    # group-WRITABLE copy of it is a way to repoint the daemon — the very attack the one-home rule
    # exists to close. The directory is hardened too: a 0600 file inside a 775 dir can be replaced.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    line = f'store = "{root}"'
    if re.search(r"(?m)^\s*store\s*=", text):
        text = re.sub(r"(?m)^\s*store\s*=.*$", line, text)
    else:
        text = (text.rstrip("\n") + "\n" if text.strip() else
                "# engram machine config — WHERE the store is. See docs/CONFIG.md.\n") + line + "\n"
    with open_private_write(path) as f:
        f.write(text)
    return path


#: Keys that WERE settings and are gone, each with the decision that removed it — a config still setting one is told why.
RETIRED_KEYS = {
    "daemon_background_mode": "no lane is gated on activity — the token lane spends whenever there is work and budget",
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
    #: work-lane period. Declared here because the queue's claim timeout DERIVES from it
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
    #: attestation (claim 7). Higher = stronger independent corroboration required, fewer
    #: auto-cross-refs. Links from within ONE project never count — corroboration must be independent.
    cross_ref_min_projects: int = 2
    #: how many live sessions on one (overlapping) subsystem count as CONTENTION in the work ledger
    #: Higher = only busier collisions are flagged; 2 flags any two sessions on one subsystem.
    work_contention_min_sessions: int = 2
    session_presumed_dead_after_hours: int = 48
    profile: str = "minimal"

    #: How often the daemon runs one maintenance cycle, in seconds. Was a literal `3600` in THREE
    #: places (the watchdog, the systemd unit, and the CLI default), so changing the cadence meant
    #: editing code in every one of them and hoping none was missed.
    daemon_interval: float = 3600.0

    idea_synthesis: bool = False

    advisor_cards: bool = True

    hot_index_max_bytes: int = 98304


    backup_dir: str = ""
    #: whether the daily run writes its encrypted snapshot. ON by default: on a stranger's machine it may be the
    #: only copy. Turned off per MACHINE (machine config), where something else already backs the whole machine up.
    backup_enabled: bool = True
    #: the PUBLIC site this box deploys (`https://engram.is`): the slow tick checks it serves the commit's bytes.
    #: Set only on that box (machine config); unset, nothing is checked and no `site-deployed` fault can exist.
    site_origin: str = ""
    #: the address the site deploy ships to; the check fails, naming both, when DNS sends the public elsewhere.
    site_host: str = ""
    recall_eval_set: str = ""

    sync_enabled: bool = False

    sync_transport: str = ""

    sync_poll_interval: float = DEFAULT_SYNC_POLL_INTERVAL_SECONDS

    #: the origin of this machine's account service.
    account_service_origin: str = DEFAULT_ACCOUNT_SERVICE_ORIGIN

    account_id: str = ""

    def enables(self, feature: str) -> bool:
        """Is a heavy, opt-in feature active under this profile ? Core recall/lint/daemon are always on; the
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
    mpath = machine_config_path()
    if mpath.exists():
        try:
            machine = tomllib.loads(mpath.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError:
            machine = {}
        data.update({k: v for k, v in machine.items() if k in MACHINE_LOCAL_KEYS})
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
                  f"{' (' + why + ')' if why else ' (see docs/CONFIG.md)'}", file=sys.stderr)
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


def set_value(root: Path, key: str, raw: str) -> object:
    """Set ONE setting in `<root>/config.toml` and return the stored value."""
    known = {f.name: getattr(Config(), f.name) for f in fields(Config)}
    if key not in known:
        raise ConfigKeyError(
            f"unknown setting {key!r}. Known: {', '.join(sorted(known))}")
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

    path = Path(root) / "config.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[key] = value

    from engram.paths import open_private_write
    lines = ["# engram store config — HOW this store behaves. See docs/CONFIG.md.",
             "# Written by `engram config-set`; hand-editing is fine too."]
    for k, v in sorted(data.items()):
        if isinstance(v, dict):
            continue                                  # a [section] table is owned by its module
        lines.append(f"{k} = {_toml_scalar(v)}")
    for k, v in sorted(data.items()):                 # keep section tables, verbatim-ish, at the end
        if isinstance(v, dict):
            if k in OWNED_SECTIONS:
                # the owning module re-renders its section WITH its comments —
                # a plain re-emit would strip the explanation asked every setting to carry.
                lines.append("\n" + owned_block(k, v).rstrip("\n"))
                continue
            lines.append(f"\n[{k}]")
            lines.extend(f"{ik} = {_toml_scalar(iv)}" for ik, iv in sorted(v.items()))
    with open_private_write(path) as f:
        f.write("\n".join(lines) + "\n")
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
    ( — a pinned default cannot be told from a choice); only `values` are written live.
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
