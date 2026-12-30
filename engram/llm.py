"""Optional LLM distillation — the ollama cloud provider, honestly bounded."""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

#: The address a new install talks to. `[llm] base_url` (`engram config-set llm.base_url …`) names another.
DEFAULT_BASE_URL = "https://ollama.com/v1"
BASE_URL = os.environ.get("ENGRAM_LLM_BASE_URL", DEFAULT_BASE_URL)

#: Estimated tokens (~4 B/token) the LAST complete() call cost — the EXTERNAL LLM spend a runner pays.
#: A caller resets it to 0, runs an op, then reads it to log the honest cost (net of our own spend).
LAST_TOKENS = 0

TOKENS_TOTAL = 0


def _store_config(store_root: Path | None = None) -> dict:
    """The store's own `config.toml` as a raw dict, or `{}`."""
    if store_root is not None:
        root = Path(store_root)
    else:
        from engram.config import default_store
        root = default_store()
    path = root / "config.toml"
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


_KEY_NAMES = ("api_key", "ollama_cloud_api_key", "ollama_api_key")


ENV_KEY = "OLLAMA_CLOUD_API_KEY"
OLLAMA_ENV_KEY = "OLLAMA_API_KEY"
#: said beside `OLLAMA_ENV_KEY` wherever the places a key is looked for are listed.
OLLAMA_ENV_KEY_RULE = "used only when the address is Ollama's own"


def _is_ollamas_address(base_url: str) -> bool:
    """Is `base_url` Ollama's own service? The one question that decides whether Ollama's variable may be
    sent there.
    """
    from urllib.parse import urlparse
    host = (urlparse(base_url).hostname or "").lower()
    return host == "ollama.com" or host.endswith(".ollama.com")


def _env_key(store_root: Path | None = None) -> "tuple[str, str] | None":
    """`(variable, key)` from THIS PROCESS's environment, or `None`."""
    ours = os.environ.get(ENV_KEY)
    if ours:
        return ENV_KEY, ours
    theirs = os.environ.get(OLLAMA_ENV_KEY)
    if not _is_ollamas_address(_base_url(store_root)):
        theirs = None
    if theirs:
        return OLLAMA_ENV_KEY, theirs
    return None


def key_only_in_environment(store_root: Path | None = None) -> bool:
    """Is the key this process found in its ENVIRONMENT and in no file? Then the background worker, which
    the system starts and which makes nearly all the calls, has none: a variable exported in a shell
    stays in that shell.
    """
    from engram.config import machine_secret
    if not _env_key(store_root):
        return False
    if machine_secret("llm", *_KEY_NAMES):
        return False
    return not any(_store_config(store_root).get("llm", {}).get(name) for name in _KEY_NAMES)


def _api_key(store_root: Path | None = None) -> str | None:
    """The LLM API key from GENERIC sources only. Absent ⇒ `None` ⇒ the deterministic fallback (the engine
    never *requires* an LLM).
    """
    if (found := _env_key(store_root)):
        return found[1]
    from engram.config import machine_secret
    if (key := machine_secret("llm", *_KEY_NAMES)):
        return key
    llm = _store_config(store_root).get("llm", {})                   # legacy: pre-migration stores
    for name in _KEY_NAMES:
        if llm.get(name):
            return llm[name]
    return None


def _key_source(store_root: Path | None = None) -> str | None:
    """WHERE the key came from — the provenance half of `provider_status` (silence cost a day)."""
    from engram.config import machine_secret, machine_secrets_path
    if (found := _env_key(store_root)):
        return f"env {found[0]}"
    if machine_secret("llm", *_KEY_NAMES):
        return str(machine_secrets_path())
    llm = _store_config(store_root).get("llm", {})
    if any(llm.get(n) for n in _KEY_NAMES):
        return f"{Path(store_root) / 'config.toml' if store_root else '<store>/config.toml'} (LEGACY — moves to machine scope on the next push)"
    return None


def _base_url(store_root: Path | None = None) -> str:
    """The endpoint: this machine's own file, else the store's config (the place before it, moved at the
    next push), else env, else the documented default. A key that is configurable against an endpoint
    that is not is only half a configuration.
    """
    from engram.config import machine_section_value
    mine = machine_section_value("llm", "base_url")
    if mine:
        return str(mine)
    return _store_config(store_root).get("llm", {}).get("base_url") or BASE_URL


def _model(store_root: Path | None = None) -> str:
    """The CONFIGURED first heavy candidate — what `provider_status` reports as configured (the model a
    call actually runs on is `_model_for(op)`, resolved against the live list).
    """
    return tiers(store_root)["heavy"][0]


#: `[llm]` tier settings: `(key, default candidates, meaning)` — rendered commented by `config_block`.
SETTINGS: tuple[tuple[str, list, str], ...] = (
    ("base_url", DEFAULT_BASE_URL,
     "The address of the model service, as far as `/v1`: any service that speaks the OpenAI chat format. A model "
     "on this machine is `http://localhost:11434/v1` for Ollama. `engram config-set llm.base_url <address>` keeps "
     "it in this machine's own `config.toml`, as the key for it is kept in this machine's `secrets.toml`: neither "
     "belongs here."),
    ("light", ["gemma4:31b"],
     "Models for LIGHT work, tried in order — the first the provider serves is used. gemma4 was measured good "
     "enough at low cost. Use exact names from `https://ollama.com/api/tags`; a bare family (`gemma4`) "
     "works only when exactly one model of it is served."),
    ("light_reasoning", False,
     "How much LIGHT work may reason: false (off), or low / medium / high / max. A lookup or judgement "
     "op never reasons. Mapped to the nearest level the model offers; a model with only on/off treats any level "
     "as on."),
    ("heavy_reasoning", "high",
     "How much HEAVY work may reason. Measured: framing found 4 of 4 open work items at high, 2 of 4 at "
     "low or off."),
    ("heavy", ["deepseek-v4.1-flash"],
     "Models for HEAVY work (framing, threads, judging), tried in order. When one is RETIRED, a newer version of "
     "the same line (same family, variant and size) is adopted automatically and announced; a different model "
     "never is, and heavy never falls back to light by itself — list it here if you want that."),
    ("light_max_output_tokens", 4_096,
     "The most a LIGHT call may write, reasoning included. A ceiling against a runaway, not a budget: "
     "measured, the largest light answer is 1,047 tokens. A call that reaches it FAILS — half an answer is not "
     "returned as one — and `engram doctor` counts how often each op does."),
    ("heavy_max_output_tokens", 32_768,
     "The most a HEAVY call may write, reasoning included. Measured, the largest heavy answer is 17,665 "
     "tokens; with no ceiling one call wrote 393,216 and returned nothing. Raise it if `engram doctor` reports "
     "`op-output-capped`."),
)

LOOKUP_MAX_OUTPUT_TOKENS = 64

#: Keys `[llm]` holds that are not tiers: kept verbatim by `config_block`, never rendered as defaults.
_PASSTHROUGH = ("api_key", "model", "extraction_model")

OP_TIER: dict[str, str] = {
    "pick": "light", "dispute": "light",
    "verify": "light",                         # one word back, to re-check a stale failed status
    "assemble": "light",
    "draft": "heavy", "judge": "heavy", "distil": "heavy", "command": "heavy",
    "synthesize": "heavy", "wiki": "heavy", "distill": "heavy", "distill-merge": "heavy",
    "group": "heavy",
    "corpus-gen": "heavy", "corpus-label": "heavy", "legacy-slots": "heavy", "harvest": "heavy",
}


