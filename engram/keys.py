"""RETRIEVAL KEYS — what a page should be FOUND by, derived from real events."""
from __future__ import annotations

import re

#: Machine text tells you what it is: a path, a flag, a service, a dotted name, a snake/kebab id.
#: These survive re-typing where prose does not — the operation is stable even when the sentence
#: around it is improvised 654 different ways.
_OPERATION = re.compile(
    r"[a-z0-9]+(?:[._-][a-z0-9]+)+"
    r"|--?[a-z][a-z-]{2,}"              # flags: --no-pager
    r"|/[a-z0-9._/-]{3,}"
    r"|\b[a-z]{1,3}[0-9]{1,3}\b",
    re.I)

#: Words that match everything and therefore rank nothing.
_STOP = set("""the a an and or but if then than that this these those is are was were be been being am
do does did doing have has had having i you he she it we they me him her us them my your our their of
to in on at by for with from into about as so not no yes can could should would will shall may might
must just very really quite too also only even still yet now here there what which who when where why
how all any both each few more most other some such own same please thank thanks hello let need want
get got make made use used using work working try trying see look check run""".split())


def operation_keys(text: str, limit: int = 12) -> set[str]:
    """Identifiers out of machine text — the half that is stable across sessions."""
    out: set[str] = set()
    for m in _OPERATION.findall(text or ""):
        tok = m.strip("-/.").lower()
        # A mixed letters+digits token is admitted at ANY length: `t1` is 2 characters and is the
        # only word in "now restarting T1" that identifies anything. The length rule exists to drop
        # English noise, and this token can never BE English noise.
        mixed = bool(re.fullmatch(r"[a-z]{1,3}[0-9]{1,3}", tok))
        if (len(tok) >= 3 or mixed) and tok not in _STOP:
            out.add(tok)
            for part in re.split(r"[._/-]", tok):
                if len(part) >= 2 and part not in _STOP and not part.isdigit():
                    out.add(part)
        if len(out) >= limit:
            break
    return out


def prose_keys(text: str, limit: int = 12) -> set[str]:
    """Content WORDS, never phrases — 35.6% cross-session recurrence against 7.7% for 2-4 grams."""
    text = re.sub(r"\b\w+['\u2019](?:t|s|re|ve|ll|d|m)\b", " ", (text or "").lower())
    out: set[str] = set()
    for w in re.findall(r"[a-z][a-z0-9]{2,}", text):
        if w not in _STOP:
            out.add(w)
        if len(out) >= limit:
            break
    return out


def keys_for(text: str) -> set[str]:
    """Both families over one piece of captured context."""
    return operation_keys(text) | prose_keys(text)


MAX_KEY_DOC_FRACTION = 0.02

#: Below this many keyed pages there is no meaningful document frequency, and filtering would delete
#: a new store's only keys. A fresh install must not be punished for being small.
MIN_PAGES_FOR_DF_FILTER = 50


def recall_contexts(store) -> dict[str, list[set[str]]]:
    """`{page: [keys-per-query]}` learned from real recalls: the recorded recall queries, from
    `recalls.read`, what was typed and what it found.
    """
    from engram import recalls
    out: dict[str, list[set[str]]] = {}
    for row in recalls.read(store):
        if not row.get("query"):
            continue
        ks = keys_for(row["query"])
        if not ks:
            continue
        for name in row.get("cited") or []:
            # ⚠️ APPENDED as its own phrase, never merged into a per-page set. Each recalled query is
            # a separate thing a person typed; unioning them destroys exactly the boundary that makes
            # them evidence (see `keys_index`).
            bucket = out.setdefault(name, [])
            if ks not in bucket:
                bucket.append(ks)
    return out


