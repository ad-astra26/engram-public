"""The in-process secret gate for STORE WRITES."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

#: Unambiguous vendor prefixes — if one appears, it is a credential, no entropy question asked.
_KNOWN = re.compile(
    r"\b("
    r"sk-[A-Za-z0-9_-]{16,}"            # OpenAI-style
    r"|ghp_[A-Za-z0-9]{20,}"            # GitHub PAT
    r"|gho_[A-Za-z0-9]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"    # Slack
    r"|AKIA[0-9A-Z]{16}"                # AWS access key id
    r"|AIza[0-9A-Za-z_-]{30,}"          # Google API key
    r")"
)

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")

#: A URL carrying inline credentials: scheme://user:password@host
_URL_CREDS = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:([^\s@/]{6,})@")

#: `KEY=VALUE` / `--flag=VALUE` / `--flag VALUE` — the structural carrier. The NAME must look
#: secret-ish; a bare `PYTHONPATH=.` or `--store /tmp/x` must never trip the gate.
_SECRETISH_NAME = re.compile(
    r"(?i)\b[A-Z0-9_-]*(SECRET|PASSWORD|PASSWD|TOKEN|API[_-]?KEY|APIKEY|ACCESS[_-]?KEY|"
    r"PRIVATE[_-]?KEY|CREDENTIAL|AUTH|BEARER|SESSION[_-]?KEY|CLIENT[_-]?SECRET)[A-Z0-9_-]*\b"
)

_ASSIGNMENT = re.compile(r"([A-Za-z0-9_.-]{1,128})\s*=\s*['\"]?([^\s'\"]+)")
_FLAG_VALUE = re.compile(r"--([A-Za-z0-9_.-]{1,128})[=\s]+['\"]?([^\s'\"]+)")


#: `Authorization: Bearer <token>` / `Basic <b64>` / `token <t>` — an HTTP auth header. The value is
#: taken unconditionally: the scheme word IS the declaration that what follows is a credential, so
#: there is nothing to judge by shape or entropy.
_AUTH_HEADER = re.compile(r"(?i)\b(authorization|proxy-authorization)\s*:\s*"
                          r"(bearer|basic|token|digest)\s+([^\s'\"]+)")

_ATTACHED_PASSWORD = re.compile(r"(?<![\w-])(-[pP])([^\s'\"-][^\s'\"]{5,})")

_USER_COLON_PASS = re.compile(
    r"(?<![\w-])(--user|-u)[=\s]+['\"]?([A-Za-z0-9_.@$-][^\s:'\"%]*):([^\s'\"]{4,})")

#: Below this length a high-entropy-looking value is far more likely to be a path fragment, a hash
#: prefix a human typed, or a flag argument than a credential.
_MIN_SECRET_LEN = 16

#: Shannon bits/char above which a string of that length is credential-shaped rather than words.
_ENTROPY_BITS = 3.2


@dataclass(frozen=True)
class Finding:
    """One reason a text may not be stored. `what` is a category, never the secret itself — a finding is
    printed to a terminal and must not re-leak what it just caught.
    """

    kind: str
    where: str


def _entropy(value: str) -> float:
    """Shannon entropy in bits/char. Random tokens sit high; english and paths sit low."""
    if not value:
        return 0.0
    return -sum(
        (n / len(value)) * math.log2(n / len(value))
        for n in (value.count(c) for c in set(value))
    )


def _looks_like_a_secret_value(value: str) -> bool:
    """A long, mixed-alphabet, high-entropy blob with no path/URL structure."""
    if len(value) < _MIN_SECRET_LEN:
        return False
    if value.startswith(("/", "./", "../", "~", "$")) or "/" in value:
        return False                      # a filesystem path, not a credential
    if not re.fullmatch(r"[A-Za-z0-9+/=_.-]+", value):
        return False
    classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    return classes >= 2 and _entropy(value) >= _ENTROPY_BITS


#: What replaces a credential in redacted text. It names the CATEGORY, never the secret — the same
#: rule `Finding` follows — so the hole in the record explains itself instead of being a silent gap.
def _mark(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def redact(text: str) -> tuple[str, list[Finding]]:
    """`(text with every credential replaced by its category, the findings)`. Empty findings ⇒ unchanged."""
    findings: list[Finding] = []

    def _known(m: re.Match) -> str:
        findings.append(Finding("known-credential-prefix", "a vendor token pattern"))
        return _mark("known-credential-prefix")

    def _pem(m: re.Match) -> str:
        findings.append(Finding("private-key-block", "a PEM private key header"))
        return _mark("private-key-block")

    def _url(m: re.Match) -> str:
        findings.append(Finding("inline-url-credentials", "user:password@host in a URL"))
        return m.group(0).replace(m.group(1), _mark("inline-url-credentials"), 1)

    def _pair(m: re.Match) -> str:
        name, value = m.group(1), m.group(2)
        named = bool(_SECRETISH_NAME.search(name))
        if named and len(value) >= 8:
            kind = "secret-named-assignment"
        elif _looks_like_a_secret_value(value):
            kind = "high-entropy-value"
        else:
            return m.group(0)
        findings.append(Finding(kind, f"{name}=…"))
        return m.group(0).replace(value, _mark(kind), 1)

    def _auth_header(m: re.Match) -> str:
        findings.append(Finding("auth-header", f"{m.group(2).title()} credential in an auth header"))
        return m.group(0).replace(m.group(3), _mark("auth-header"), 1)

    def _attached_pw(m: re.Match) -> str:
        findings.append(Finding("attached-password-flag", f"{m.group(1)}…"))
        return m.group(1) + _mark("attached-password-flag")

    def _user_pass(m: re.Match) -> str:
        findings.append(Finding("user-colon-password", f"{m.group(1)} user:…"))
        return m.group(0).replace(m.group(3), _mark("user-colon-password"), 1)

    has_eq, has_colon, has_dash = "=" in text, ":" in text, "-" in text
    out = _KNOWN.sub(_known, text)
    if "-----BEGIN" in out:
        out = _PEM.sub(_pem, out)
    if "://" in out:
        out = _URL_CREDS.sub(_url, out)
    # Before the generic assignment rules: an auth header's value is a credential by declaration, and
    # letting `_ASSIGNMENT` see it first would judge it on entropy and let a short one through.
    if has_colon:
        out = _AUTH_HEADER.sub(_auth_header, out)
    if has_dash:
        out = _ATTACHED_PASSWORD.sub(_attached_pw, out)
        if has_colon:
            out = _USER_COLON_PASS.sub(_user_pass, out)
    if has_eq:
        out = _ASSIGNMENT.sub(_pair, out)
    if has_dash:
        out = _FLAG_VALUE.sub(_pair, out)
    return out, findings


def scan(text: str) -> list[Finding]:
    """Every reason `text` must not be written to the store. Empty list ⇒ safe to store."""
    return redact(text)[1]


#: How every refusal of a deliberate save opens: one wording, shared by the doors and by their proof.
REFUSED = "refused, nothing was saved: the text holds what looks like a credential"


class CredentialRefused(ValueError):
    """A deliberate save carried a credential. Its text names the CATEGORY and never the value: it is
    printed to a terminal and returned to an agent, and must not leak again what it has just caught.
    """

    def __init__(self, findings: list[Finding]) -> None:
        self.findings = list(findings)
        kinds = ", ".join(sorted({f.kind for f in self.findings}))
        super().__init__(
            f"{REFUSED} ({kinds}). A page is read into later sessions, and what is sealed cannot be unsealed. "
            f"Write what the value IS in its place (for example `<the deploy token>`). A real one belongs in a page "
            f"of kind `secret`, which is encrypted and never indexed.")


def refuse(text: str) -> None:
    """Deliberate capture REFUSES where automatic capture redacts: raise `CredentialRefused` if `text` may
    not be stored as it is. One retyped save is cheap; a credential sealed once is surfaced for good.
    """
    found = scan(text)
    if found:
        raise CredentialRefused(found)