OP_PURPOSE: dict[str, str] = {
    "synthesize": "person", "group": "person",
    "pick": "background", "dispute": "background", "verify": "background", "assemble": "background",
    "draft": "background", "judge": "background", "distil": "background", "command": "background",
    "wiki": "background", "distill": "background", "distill-merge": "background",
    "corpus-gen": "background", "corpus-label": "background", "legacy-slots": "background", "harvest": "background",
}


class UndeclaredOp(KeyError):
    """An op with no entry in `OP_TIER`."""


def _tier_of(op: str) -> str:
    """The declared tier of `op`, or `UndeclaredOp`. The ONE place an op becomes a tier."""
    try:
        return OP_TIER[op]
    except KeyError:
        raise UndeclaredOp(op) from None

#: How long a fetched live list is trusted before it is fetched again. A 404/410 invalidates it at once.
MODEL_LIST_TTL_S = 3600


class ModelUnavailable(RuntimeError):
    """No candidate of a tier is served, and no same-line successor exists — a CONFIGURATION fault."""


def tiers(store_root: Path | None = None) -> dict[str, list[str]]:
    """`{tier: [candidates]}` from `[llm]`."""
    cfg = _store_config(store_root).get("llm", {})
    named = cfg.get("model") or os.environ.get("ENGRAM_LLM_MODEL")
    legacy = {"heavy": named, "light": cfg.get("extraction_model") or named}
    out: dict[str, list[str]] = {}
    for key, default, _meaning in SETTINGS:
        if key not in ("light", "heavy"):
            continue                         # the reasoning levels are read by `reasoning_level`
        value = cfg.get(key)
        if value is None:
            value = [legacy[key]] if legacy.get(key) else list(default)
        out[key] = _checked_models(key, value)
    return out


def _checked_models(key: str, value) -> list[str]:
    """A tier's candidates, or `ValueError` naming the setting. ONE check: `tiers` reads through it and
    `parse_setting` writes through it, so the command cannot store what the reader refuses.
    """
    if isinstance(value, str):
        value = [value]
    if not (isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value)):
        raise ValueError(f"[llm] {key} must be a non-empty list of model names, got {value!r}")
    return [v.strip() for v in value]