def context_keys(store, contexts=None) -> dict[str, list[set[str]]]:
    """The CONTEXT half of `keys_index`: one key set per remembered phrase, from the context store's
    interpretations.
    """
    from engram import context as _context
    out: dict[str, list[set[str]]] = {}
    for node in (_context.all_contexts(store.root) if contexts is None else contexts):
        for interp in node.interpretations:
            ks = keys_for(interp.ask)
            if not ks:
                continue
            for name in interp.answers:
                bucket = out.setdefault(name, [])
                if ks not in bucket:            # dedup by key SET, never by ask string
                    bucket.append(ks)
    return out


def keys_index(store, contexts=None, context_part=None) -> dict[str, list[set[str]]]:
    """Every page's remembered contexts, **each kept as its own phrase** — K5 creation contexts plus every
    query that has since found the page.
    """
    src = context_keys(store, contexts) if context_part is None else context_part
    out: dict[str, list[set[str]]] = {name: list(sets) for name, sets in src.items()}
    # The recall telemetry stays a source. Every recall query is written to the context store too, so this
    # is arguably a second derivation of the same fact — but its key sets dedup against the ones above,
    # and removing it is its own claim rather than a side-effect of this one.
    learned = recall_contexts(store)
    for name, sets in learned.items():
        bucket = out.setdefault(name, [])
        for ks in sets:
            if ks not in bucket:
                bucket.append(ks)
    return out


#: Separates one remembered phrase from the next inside a keys-index row. A row is
#: `- [[name]] · word word | word word`, so each group stays a unit the reader can score on its own.
#: ` | ` cannot occur inside a key: `keys_for` emits only `[a-z0-9._/-]` tokens.
PHRASE_SEP = " | "


def render_keys_row(phrases: list[set[str]]) -> str:
    """The index-row text for one page's phrases. **The ONE definition of the on-disk shape** — the writer
    and the reader both go through this module rather than each spelling out a separator.
    """
    return PHRASE_SEP.join(" ".join(sorted(p)) for p in phrases if p)


def parse_keys_row(row: str) -> list[set[str]]:
    """Back into phrases. Tolerates a legacy row (no separator) as a single phrase, so a store indexed
    before this change still works — it simply has one merged phrase instead of several.
    """
    return [set(part.split()) for part in (row or "").split(PHRASE_SEP.strip()) if part.split()]


def phrase_strength(query_tokens: set[str], phrases: list[set[str]]) -> float:
    """How strongly this page's remembered phrases account for the query — **0.0 to 1.0**."""
    best = 0.0
    for p in phrases:
        if p:
            best = max(best, len(query_tokens & p) / len(p))
    return best


def phrase_evidence(query_tokens: set[str], phrases: list[set[str]]) -> bool:
    """Does the query reproduce a remembered phrase strongly enough to be EVIDENCE, not coincidence?"""
    return any(p and (len(query_tokens & p) >= 2 or (len(p) == 1 and query_tokens & p))
               for p in phrases)


COMMAND_NOISE = frozenset({
    "git", "cd", "ls", "cat", "echo", "sudo", "sh", "bash", "python", "python3", "pip", "npm",
    "run", "main", "origin", "master", "head", "true", "false", "tmp", "home", "usr", "bin",
})


def command_evidence(command_tokens: set[str], phrases: list[set[str]]) -> bool:
    """Is a COMMAND about to run reproducing a remembered phrase? The bar is ONE distinctive word."""
    meaningful = {t for t in command_tokens if t not in COMMAND_NOISE and len(t) > 2}
    if not meaningful:
        return False
    return any(p and (meaningful & p) for p in phrases)


# ── THE SELF-HEALING CAPTURE ─────────────────────────────────────────────────────────────────

def remember_context(store, page_name: str, context: str, *, engrams: list | None = None,
                     src: str = "prompt", tool: str = "", cmd: str = "", raw: str = "") -> bool:
    """A page proved useful — record the text that reached it. Returns True if anything was written."""
    from engram import context as _ctx
    try:
        return bool(_ctx.remember(store.root, context, engrams or [page_name],
                                  src=src, tool=tool, cmd=cmd, raw=raw))
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("keys", "remembering a context", exc)
        return False


