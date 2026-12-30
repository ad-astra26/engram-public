"""An `infra` engram CONFIRMS ITSELF by a probe that RAN."""
from __future__ import annotations

import socket
from dataclasses import dataclass
from pathlib import Path

#: How long a single probe may block. Short on purpose: the daemon runs these on a cadence under a
#: CPU quota, and a hung probe is indistinguishable from a hung tick (a tick once did not
#: complete for 11 hours).
PROBE_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class ProbeResult:
    spec: str
    ok: bool
    detail: str


def _probe_port(target: str) -> ProbeResult:
    host, _, port = target.rpartition(":")
    if not host or not port.isdigit():
        return ProbeResult(f"port:{target}", False, "malformed — expected port:<host>:<n>")
    try:
        with socket.create_connection((host, int(port)), timeout=PROBE_TIMEOUT_S):
            return ProbeResult(f"port:{target}", True, f"{host}:{port} accepted a connection")
    except OSError as exc:
        return ProbeResult(f"port:{target}", False, f"{host}:{port} refused: {exc.__class__.__name__}")


def _probe_host(name: str) -> ProbeResult:
    try:
        socket.setdefaulttimeout(PROBE_TIMEOUT_S)
        addr = socket.gethostbyname(name)
        return ProbeResult(f"host:{name}", True, f"resolves to {addr}")
    except OSError as exc:
        return ProbeResult(f"host:{name}", False, f"does not resolve: {exc.__class__.__name__}")


def _probe_path(target: str) -> ProbeResult:
    p = Path(target)
    if not p.is_absolute():
        return ProbeResult(f"path:{target}", False, "malformed — a probe path must be absolute")
    return ProbeResult(f"path:{target}", p.exists(),
                       "exists" if p.exists() else "does not exist")


_FORMS = {"port": _probe_port, "host": _probe_host, "path": _probe_path}


def run(spec: str) -> ProbeResult:
    """Run one probe spec. An unknown form is a FAILED probe, never an exception and never a pass."""
    form, _, target = (spec or "").partition(":")
    fn = _FORMS.get(form.strip().lower())
    if not fn or not target:
        return ProbeResult(spec, False, f"unknown probe form {form!r} — expected one of {sorted(_FORMS)}")
    return fn(target.strip())


def probe_specs(page) -> list[str]:
    """The probes a page declares, from its `probe:` frontmatter (one per comma)."""
    if (page.kind or "") != "infra":
        return []
    import re as _re
    raw = ""
    for line in (page.raw or "").splitlines():
        m = _re.match(r"^\s*(?:\*\*)?probe(?:\*\*)?\s*:\s*\**\s*(.+)$", line, _re.I)
        if m:
            raw = m.group(1)
            break
    return [s.strip() for s in raw.split(",") if s.strip()]


def confirm_infra(store) -> dict:
    """Probe every `infra` page and seal an attestation for each that fully passes."""
    from engram import schema
    from engram.chain import Chain
    from engram.store import page_hash

    method, evidence = schema.confirms_by("infra")
    chain = Chain(store.chain_path("attest"))
    probed = confirmed = failed = passing = 0
    for page in store.pages():
        specs = probe_specs(page)
        if not specs:
            continue
        probed += 1
        results = [run(s) for s in specs]
        if not all(r.ok for r in results):
            failed += 1
            continue                      # seals nothing — the page decays on evidence, not on a timer
        passing += 1                      # it passed today, whether or not it was sealed before
        from engram import attest as _attest
        payload = _attest.encode(method, f"{evidence}: {'; '.join(r.detail for r in results)}",
                                 page_hash(page))
        if chain.sealed(page.name, payload):          # idempotent: probing twice is one attestation
            continue
        chain.append("attest", page.name, payload)
        confirmed += 1
    # named for what they count: `infra_confirmed` was NEW seals only and read as *how many are confirmed*.
    return {"infra_probed": probed, "infra_newly_confirmed": confirmed, "infra_passing": passing, "infra_failed": failed}
