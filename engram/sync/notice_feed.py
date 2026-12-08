"""The client half of the notice feed — pull, dedupe, remember."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from engram.sync import feed_protocol

FEED_DIR = ".engram-notices"

#: A fetch may not hold up a hook. Shorter than the transport's 30 s on purpose — this is decoration,
#: and decoration that blocks a terminal is worse than decoration that is absent.
TIMEOUT_SECONDS = 5.0

#: How many seen ids to keep. Bounded so the file cannot grow without limit on a long-lived machine;
#: a notice older than this has long stopped being news.
SEEN_LIMIT = 500


def feed_path(store_root: Path) -> Path:
    return Path(store_root) / FEED_DIR / "feed.json"


def _read(store_root: Path) -> dict:
    """A corrupt or absent file degrades to *"nothing recorded"* — never to an exception on a hook."""
    try:
        return json.loads(feed_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(store_root: Path, doc: dict) -> None:
    p = feed_path(store_root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        tmp.replace(p)              # atomic: a reader never sees half a file
    except OSError:
        pass                        # observability must never break the thing it observes


def notice_id(n: dict) -> str:
    """A deterministic handle for one notice, so a repeat is suppressible without server state."""
    return f"{n.get('kind', '')}:{n.get('at', '')}"


def fetch(store_root: Path, cfg, *, now: float | None = None) -> dict | None:
    """Ask the account service what it has to say. `None` when we cannot or should not ask."""
    origin = (getattr(cfg, "account_service_origin", "") or "").strip()
    account_id = (getattr(cfg, "account_id", "") or "").strip()
    if not origin or not account_id:
        # 🚨 Not configured ⇒ we do not guess a hostname. A client that invents an endpoint is a
        # client that talks to somebody else's server.
        return None

    ts = int(now if now is not None else time.time())
    try:
        from engram.sync.challenge import sign_challenge
        from engram.sync.keyring import device_signing_keys
        pub, _secret = device_signing_keys()
        sig = sign_challenge(feed_protocol.feed_challenge(account_id, ts))
    except Exception:      # silent-ok: no device key yet is a normal state, not a failure
        return None

    q = urllib.parse.urlencode({"account_id": account_id, "ed25519_public": pub.hex(),
                                "signature": sig.hex(), "ts": ts})
    url = f"{origin.rstrip('/')}{feed_protocol.NOTICE_PATH}?{q}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as r:
            doc = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None                 # unreachable is not a notice, and not worth raising on a hook

    if not isinstance(doc, dict) or not isinstance(doc.get("notices"), list):
        return None                 # a malformed answer is no answer

    doc["observed_at"] = ts         # newest observation wins, so every one is stamped
    rec = _read(store_root)
    rec["last"] = doc
    _write(store_root, rec)
    return doc


def unseen(store_root: Path, feed: dict | None = None) -> list[dict]:
    """The notices this machine has not yet shown. when there is nothing, or nothing recorded."""
    rec = _read(store_root)
    doc = feed if feed is not None else rec.get("last")
    if not isinstance(doc, dict):
        return []
    seen = set(rec.get("seen") or [])
    return [n for n in doc.get("notices", []) if notice_id(n) not in seen]


def mark_seen(store_root: Path, notices: list[dict]) -> None:
    """Remember that these were shown HERE. Never sent anywhere."""
    if not notices:
        return
    rec = _read(store_root)
    seen = list(dict.fromkeys((rec.get("seen") or []) + [notice_id(n) for n in notices]))
    rec["seen"] = seen[-SEEN_LIMIT:]     # bounded; the oldest ids stopped being news long ago
    _write(store_root, rec)


def last_observed(store_root: Path) -> tuple[int, str, str]:
    """`(observed_at, text, kind)` for the most severe UNSEEN notice we hold, or `(observed_at, "", "")`."""
    doc = _read(store_root).get("last")
    if not isinstance(doc, dict):
        return 0, "", ""
    at = int(doc.get("observed_at") or 0)
    items = unseen(store_root, doc)
    if not items:
        return at, "", ""
    head = items[0]
    text = head.get("text", "")
    action = head.get("action", "")
    return at, f"{text} {action}".strip(), str(head.get("kind") or "")


def take(store_root: Path) -> list[dict]:
    """The notices to show on THIS machine right now — and record that we showed them."""
    items = unseen(store_root)
    mark_seen(store_root, items)
    return items


def poll_if_due(store_root: Path, cfg, *, now: float | None = None) -> dict | None:
    """Fetch, but no more often than the feed itself asked for. `None` when not due or not possible."""
    ts = now if now is not None else time.time()
    rec = _read(store_root)
    last = rec.get("last") or {}
    due_after = float(last.get("poll_after_seconds") or 3600)
    if last.get("observed_at") and ts - float(last["observed_at"]) < due_after:
        return None
    return fetch(store_root, cfg, now=ts)