#: A DEFINITION being introduced or changed — what an edit is ABOUT. Deliberately narrow: a bare
#: identifier appearing across many files has the same non-discriminating shape as a directory
#: component, so only things that DECLARE a name qualify.
_DEF = re.compile(
    r"\b(?:def|class|function|func|fn|const|let|var|type|struct|interface)\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)")


def edit_operation(file_path: str, *texts: str, limit: int = 8) -> set[str]:
    """WHAT an edit CHANGES — the file's basename, and the definition being changed."""
    ident: set[str] = set()
    base = str(file_path or "").strip().rstrip("/").rsplit("/", 1)[-1].strip()
    if base:
        ident.add(base.lower())
        stem = base.rsplit(".", 1)[0].lower()
        if len(stem) >= 3 and stem not in _STOP:
            ident.add(stem)
    defs: set[str] = set()
    for text in texts:
        for m in _DEF.finditer(str(text or "")):
            name = m.group("name").lower()
            if len(name) >= 3 and name not in _STOP:
                defs.add(name)
    return ident | set(sorted(defs)[:max(0, limit - len(ident))])


#: `ssh` options that take a VALUE — the host is the first word that is neither an option nor an option's value.
_SSH_VALUED = frozenset({"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q",
                         "-R", "-S", "-W", "-w"})
_REMOTE_PATH = re.compile(r"^(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9][A-Za-z0-9._-]*):")


def addressed_hosts(command: str) -> set[str]:
    """The remote hosts a shell command addresses — `ssh [opts] [user@]HOST …`, `scp`/`rsync …
    [user@]HOST:path`.
    """
    import shlex

    from engram.commands import WRAPPER_VALUE, WRAPPERS   # the ONE wrapper set; lazy: keys imports no engram module at load
    from engram.commands import simple_commands           # the ONE splitter: a quoted remote command stays whole
    hosts: set[str] = set()
    for _op, segment in simple_commands(command or ""):
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        while words:                             # step past VAR=value and wrappers (`sudo`, `timeout 60`, `nice -n 10`)
            head = words[0]
            if "=" in head and not head.startswith("-"):
                words = words[1:]
                continue
            if head.rsplit("/", 1)[-1] in WRAPPERS:
                words = words[1:]
                while words and (words[0].startswith("-") or WRAPPER_VALUE.fullmatch(words[0])):
                    words = words[1:]
                continue
            break
        if not words:
            continue
        tool = words[0].rsplit("/", 1)[-1]
        if tool == "ssh":
            i = 1
            while i < len(words):
                w = words[i]
                if w in _SSH_VALUED:
                    i += 2
                    continue
                if w.startswith("-"):
                    i += 1
                    continue
                hosts.add(w.split("@", 1)[-1])
                break
        elif tool in ("scp", "rsync"):
            for w in words[1:]:
                m = _REMOTE_PATH.match(w)
                if m and not w.startswith(("/", ".", "~")):
                    hosts.add(m.group(1))
    return hosts


def command_operation(command: str, limit: int = 8) -> set[str]:
    """WHAT a shell command DOES — executables, script names, subcommands, service names, flags."""
    out: set[str] = set()
    for raw in re.split(r"[|;&]+|\s+", command or ""):
        tok = raw.strip().strip("\"'`()")
        if not tok:
            continue
        if tok.startswith("-"):                       # a flag names the mode: --force, --ff-only
            f = tok.lstrip("-").lower()
            if len(f) > 2 and f not in _STOP:
                out.add(f)
            continue
        if "/" in tok:                                # a path: keep a SCRIPT basename, drop the dirs
            base = tok.rstrip("/").rsplit("/", 1)[-1].lower()
            if "." in base and len(base) > 3:
                out.add(base)
            continue
        low = tok.lower()
        if len(low) >= 3 and low not in _STOP and not low.isdigit():
            out.add(low)
        if len(out) >= limit:
            break
    return out