def _checked_cap(key: str, value) -> int:
    """An output cap, or `ValueError` naming the setting — the reader's check and the writer's, as above."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"[llm] {key} must be a positive integer, got {value!r}")
    return value


def _checked_address(key: str, value) -> str:
    """An address a call can be sent to, or `ValueError` saying what one looks like. Stored unchecked, a
    word such as `localhost:11434` fails every call later, in the worker's log, far from the person who
    typed it.
    """
    from urllib.parse import urlparse
    text = str(value).strip().rstrip("/")
    parts = urlparse(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"[llm] {key} must be an address that starts with http:// or https:// and names a host, "
                         f"such as http://localhost:11434/v1, got {value!r}")
    return text


def settings(store_root: Path | None = None) -> dict:
    """Every `[llm]` setting as the product reads it NOW — each through its own reader, so the legacy keys
    a tier falls back to are in the answer. What `engram config` and `config-get` show.
    """
    cfg, default = _store_config(store_root).get("llm", {}), {k: d for k, d, _m in SETTINGS}
    out: dict = dict(tiers(store_root))
    out["base_url"] = _base_url(store_root)
    for key in default:
        if key.endswith("_reasoning"):
            out[key] = reasoning_level(key.removesuffix("_reasoning"), store_root)
        elif key.endswith("_max_output_tokens"):
            out[key] = _checked_cap(key, cfg.get(key, default[key]))
    return {key: out[key] for key in default}


def parse_setting(key: str, raw: str):
    """The value `engram config-set llm.<key> <raw>` stores, or `ValueError` saying what is accepted."""
    if key in ("light", "heavy"):
        return _checked_models(key, [part.strip() for part in raw.split(",") if part.strip()])
    if key == "base_url":
        return _checked_address(key, raw)
    if key.endswith("_reasoning"):
        word = raw.strip().lower()
        if word in ("false", "off", "none", "no"):
            return False
        if word in _EFFORTS:
            return word
        raise ValueError(f"[llm] {key} must be false or one of {' / '.join(_EFFORTS)}, got {raw!r}")
    try:
        number = int(raw.strip())
    except ValueError:
        raise ValueError(f"[llm] {key} must be a positive integer, got {raw!r}") from None
    return _checked_cap(key, number)


def config_block(values: dict | None = None) -> str:
    """The commented `[llm]` section — tiers at their defaults unless set; every passthrough key kept LIVE
    and verbatim (the API key above all: a re-render that dropped it would switch the model off).
    """
    from engram import config as _config
    values = dict(values or {})
    rendered = {k: json.dumps(v) for k, v in values.items() if k in dict((s[0], 1) for s in SETTINGS)}
    block = _config.section_block("llm", [
        "The models engram calls. Each op runs on a TIER; each tier is an ordered candidate list",
        "resolved against the provider's live model list."],
        tuple((k, json.dumps(d), m) for k, d, m in SETTINGS), rendered)
    extra = [f"{k} = {json.dumps(values[k])}" for k in _PASSTHROUGH if k in values]
    return block.replace("[llm]\n", "[llm]\n" + "".join(e + "\n" for e in extra), 1) if extra else block


def _models_path(store_root: Path | None) -> Path:
    return _status_path(store_root).with_name(_status_path(store_root).name.replace("llm_status_", "llm_models_"))


def _read_models(store_root: Path | None) -> dict:
    try:
        return json.loads(_models_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}                           # silent-ok: no cache is the answer "never fetched"


def _write_models(store_root: Path | None, doc: dict) -> None:
    from engram import paths
    try:
        paths.atomic_write(_models_path(store_root), json.dumps(doc), private=True)
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("llm", "recording the live model list", exc, advisory=True)


def _fetch_models(base_url: str, key: str, timeout: int = 15) -> list[str]:
    """The provider's live model ids — `GET {base_url}/models` (the OpenAI-compatible list; on Ollama Cloud
    the same ids as `/api/tags`). The second network boundary of this module, beside `_post`.
    """
    req = urllib.request.Request(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    return [str(m.get("id")) for m in (data.get("data") or []) if m.get("id")]


def live_models(store_root: Path | None = None, *, refresh: bool = False) -> list[str] | None:
    """The served ids, cached for `MODEL_LIST_TTL_S`; `None` = this provider cannot say (use names as
    written).
    """
    import time
    doc = _read_models(store_root)
    if not refresh and doc.get("fetched_at") and time.time() - doc["fetched_at"] < MODEL_LIST_TTL_S:
        return doc.get("ids")
    try:
        ids = _fetch_models(_base_url(store_root), _api_key(store_root) or "")
    except Exception as exc:                # noqa: BLE001 — a list we cannot read is "cannot resolve", said so
        from engram import logs as _logs
        _logs.swallowed("llm", "fetching the live model list", exc, advisory=True)
        ids = None
    doc.update({"fetched_at": time.time(), "ids": ids})
    _write_models(store_root, doc)
    return ids


def invalidate_models(store_root: Path | None = None) -> None:
    """Forget the cached list (a 404/410 says it is stale); adoptions are kept."""
    doc = _read_models(store_root)
    doc.pop("fetched_at", None)
    _write_models(store_root, doc)


def adoptions(store_root: Path | None = None) -> dict[str, str]:
    """`{retired configured id: the same-line successor adopted in its place}`."""
    return dict(_read_models(store_root).get("adopted") or {})


def parse_model_id(mid: str) -> tuple | None:
    """`(family, version, variant words, size)` — `deepseek-v4.1-flash` → (`deepseek|v`, (4, 1),
    (`flash`,), ``); `gemma4:31b` → (`gemma|`, (4,), (), `31b`). `None` when the name carries no version
    (`gpt-oss:20b`).
    """
    name, _, tag = mid.partition(":")
    size = tag if re.fullmatch(r"\d+(\.\d+)?[bm]", tag or "") else ""
    parts = name.split("-")
    for i, part in enumerate(parts):
        m = re.fullmatch(r"([a-z]*?)(v|k|m)?(\d+(?:\.\d+)*)", part)
        if m and (i > 0 or m.group(1)):
            family = "-".join(parts[:i] + ([m.group(1)] if m.group(1) else []))
            return (f"{family}|{m.group(2) or ''}", tuple(int(x) for x in m.group(3).split(".")),
                    tuple(parts[i + 1:]), size)
    return None


def successor(old: str, live: list[str]) -> str | None:
    """The newest SAME-LINE id live in place of `old`: same family, variant words and size; a higher
    version wins, else the same version under another tag, a released tag before `preview`. Never
    another variant or family.
    """
    o = parse_model_id(old)
    if o is None:
        return None
    cands = []
    for m in live or []:
        q = parse_model_id(m)
        if m == old or q is None or q[0] != o[0] or q[2] != o[2] or q[3] != o[3] or q[1] < o[1]:
            continue
        cands.append((q[1], "preview" not in m, m))
    return max(cands)[2] if cands else None


def _smoke(model: str, store_root: Path | None) -> bool:
    """ONE tiny call on a successor before it is adopted — adoption never rests on the name alone."""
    payload = json.dumps({"model": model, "messages": [{"role": "user", "content": "Reply with one word: ok"}],
                          "temperature": 0}).encode()
    try:
        _post(_base_url(store_root), _api_key(store_root) or "", payload, 60)
        return True
    except Exception as exc:                # noqa: BLE001 — a failed smoke call is the answer "do not adopt"
        from engram import logs as _logs
        _logs.swallowed("llm", f"smoke call on successor {model}", exc, advisory=True)
        return False


#: How long an adoption is announced on the card. It stays recorded (`adoptions`) after that; only the notice ends.
ADOPTION_NOTICE_S = 7 * 86400


def resolve(tier: str, store_root: Path | None = None) -> str:
    """The exact id this tier runs on NOW — or `ModelUnavailable`, never a silent substitute."""
    import time
    cands = tiers(store_root)[tier]
    live = live_models(store_root)
    if live is None:
        return cands[0]                     # the provider cannot list — the name as written, said on the card
    adopted = adoptions(store_root)
    for c in cands:
        if c in live:
            return c
        if ":" not in c:
            fam = [x for x in live if x.startswith(c + ":")]
            if len(fam) == 1:
                return fam[0]
            if len(fam) > 1:
                continue                    # an AMBIGUOUS family is refused, never guessed
        if adopted.get(c) in live:
            return adopted[c]
        s = successor(c, live)
        if s and _smoke(s, store_root):
            doc = _read_models(store_root)
            doc.setdefault("adopted", {})[c] = s
            doc.setdefault("adopted_at", {})[c] = time.time()
            _write_models(store_root, doc)
            return s
    raise ModelUnavailable(f"tier {tier!r}: none of {cands} is served and no same-line successor is live — "
                           f"set another in [llm] {tier} (live: {sorted(live)[:20]})")


def model_notes(store_root: Path | None = None) -> list[str]:
    """What the card says about the models — from the CACHED list only (a session-start line never probes
    the network): each adoption, and each newer same-line version live beside a configured one.
    """
    import time
    doc = _read_models(store_root)
    live, out = doc.get("ids") or [], []
    when = doc.get("adopted_at") or {}
    for old, new in sorted((doc.get("adopted") or {}).items()):
        if time.time() - float(when.get(old, 0)) < ADOPTION_NOTICE_S:      # said for a week, then kept silently
            out.append(f"{old} was retired — using {new}, the newer version of the same line")
    try:
        configured = [c for cands in tiers(store_root).values() for c in cands]
    except ValueError:
        configured = []
    for key, chosen in sorted((doc.get("mapped") or {}).items()):
        model, _, want = key.partition("|")
        out.append(f"reasoning {want!r} is not offered by {model} — using {chosen!r}")
    for c in configured:
        s = successor(c, live) if c in live else None
        if s and parse_model_id(s)[1] > parse_model_id(c)[1]:
            out.append(f"{s} is live beside your {c}; engram switches when {c} is retired")
    return out


# ── HOW MUCH A CALL MAY REASON — set per op, sent explicitly, mapped to what the model offers ────────────

#: Ollama's effort names, cheapest first — the order `effort_for` measures "nearest" in.
_EFFORTS = ("low", "medium", "high", "max")


def reasoning_level(tier: str, store_root: Path | None = None):
    """The configured level of a tier (`[llm] <tier>_reasoning`), else its default."""
    default = dict((k, d) for k, d, _m in SETTINGS)[f"{tier}_reasoning"]
    return _store_config(store_root).get("llm", {}).get(f"{tier}_reasoning", default)


def reasoning_for(op: str, store_root: Path | None = None):
    """`none` for a lookup/judgement op; otherwise its tier's configured level."""
    if OP_NEEDS.get(op, "") in DETERMINISTIC_NEEDS:
        return "none"
    return reasoning_level(_tier_of(op), store_root)


def max_output_tokens(op: str, store_root: Path | None = None) -> int:
    """The `max_tokens` this op is sent: `LOOKUP_MAX_OUTPUT_TOKENS` for a lookup, else its tier's `[llm]
    <tier>_max_output_tokens`. Raises `ValueError` naming the setting when it is not a positive integer
    — a cap nobody can read may not become a default the user did not choose, and never no cap at all.
    """
    if OP_NEEDS.get(op, "") == "lookup":
        return LOOKUP_MAX_OUTPUT_TOKENS
    key = f"{_tier_of(op)}_max_output_tokens"
    return _checked_cap(key, _store_config(store_root).get("llm", {}).get(key, dict((k, d) for k, d, _m in SETTINGS)[key]))


