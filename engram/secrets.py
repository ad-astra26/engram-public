"""The in-process secret gate for STORE WRITES."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

_VENDORS = (
    # A capital letter, a long piece without a dash, or the beginning of a UUID: `sk-learn-experiments-2026` is a folder.
    ("OpenAI or Anthropic", r"sk-(?=[a-z0-9_-]{0,200}[A-Z]|[a-z0-9]{16}|[a-z0-9_-]{0,40}[a-z0-9]{20}|[a-z0-9-]{0,20}[0-9a-f]{8}-[0-9a-f]{4}-)[A-Za-z0-9_-]{16,}", ("sk-",)),
    ("GitHub", r"gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,}",
     ("gho_", "ghp_", "ghu_", "ghs_", "ghr_", "github_pat_")),
    ("GitLab", r"glpat-[A-Za-z0-9_-]{20,}", ("glpat-",)),
    ("Slack", r"xox[baprs]-[A-Za-z0-9-]{10,}", ("xox",)),
    ("AWS", r"AKIA[0-9A-Z]{16}", ("AKIA",)),
    ("Google", r"AIza[0-9A-Za-z_-]{30,}", ("AIza",)),
    ("DigitalOcean", r"do[opr]_v1_[a-f0-9]{40,}", ("_v1_",)),
    ("Stripe", r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}", ("k_live_", "k_test_")),
    ("Stripe", r"whsec_[A-Za-z0-9+/=]{24,}", ("whsec_",)),
    ("npm", r"npm_[A-Za-z0-9]{36}", ("npm_",)),
    ("PyPI", r"pypi-[A-Za-z0-9_-]{50,}", ("pypi-",)),
    ("Hugging Face", r"hf_[A-Za-z0-9]{30,}", ("hf_",)),
    ("SendGrid", r"SG\.[A-Za-z0-9_-]{16,64}\.[A-Za-z0-9_-]{30,}", ("SG.",)),
)
#: A Telegram bot's key begins with the bot's number, and its API puts `bot` right before it (`/bot<key>/sendMessage`), so
#: it is the one shape that may follow a letter.
_TELEGRAM = ("Telegram", r"(?<![0-9])[0-9]{8,12}:AA[A-Za-z0-9_-]{30,}", (":AA",))
#: Where a key may begin: at a word's start, after `_`, or right after what ends in a letter and is none: an escape inside JSON
#: (`\\n`), a terminal's colour (`[32m`), an encoded sign in an address (`%3D`).
_START = r"(?:\b|(?<=_)|(?<=\\[bfnrt])|(?<=\\u[0-9a-fA-F]{4})|(?<=[0-9]m)|(?<=%[0-9a-fA-F]{2}))"
def _first(shape: str) -> str:
    """The letter a shape begins with (one, or a class of them), asked for before `_START`: five looks back
    at every letter of a text cost 72 ms for 1 MB, and 13 behind this. Every alternative of one shape
    begins with the same.
    """
    return shape[:shape.index("]") + 1] if shape[0] == "[" else shape[0]


#: Whose, its shape, and what every such key contains: a text without that is not searched for the shape at all, or every
#: capture would pay for every vendor.
_KNOWN = tuple((who, re.compile(shape if who == "Telegram" else f"(?={_first(shape)}){_START}(?:{shape})"), has)
               for who, shape, has in (*_VENDORS, _TELEGRAM))
_KNOWN_BYTES = tuple((re.compile(shape.pattern.encode("ascii")), tuple(lit.encode("ascii") for lit in has))
                     for _who, shape, has in _KNOWN)
#: Where a key can stand around its literal: 12 digits before, and past the shortest form of every shape after it.
_BEFORE, _AFTER = 13, 200


def holds_vendor_key(raw) -> bool:
    """Does `raw` (bytes, or a mapped file) hold a key some vendor's shape names? The shapes are ASCII, so
    the bytes answer what the text would.
    """
    for shape, literals in _KNOWN_BYTES:
        for literal in literals:
            at = raw.find(literal)
            while at >= 0:
                if shape.search(raw, max(0, at - _BEFORE), at + _AFTER):
                    return True
                at = raw.find(literal, at + 1)
    return False


def vendor_keys(text: str) -> "tuple[str, list[str]]":
    """`(text with each vendor's key replaced by its category, whose each was)`: the FIRST rule of
    `redact`, alone.
    """
    whose: list[str] = []
    for who, shape, has in _KNOWN:
        if any(literal in text for literal in has):
            text, n = shape.subn(lambda _m: _mark("known-credential-prefix"), text)
            whose += [who] * n
    return text, whose

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")

#: A URL carrying inline credentials: scheme://user:password@host
_URL_CREDS = re.compile(r"\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]+:([^\s@/]{6,})@")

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


def stored_values(text: str) -> tuple[str, int]:
    """`(text without the values this machine stores as secrets, how many stood there)`. They need no
    shape: the store knows them.
    """
    from engram import secrets_at_rest
    n = 0
    for value in secrets_at_rest.known_values():
        if value in text:
            n += text.count(value)
            text = text.replace(value, _mark("stored-secret"))
    return text, n


_SAID_WORDS = ("password", "passwd", "passphrase", "passcode", "pwd", "api key", "apikey", "api token", "access token", "auth token", "bot token", "secret key", "heslo")
_SAID = re.compile(r"(?i)\b(?:" + "|".join(_SAID_WORDS) + r")\b(?: for [^\n:]{1,40}?)?(?:[\\\"'`*]{0,4}\s*:[\s\\`'\"*]+|\s+is\b:?[\s\\`'\"*]+)([^\s`'\"<>\[\]()*\\]{8,})")
_CODE = re.compile(r"[{}$/\\=:;|.,]|_[a-z]|--")


def _is_said_password(value: str) -> bool:
    value = value.rstrip(".,;:!?")
    return (len(value) >= 8 and all(re.search(p, value) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
            and not _CODE.search(value))


def redact(text: str) -> tuple[str, list[Finding]]:
    """`(text with every credential replaced by its category, the findings)`. Empty findings ⇒ unchanged."""
    findings: list[Finding] = []

    def _said(m: re.Match) -> str:
        if not _is_said_password(m.group(1)):
            return m.group(0)
        value = m.group(1).rstrip(".,;:!?")
        findings.append(Finding("said-password", "a password said in a sentence"))
        at = m.start(1) - m.start()
        return m.group(0)[:at] + _mark("said-password") + m.group(0)[at + len(value):]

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
    out, n_stored = stored_values(text)
    findings += [Finding("stored-secret", "the value of a stored secret")] * n_stored
    out, whose = vendor_keys(out)
    findings += [Finding("known-credential-prefix", f"a {who} key") for who in whose]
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
    lower = out.lower()
    if any(word in lower for word in _SAID_WORDS):
        out = _SAID.sub(_said, out)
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
            f"Write what the value IS in its place (for example `<the deploy token>`). A real one is stored "
            f"by a person, encrypted, with `engram secret add <name>`.")


def refuse(text: str) -> None:
    """Deliberate capture REFUSES where automatic capture redacts: raise `CredentialRefused` if `text` may
    not be stored as it is. One retyped save is cheap; a credential sealed once is surfaced for good.
    """
    found = scan(text)
    if found:
        raise CredentialRefused(found)