def _fetch_thinking(base_url: str, key: str, model: str, timeout: int = 15) -> list:
    """The levels this model offers — Ollama's `/api/show` `thinking.values` (e.g. `[false, "low", "high",
    "max"]`). The third network boundary of this module, beside `_post` and `_fetch_models`.
    """
    origin = re.sub(r"/v1/?$", "", base_url.rstrip("/"))
    req = urllib.request.Request(origin + "/api/show", data=json.dumps({"model": model}).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return list(((json.load(resp).get("thinking") or {}).get("values")) or [])


def _thinking_values(model: str, store_root: Path | None) -> list | None:
    """The model's levels, cached beside the model list (same TTL, same invalidation); `None` = cannot say."""
    doc = _read_models(store_root)
    known = doc.setdefault("thinking", {})
    if model in known and doc.get("fetched_at"):
        return known[model]
    try:
        values = _fetch_thinking(_base_url(store_root), _api_key(store_root) or "", model)
    except Exception as exc:                # noqa: BLE001 — a model that cannot say gets the level as written
        from engram import logs as _logs
        _logs.swallowed("llm", f"reading the reasoning levels of {model}", exc, advisory=True)
        values = None
    known[model] = values
    _write_models(store_root, doc)
    return values


def effort_for(model: str, level, store_root: Path | None = None) -> str:
    """The effort to SEND for `level` on `model`. `false`/`none` → `none`; a boolean model → any level is
    on (`high`); a leveled model → the level if offered, else the nearest offered (a tie goes to the
    cheaper one); a model that cannot say → the level as written. A mapping is recorded for the card.
    """
    want = "none" if level in (False, None, "none", "false", "off") else ("high" if level in (True, "true", "on") else str(level))
    if want == "none":
        return "none"
    values = _thinking_values(model, store_root)
    if not values:
        return want
    levels = [v for v in values if isinstance(v, str) and v in _EFFORTS]
    if not levels:
        return "high"                        # a boolean model: any recognised effort turns thinking ON (Ollama docs)
    if want in levels:
        return want
    at = _EFFORTS.index(want) if want in _EFFORTS else _EFFORTS.index("high")
    chosen = min(levels, key=lambda v: (abs(_EFFORTS.index(v) - at), _EFFORTS.index(v)))
    doc = _read_models(store_root)
    doc.setdefault("mapped", {})[f"{model}|{want}"] = chosen
    _write_models(store_root, doc)
    return chosen


def _model_for(op: str, store_root: Path | None = None) -> str:
    """The model this OP runs on, asked per op: its declared tier, resolved."""
    return resolve(_tier_of(op), store_root)


def provider_status(store_root: Path | None = None) -> dict:
    """What the LLM layer resolved, so an operator can SEE it rather than infer it from `""`."""
    from engram.config import machine_secrets_path
    return {
        "key": bool(_api_key(store_root)),
        "key_source": _key_source(store_root),
        "base_url": _base_url(store_root),
        # no per-op lookup here. This read `_model_for("select", …)` for an `extraction_model` key
        # nothing consumed; the `select` op is retired, so each status read logged an ERROR — 3,796 in a week.
        "model": _model(store_root),
        # 🔑 The secrets file is named EVEN WHEN ABSENT: a newcomer who has no such file needs the hint.
        # A generic path a user is never told about fails the same way a box-specific one does.
        "looked_in": [f"env {ENV_KEY}",
                      f"env {OLLAMA_ENV_KEY} ({OLLAMA_ENV_KEY_RULE})",
                      str(machine_secrets_path()),
                      f"{Path(store_root) / 'config.toml' if store_root else '<store>/config.toml'}"],
    }


TIMEOUT_BASE_S = 30          # transport + a short answer: the one-word verdict case, unchanged
TIMEOUT_CHARS_PER_S = 600
TIMEOUT_MAX_S = 300


TIMEOUT_OUTPUT_CHARS_PER_S = 150

OP_OUTPUT_CHARS: dict[str, int] = {
    "draft": 11_000,
    "judge": 15_000,
    "distill": 6_000,      # a digest's bullets
    "distill-merge": 6_000,
    "synthesize": 6_000,   # ideation
    "pick": 200,           # ONE page name out of a 400-name list — a long READ, a tiny WRITE
    "verify": 20,          # one word — the call exists to learn whether the provider answers
    "group": 2_000,        # compact JSON, a topic title -> paragraph indices. ⚠️ UNMEASURED: no call was ever
                           # recorded (`engram atomize` is its only caller); `doctor` judges it at 20 calls
    "wiki": 10_000,
    "assemble": 14_000,
    "command": 11_000,
    "dispute": 200,        # ONE WORD: the verdict a short timeout was first set for. It must stay
                           # small: a slow model may not stall the lane on a verdict.
}


OP_NEEDS: dict[str, str] = {
    "pick": "lookup",        # ONE page name out of a list that is IN the prompt
    "dispute": "lookup",     # ONE word
    "verify": "lookup",      # ONE word, deterministic, cheap tier
    "group": "judgement",
}

#: Ops asked deterministically: their question has one right answer, so sampling only adds variance.
DETERMINISTIC_NEEDS = frozenset({"lookup", "judgement"})

#: Ops a CHEAP model may serve. Only `lookup` — see the measurement above.
CHEAP_TIER_NEEDS = frozenset({"lookup"})

#: Sampling for a PROSE op. A settled question is asked at 0.
GENERATIVE_TEMPERATURE = 0.2


def timeout_for(prompt: str, op: str = "", store_root: Path | None = None) -> int:
    """How long this call is allowed to take — from what it READS **and** what it will WRITE."""
    spend = len(prompt or "") / TIMEOUT_CHARS_PER_S
    emit = output_chars_for(op, store_root) / TIMEOUT_OUTPUT_CHARS_PER_S
    return int(min(TIMEOUT_MAX_S, TIMEOUT_BASE_S + spend + emit))


OUTPUT_SIZES_FILE = "op_output_chars.json"
#: The window the measurement covers — the model as it is NOW, not as it was before the last reasoning change.
OUTPUT_WINDOW_DAYS = 14
OUTPUT_HEADROOM = 1.25


def _p90_output_chars(store_root: Path, *, days: float = OUTPUT_WINDOW_DAYS) -> dict:
    """`{op: (p90 output chars, calls)}` over the last `days` of `llm` telemetry — the ONE measurement,
    shared by `measure_output_chars` and `quality._op_budget_too_small`. An op below
    `quality.OP_BUDGET_SAMPLE` calls is absent: too few calls are not evidence.
    """
    from datetime import datetime, timedelta
    from engram import quality as _quality, telemetry as _telemetry
    from engram.store import Store
    since = datetime.now() - timedelta(days=days)
    by_op: dict[str, list[float]] = {}
    # every file the window reaches. This read the CURRENT file alone, so the "14-day" p90 was a p90 over
    # whatever the last rotation left (~4 days live), and a rotation could drop an op below its sample.
    for r in _telemetry.read_history(Store(store_root), having=('"llm"',), since=since):
        out = r.get("tokens_out")
        if r.get("event") == "llm" and r.get("op") and isinstance(out, (int, float)):     # the window is the reader's
            by_op.setdefault(str(r["op"]), []).append(float(out))
    result = {}
    for op, seen in by_op.items():
        if len(seen) < _quality.OP_BUDGET_SAMPLE:
            continue
        seen.sort()
        result[op] = (seen[min(len(seen) - 1, max(0, int(0.9 * len(seen)) - 1))] * _quality.CHARS_PER_TOKEN, len(seen))
    return result


def measure_output_chars(store_root: Path) -> dict:
    """MEASURE what each op writes and record it — run by the slow lane. Returns `{op: chars}`."""
    import math
    from datetime import datetime
    from engram import paths
    sizes = {op: int(math.ceil(p90 * OUTPUT_HEADROOM / 1000.0) * 1000)
             for op, (p90, _n) in sorted(_p90_output_chars(store_root).items())}
    paths.atomic_write(Path(store_root) / OUTPUT_SIZES_FILE, json.dumps({
        "measured": datetime.now().isoformat(timespec="seconds"), "window_days": OUTPUT_WINDOW_DAYS,
        "headroom": OUTPUT_HEADROOM, "sizes": sizes}, sort_keys=True), private=True)
    return sizes


def output_chars_for(op: str, store_root: Path | None = None) -> int:
    """"""
    floor = OP_OUTPUT_CHARS.get(op, 0)
    try:
        root = store_root
        if root is None:
            from engram import config as _config
            root = _config.default_store()
        measured = json.loads((Path(root) / OUTPUT_SIZES_FILE).read_text(encoding="utf-8")).get("sizes") or {}
        return max(floor, int(measured.get(op, 0)))
    except (OSError, ValueError, TypeError, AttributeError):
        return floor                                  # silent-ok: no measurement yet — the declared floor stands


#: the store a MEASUREMENT HARNESS bills, under the private home: one place, reused by every run, so its
#: per-store status and model caches are one file each rather than one per run.
HARNESS_STORE = "harness-store"
#: What a call reads from the store it is given, beside its key and its telemetry: `_store_config`'s file and
#: `output_chars_for`'s measurement. Carried into the harness store so a harness call is sized, keyed, tiered and
#: budgeted exactly as it would be on its key source.
_CALL_READS = ("config.toml", OUTPUT_SIZES_FILE)


def harness_store(key_source: Path | str | None = None) -> Path:
    """The `store_root` a measurement harness passes to `complete`: its own, never the store the product
    runs on.
    """
    from engram import config as _config, paths
    src = Path(key_source) if key_source is not None else _config.default_store()
    root = paths.private_home() / HARNESS_STORE
    root.mkdir(mode=0o700, exist_ok=True)
    if src.resolve() == root.resolve():
        return root
    for name in _CALL_READS:
        source, copy = src / name, root / name
        if not source.is_file():
            copy.unlink(missing_ok=True)
            continue
        text = source.read_text(encoding="utf-8")
        if not copy.is_file() or copy.read_text(encoding="utf-8") != text:
            paths.atomic_write(copy, text, private=True)
    return root


def _status_path(store_root: Path | None) -> Path:
    """Where the last call's outcome lives — private home, per store, keyed on the store's IDENTITY."""
    from engram import paths
    if store_root is None:
        return paths.private_home() / "llm_status_default.json"
    from engram import vault
    home = paths.private_home()
    path = home / f"llm_status_{vault.store_id(store_root)}.json"
    if not path.exists():
        import hashlib
        legacy = hashlib.sha256(str(Path(store_root).resolve()).encode()).hexdigest()[:16]
        for prefix in ("llm_status_", "llm_models_"):
            old = home / f"{prefix}{legacy}.json"
            if old.exists():
                try:
                    old.replace(path.with_name(path.name.replace("llm_status_", prefix)))   # move-ok: a legacy name adopted
                except OSError as exc:
                    from engram import logs as _logs
                    _logs.swallowed("llm", f"migrating {old.name} onto the store's identity", exc)
    return path


FAILURES_BEFORE_FAILED = 3

#: How many outcomes are kept. Small on purpose: this answers *"is it working NOW"*, and a long
#: window would let an outage an hour ago outvote the call that just succeeded.
_STATUS_WINDOW = 8


#: the kind of a call that was NOT SENT because the operator's own function (`llm_before_call`) could not be
#: asked. It says nothing about the record being worked on, and a retry repeats it: it is in both sets below.
BEFORE_CALL_KIND = "before-call"

OUTAGE_KINDS = frozenset({"unconfigured", "gone", "auth", "refused", BEFORE_CALL_KIND})

_REPEATING_KINDS = frozenset({"gone", "auth", "truncated", BEFORE_CALL_KIND})


def _failure_kind(exc: BaseException) -> str:
    """The KIND of a failed call, from the exception the transport raised."""
    if model_gone(exc):
        return "gone"
    if isinstance(exc, urllib.error.HTTPError) and exc.code in _AUTH_HTTP:
        return "auth"
    if endpoint_unavailable(exc):
        return "refused"
    if isinstance(exc, TimeoutError) or (isinstance(exc, urllib.error.URLError)
                                         and isinstance(exc.reason, TimeoutError)):
        return "timeout"
    return "error"


def outage_since(store_root: Path | None, since_iso: str) -> bool:
    """Could the model not be reached during a window that began at `since_iso`? What the work lane asks."""
    try:
        from engram import spend as _spend
        _root = store_root
        if _root is None:
            from engram import config as _config
            _root = _config.default_store()
        if _spend.remaining(_root) <= 0:
            return True
        # a refusal by the operator's function in the window, or standing now, is no more the record's fault.
        _refused = _holds(store_root).get(BACKGROUND) or {}
        if float(_refused.get("until") or 0) > time.time() or str(_refused.get("since") or "") >= since_iso > "":
            return True
        st = last_call_status(store_root) or {}
        return st.get("kind") in OUTAGE_KINDS and str(st.get("checked", "")) >= since_iso
    except Exception:                                  # silent-ok: cannot tell ⇒ count the attempt, as before
        return False


def _record_call(store_root: Path | None, reachable: str, why: str = "", *, op: str, kind: str,
                 gone: bool = False) -> None:
    """Append this call's outcome to a small rolling window — health is a PATTERN, not one call."""
    import json
    from datetime import datetime
    try:
        prior = last_call_status(store_root) or {}
        recent = list(prior.get("recent") or [])[-(_STATUS_WINDOW - 1):]
        recent.append(reachable)
        _status_path(store_root).write_text(json.dumps({
            "reachable": reachable, "kind": kind,                  # WHY, said by the site that knows
            "checked": datetime.now().isoformat(timespec="seconds"),
            "why": why, "op": op, "recent": recent, "transient": kind not in _REPEATING_KINDS,
            "gone": gone}), encoding="utf-8")                   # the model itself is gone
    except OSError as exc:                 # silent-ok: a status write may never break the call itself
        _ = exc


#: how old a FAILED status must be before the slow lane re-checks it. Above the work lane's cadence, so a
#: failure the next real call would re-test is left to it; far below an idle day, so a blip never stands for hours.
REVERIFY_AFTER_S = 900.0


def reverify(store_root: Path | None = None) -> str | None:
    """Re-check a STALE failed status with ONE declared `verify` call. Returns the new `reachable`, or
    `None` when nothing was re-checked (no status, an `ok` one, or a failure younger than
    `REVERIFY_AFTER_S`).
    """
    from datetime import datetime
    st = last_call_status(store_root) or {}
    if st.get("reachable") != "failed":
        return None
    try:
        age = (datetime.now() - datetime.fromisoformat(str(st.get("checked")))).total_seconds()
    except (TypeError, ValueError):
        age = REVERIFY_AFTER_S + 1               # an unreadable time is never proof the failure is fresh
    if age < REVERIFY_AFTER_S:
        return None
    complete("Reply with the single word: ok", store_root=store_root, op="verify")
    return (last_call_status(store_root) or {}).get("reachable")


def last_call_status(store_root: Path | None = None) -> dict | None:
    """`{reachable, checked, why, op}` for the last call, or `None` if there has never been one."""
    import json
    try:
        return json.loads(_status_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_UNAVAILABLE_HTTP = frozenset({401, 402, 403, 404, 410, 429})

#: the two answers that mean *this model does not exist here*: unknown (404) or retired (410).
_GONE_HTTP = frozenset({404, 410})

#: the answers that mean *the provider refuses this KEY or this ACCOUNT*: unauthorized (401), payment
#: required (402), forbidden (403). Still unavailable (above), never the prompt's fault — and not noise either: nothing
#: changes between two calls until a human fixes the key or funds the account, so the kind is `auth`, not `refused`.
_AUTH_HTTP = frozenset({401, 402, 403})


def model_gone(exc: BaseException) -> bool:
    """Is the MODEL gone — a configuration fault, not an outage to wait out?"""
    return isinstance(exc, urllib.error.HTTPError) and exc.code in _GONE_HTTP


def _provider_message(exc: "urllib.error.HTTPError") -> str:
    """` — <the provider's own message>`, or `""`. The body is read once, bounded, and never raises."""
    try:
        raw = exc.read(600) or b""
    except Exception as err:               # silent-ok: an unreadable body leaves the status line as it was
        _ = err
        return ""
    text = raw.decode("utf-8", errors="replace")
    try:
        msg = (json.loads(text).get("error") or {}).get("message") or ""
    except (ValueError, AttributeError):
        msg = text
    msg = " ".join(str(msg).split())[:200]
    return f" — {msg}" if msg else ""


def endpoint_unavailable(exc: BaseException) -> bool:
    """Did the ENDPOINT refuse, independently of the prompt? The one classification."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _UNAVAILABLE_HTTP or exc.code >= 500
    if isinstance(exc, urllib.error.URLError):
        # A non-HTTP `URLError` is a connection that never happened (refused, DNS) — unless its
        # reason is a timeout, which stays on the counted side with every other timeout.
        return not isinstance(exc.reason, TimeoutError)
    return False


_SCOPE: "contextvars.ContextVar[dict | None]" = contextvars.ContextVar("llm_scope", default=None)


@contextlib.contextmanager
def availability_scope():
    """Collect whether any `complete()` inside this block met an UNAVAILABLE endpoint."""
    seen = {"unavailable": 0, "why": ""}
    token = _SCOPE.set(seen)
    try:
        yield seen
    finally:
        _SCOPE.reset(token)


def unavailable_count() -> int:
    """How many calls in the CURRENT `availability_scope` met an unavailable endpoint (`0` outside one).
    `segments.run` reads it around each draft so a refused call never marks its segment judged.
    """
    seen = _SCOPE.get()
    return int(seen["unavailable"]) if seen is not None else 0


def _note_unavailable(why: str) -> None:
    seen = _SCOPE.get()
    if seen is not None:
        seen["unavailable"] += 1
        seen["why"] = why


#: The two purposes of `OP_PURPOSE`, named once for the readers that ask about one of them.
PERSON, BACKGROUND = "person", "background"

#: how long a refusal by the operator's function stands before the function is asked again. Longer than the
#: work lane's period, so a refused lane does not ask every cycle; short enough that a quota which opens again is
#: found within the quarter hour.
BEFORE_CALL_HOLD_S = 900.0


def _hold_path(store_root: Path | None) -> Path:
    """Where standing refusals are kept: beside the call status, in the private home, for the same store. A
    FILE, because a lane cycle is a fresh process and the next one must find what this one was told.
    """
    status = _status_path(store_root)
    return status.with_name(status.name.replace("llm_status_", "llm_hold_"))


def _holds(store_root: Path | None) -> dict:
    """Every recorded refusal, standing or over: `{purpose: {door, reason, since, until}}`."""
    try:
        got = json.loads(_hold_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):              # silent-ok: no file or an unreadable one — nothing stands, the function is asked
        return {}
    return got if isinstance(got, dict) else {}


def _not_sent(why: str) -> str:
    """What `complete` answers when the call was NOT SENT because something on this machine said no: the
    day's budget, the operator's own function, a refusal of it that still stands. The caller's
    `availability_scope` is told, as it is when the endpoint refuses: an empty answer nobody was asked
    for is no verdict on the record being worked on, so it costs that record no attempt and is no error
    of the model's.
    """
    _note_unavailable(why)
    return ""


def held(store_root: Path | None, purpose: str, door: str | None = None) -> dict | None:
    """The refusal that STANDS for calls of `purpose`, or `None`."""
    rec = _holds(store_root).get(purpose)
    try:
        if not isinstance(rec, dict) or float(rec.get("until") or 0) <= time.time():
            return None
    except (TypeError, ValueError):            # silent-ok: a record nobody can read stands for nothing
        return None
    if door is None:
        from engram import config as _config
        door = _config.load(store_root if store_root is not None else _config.default_store()).llm_before_call
    return rec if door and rec.get("door") == door else None


def _hold(store_root: Path | None, purpose: str, reason: str, door: str) -> None:
    """Record that `door` refused a call of `purpose` just now. A failed write is logged and never raised:
    the call was refused either way, and the only loss is that the function is asked again sooner.
    """
    from datetime import datetime
    from engram import paths
    try:
        now = time.time()
        holds = _holds(store_root)
        holds[purpose] = {"door": door, "reason": str(reason)[:200], "until": now + BEFORE_CALL_HOLD_S,
                          "since": datetime.fromtimestamp(now).isoformat(timespec="seconds")}
        paths.atomic_write(_hold_path(store_root), json.dumps(holds), private=True)
    except Exception as exc:                   # noqa: BLE001 — never raised: the refusal it records is already answered
        from engram import logs as _logs
        _logs.swallowed("llm", "recording a refusal by the function in `llm_before_call`", exc, advisory=True)


class BeforeCallBroken(RuntimeError):
    """The function named in `llm_before_call` could not be asked. Its text says why."""


#: The loaded function, kept for as long as its file is unchanged: `{(file, name, mtime): function}`, one entry.
_BEFORE_CALL: dict = {}


def _before_call_fn(setting: str):
    """The function `<file>:<function>` names, loaded BY ITS PATH."""
    file, _, name = setting.rpartition(":")
    try:
        stamp = (file, name, Path(file).expanduser().stat().st_mtime_ns)
    except OSError as exc:
        raise BeforeCallBroken(f"the file cannot be read ({type(exc).__name__})") from exc
    if stamp not in _BEFORE_CALL:
        import importlib.util
        spec = importlib.util.spec_from_file_location("engram_before_call", Path(file).expanduser())
        if spec is None or spec.loader is None:
            raise BeforeCallBroken("it is not a Python file")
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:               # noqa: BLE001 — the operator's own file: whatever it raises
            raise BeforeCallBroken(f"the file does not load ({type(exc).__name__}: {exc})") from exc
        fn = getattr(module, name, None)
        if not callable(fn):
            raise BeforeCallBroken(f"the file has no function `{name}`")
        _BEFORE_CALL.clear()
        _BEFORE_CALL[stamp] = fn
    return _BEFORE_CALL[stamp]


def _ask_before_call(setting: str, *, op: str, model: str, tokens_in: int, tokens_out: int):
    """Ask the operator's function about ONE call. Returns `(refusal, after)`: a text when it refuses, a
    function to tell the real tokens to when it gave one. Raises `BeforeCallBroken` when it cannot be
    asked: the caller then sends nothing, because a limit that silently stops limiting is worse than
    none.
    """
    fn = _before_call_fn(setting)
    try:
        said = fn(op=op, purpose=OP_PURPOSE[op], model=model, tokens_in=tokens_in, tokens_out=tokens_out)
    except Exception as exc:                   # noqa: BLE001 — the operator's own function: whatever it raises
        raise BeforeCallBroken(f"it raised {type(exc).__name__}: {exc}") from exc
    if said is None:
        return None, None
    if isinstance(said, str):
        return said.strip() or "refused, and no reason was given", None
    if callable(said):
        return None, said
    raise BeforeCallBroken(f"it answered a {type(said).__name__}; it may answer nothing, a text or a function")


def _told_once(after):
    """`after(tokens_in, tokens_out)`, callable any number of times and passed on ONCE; a failure of it is
    logged and never raised, because the call it reports is already made.
    """
    told: list = []

    def _tell(tokens_in, tokens_out) -> None:
        if after is None or told:
            return
        told.append(1)
        try:
            after(tokens_in, tokens_out)
        except Exception as exc:               # noqa: BLE001 — the operator's own function
            from engram import logs as _logs
            _logs.swallowed("llm", "telling the function in `llm_before_call` what a call used", exc, advisory=True)
    return _tell


def complete(prompt: str, *, temperature: float | None = None, timeout: int | None = None,
             store_root: Path | None = None, model: str | None = None,
             op: str) -> str:
    """Return the model's text, or "" on any failure (the caller falls back)."""
    from engram import config as _config, store as _store_mod
    _root = store_root if store_root is not None else _config.default_store()
    _store_mod.guard_live_write(_root, spend=True)
    if op not in OP_TIER:
        from engram import logs as _logs
        _logs.swallowed("llm", f"a call with the undeclared op {op!r} — refused, nothing was sent "
                               f"(an op is declared in `llm.OP_TIER`)", UndeclaredOp(op), advisory=False)
        return ""
    if not _config.load(_root).enables("llm"):
        return ""
    if timeout is None:
        timeout = timeout_for(prompt, op, store_root)
    # an EXTRACTIVE op is asked deterministically and without reasoning. Derived from the
    # op like the timeout is — a caller states WHAT IT IS DOING and never how to sample it.
    _needs = OP_NEEDS.get(op, "")
    _deterministic = _needs in DETERMINISTIC_NEEDS
    if temperature is None:
        temperature = 0 if _deterministic else GENERATIVE_TEMPERATURE
    key = _api_key(store_root)
    if not key:
        # Not an error: `minimal` has no key by design. But it must not read as `ok` either.
        _record_call(store_root, "unconfigured", "no API key resolved", op=op, kind="unconfigured")
        return ""
    from engram import spend as _spend
    if _spend.remaining(_root) <= 0:
        from engram import logs as _logs
        _logs.swallowed("llm", f"daily token budget exhausted ({_spend.today(_root):,} spent) — "
                               "raise `llm_tokens_per_day` to allow more", None, advisory=True)
        return _not_sent("the day's token budget is spent")
    # resolved ONCE. The wire and the telemetry row must never disagree about which
    # model was billed — `llm.py` already carries the scar of exactly that split on token counts.
    try:
        _resolved_model = model or _model_for(op, store_root)
    except ModelUnavailable as exc:
        # no candidate served and no same-line successor — a CONFIGURATION fault, handled exactly
        # like a gone model: never an attempt, never a verdict, loud on the card.
        _note_unavailable(str(exc))
        _record_call(store_root, "failed", f"ModelUnavailable: {exc}", op=op, kind="gone", gone=True)
        from engram import logs as _logs
        _logs.swallowed("llm", f"{op} call — no model to run it on", exc, advisory=False)
        return ""
    _body = {
        "model": _resolved_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
    }
    _effort = effort_for(_resolved_model, reasoning_for(op, store_root), store_root)
    _body["reasoning"] = {"effort": _effort}
    try:
        _cap = max_output_tokens(op, store_root)
    except ValueError as exc:
        from engram import logs as _logs
        _logs.swallowed("llm", f"{op} call — no usable output cap, so nothing was sent", exc, advisory=False)
        return ""
    _body["max_tokens"] = _cap
    # 🚪 THE OPERATOR'S OWN QUESTION, asked LAST: after engram's own budget, with the model and the upper
    # length that are about to be sent. Set on this machine only (`config.MACHINE_ONLY_KEYS`); unset, nothing is asked.
    _used = _told_once(None)
    _door = _config.load(_root).llm_before_call
    if _door:
        _purpose = OP_PURPOSE.get(op, "")
        _standing = held(store_root, _purpose, _door)
        if _standing:
            # it refused a call of this purpose a moment ago. Not asked again while that stands, not sent.
            return _not_sent(f"the function in `llm_before_call` refused: {_standing.get('reason')}")
        try:
            _refusal, _after = _ask_before_call(_door, op=op, model=_resolved_model,
                                                tokens_in=max(1, len(prompt) // 4), tokens_out=_cap)
        except BeforeCallBroken as exc:
            # ⛔ NOT SENT. Recorded as a failure that repeats and that says nothing about the record being worked
            # on (`BEFORE_CALL_KIND` is in both sets), so the model's health fails on this one call and names the setting.
            _record_call(store_root, "failed", f"`llm_before_call` ({_door}) could not be asked, so the call was "
                                               f"not sent: {exc}", op=op, kind=BEFORE_CALL_KIND)
            from engram import logs as _logs
            _logs.swallowed("llm", f"{op} call — not sent, `llm_before_call` could not be asked", exc, advisory=False)
            return _not_sent(f"the function in `llm_before_call` could not be asked: {exc}")
        if _refusal is not None:
            # A refusal is the operator's limit doing its work, like the day's budget above: nothing sent, nothing
            # recorded against the model.
            from engram import logs as _logs
            _logs.swallowed("llm", f"{op} call refused by the function in `llm_before_call` — {_refusal}", None,
                            advisory=True)
            _hold(store_root, _purpose, _refusal, _door)        # it stands; the next calls do not ask again
            return _not_sent(f"the function in `llm_before_call` refused: {_refusal}")
        _used = _told_once(_after)
    payload = json.dumps(_body).encode()
    global LAST_TOKENS, TOKENS_TOTAL
    try:
        data = _post(_base_url(store_root), key, payload, timeout)
        _choice = (data.get("choices") or [{}])[0]
        text = (_choice.get("message", {}).get("content") or "").strip()
        # prefer the provider's real usage; fall back to the ~4 B/token estimate.
        usage = data.get("usage") or {}
        _pin, _pout = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if _pin is None and _pout is None:
            _total = int(usage.get("total_tokens") or 0)
            # A provider that gives only a total is counted as INPUT — prompts dominate every call
            # we make, and inventing an out/in ratio would put a fabricated number into a money
            # figure. `spend._split` treats a legacy bare total the same way, deliberately.
            _in, _out = (_total, 0) if _total else (max(1, len(prompt) // 4), max(1, len(text) // 4))
        else:
            _in, _out = int(_pin or 0), int(_pout or 0)
        LAST_TOKENS = _in + _out
        TOKENS_TOTAL += LAST_TOKENS
        _spend.record(_root, tokens_in=_in, tokens_out=_out)   # the SAME ledger the check reads
        _used(_in, _out)
        try:
            from engram import telemetry as _tel
            from engram.store import Store as _Store
            _tel.record(_Store(_root), "llm", {"op": op, "tokens": LAST_TOKENS,
                                               "tokens_in": _in, "tokens_out": _out,
                                               "model": _resolved_model, "reasoning": _effort,
                                               # what `quality._op_output_capped` counts.
                                               "max_tokens": _cap, "finish": _choice.get("finish_reason")})
        except Exception as exc:               # noqa: BLE001 — observation must not break the call
            from engram import logs as _logs
            _logs.swallowed("llm", "recording llm telemetry", exc, advisory=True)
        if _choice.get("finish_reason") == "length":
            _spent = (data.get('usage') or {}).get('completion_tokens', '?')
            _detail = (f"truncated: finish_reason='length' at the {_cap:,}-token output cap after {_spent} completion "
                       f"tokens — " + ("the reply was all reasoning and no answer" if not text
                                       else f"the answer was cut off after {len(text):,} chars and is not used"))
            # ⛔ NOT transient: the model reasoned past its cap on this op and a retry repeats it.
            # This must condemn on the FIRST occurrence, or the work lane keeps draining records
            # that can never produce anything.
            _record_call(store_root, "failed", _detail, op=op, kind="truncated")
            from engram import logs as _logs
            _logs.swallowed("llm", f"{op} call to {BASE_URL} ({len(prompt):,} chars)",
                            RuntimeError(_detail), advisory=False)
            return ""
        _record_call(store_root, "ok", op=op, kind="ok")
        return text
    except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as exc:
        detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        _used(None, None)
        gone = model_gone(exc)
        if isinstance(exc, urllib.error.HTTPError):
            detail += _provider_message(exc)
        if endpoint_unavailable(exc):
            _note_unavailable(detail)
        _kind = _failure_kind(exc)
        if _kind == "auth":
            # say WHAT refused, not only the code: the remedy is the key or the account, never a wait.
            detail = f"auth/payment refused by the provider — check the key and the account: {detail}"
        _record_call(store_root, "failed", detail, op=op, kind=_kind, gone=gone)
        if gone and model is None:
            # the model was retired between list refreshes: forget the list, resolve again (which
            # may adopt a same-line successor), and retry ONCE on a DIFFERENT id. The retry names its model
            # explicitly, so it can never resolve — or retry — again: no loop by construction.
            invalidate_models(store_root)
            try:
                _again = _model_for(op, store_root)
            except ModelUnavailable:
                _again = None
            if _again and _again != _resolved_model:
                return complete(prompt, temperature=temperature, timeout=timeout, store_root=store_root,
                                model=_again, op=op)
        from engram import logs as _logs
        _logs.swallowed("llm", f"{op} call to {BASE_URL} ({len(prompt):,} chars, timeout {timeout}s)",
                        exc, advisory=False)
        return ""


def _post(base_url: str, key: str, payload: bytes, timeout: int) -> dict:
    """The one network call in the package. Split out so a test can intercept THE BOUNDARY rather than
    patching `urllib` internals — and so `complete()` reads as: check budget, post, record.
    """
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions", data=payload, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def group_paragraphs(paragraphs: list[str]) -> dict:
    """Ask the LLM to GROUP verbatim paragraphs into 2-6 focused topics (for atomizing a giant page)."""
    numbered = "\n".join(f"[{i}] {p.strip()[:300]}" for i, p in enumerate(paragraphs))
    prompt = (
        "Group these numbered paragraphs into 2-6 focused, non-overlapping topics for a knowledge "
        "wiki. Output ONLY compact JSON mapping a short topic title to the list of paragraph indices "
        "that belong to it. Do NOT rewrite or summarize — only group.\n\n"
        f'Example: {{"retrieval": [0,1], "storage": [2,3,4]}}\n\n{numbered}'
    )
    raw = complete(prompt, op="group")
    if not raw:
        return {}
    try:
        start, end = raw.index("{"), raw.rindex("}") + 1
        data = json.loads(raw[start:end])
        return {str(k): [int(i) for i in v] for k, v in data.items() if isinstance(v, list)}
    except (ValueError, TypeError, KeyError):
        return {}


def distill(messages: list[tuple[str, str]], store_root: Path | None = None) -> str:
    """Distill a discussion into a tight summary. "" on failure ⇒ caller uses its outline."""
    chunks = [messages[i:i + _WINDOW] for i in range(0, len(messages), _WINDOW)] or [[]]
    parts = [p for p in (complete(_distill_prompt(c), store_root=store_root, op="distill")
                     for c in chunks)
             if p and p.strip() and p.strip().upper() != "NONE"]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    # More than one window: consolidate, so a long session yields ONE coherent 4-8 block set rather
    # than N sets that each restate the others. Falls back to the concatenation if the merge fails —
    # having every window's blocks beats having none.
    return complete(_merge_prompt(parts), store_root=store_root, op="distill-merge") or "\n\n".join(parts)


#: Messages per distillation window. Bounded by context, not by taste.
_WINDOW = 60


def _merge_prompt(parts: list[str]) -> str:
    return (
        "These are distilled blocks from consecutive windows of ONE working session. Consolidate "
        "them into the 4-8 most durable blocks for the whole session, in EXACTLY the same "
        "FACT/WHY/REF/KIND/SLOTS shape.\n\n"
        "Merge duplicates, drop what a later window superseded, and keep the block that carries the "
        "evidence. Invent nothing. If none is worth keeping, reply with exactly: NONE.\n\n"
        + "\n\n".join(parts)
    )


def _distill_prompt(messages: list[tuple[str, str]]) -> str:
    convo = "\n".join(f"{role.upper()}: {text[:1500]}" for role, text in messages)
    prompt = (
        "You are distilling a working session between a maker and Claude into durable knowledge.\n"
        "Output 4-8 blocks in EXACTLY this shape, nothing else:\n\n"
        "FACT: <one self-contained claim, a full sentence>\n"
        "WHY: <the reason, evidence or measurement behind it>\n"
        "REF: <ids it names, e.g. #17, ADR-42, or NONE>\n"
        "KIND: <one of: gotcha | fix | command | infra | frame | none>\n"
        "SLOTS: <slot>=<text> ;; <slot>=<text> ;; ...\n\n"
        "The KIND decides which slots you MUST supply, and you may only use a kind when the session\n"
        "genuinely gives you every one of its slots:\n"
        "  gotcha  -> trap, tell, fix        (a trap that looks fine; how you notice; what resolves it)\n"
        "  fix     -> symptom, cause, fix    (something broke; the root cause; what fixed it)\n"
        "  command -> intent, run            (what you want done; the exact command)\n"
        "  infra   -> ask, answer            (a question about this setup; the answer)\n"
        "  frame   -> frame, prevents, tell  (how to reason about a class of problem)\n"
        "  none    -> supply no slots\n\n"
        "🚨 Use KIND: none whenever the block does not really carry that kind's slots. A wrong kind\n"
        "with invented slots is worse than no page at all — it will be offered to someone mid-task.\n"
        "Do not stretch an observation into a 'frame', and do not invent a 'fix' for a trap whose\n"
        "resolution the session never found.\n\n"
        "Rules: FACT must stand alone months later — never 'we then decided', never 'this session'. "
        "Prefer decisions, root causes and traps over actions taken. Use ordinary prose with articles "
        "and verbs. Do not invent, do not flatter. If the session decided nothing worth recalling, "
        "reply with exactly: NONE.\n\n"
        f"{convo}"
    )
    return prompt
