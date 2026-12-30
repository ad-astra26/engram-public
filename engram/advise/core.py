"""The advisor core — terminal-agnostic relevance + the card."""
from __future__ import annotations

import math
import re
import shlex
from typing import NamedTuple
from dataclasses import dataclass, field, replace

from engram import schema
#: `context` is bound as `context_store` because `advise()`'s own first parameter is named `context`
#: (the TEXT being judged) and would shadow the module inside the one function that needs it.
from engram import context as context_store
from engram.router import _idf, _index_rows, _tokens
from engram.store import scorable_row as _scorable_row, Store

RELEVANCE_FLOOR = 0.18

MAX_CARD_TOKENS = 140
TITLE_CARD_TOKENS = 60

#: how to use a card, said ONCE per session, on its first card. Every later
#: card carries none: a tip on every card is the wallpaper the redesign exists to end. Outside the card's budget, because
#: it is paid once. The skill carries the full "when a card appears" section.
CARD_TIP = ("ⓘ cards are facts — act on one or ignore it; ↪ walks to the session that learned it; "
            "`engram used <page>` when one changed what you did")

#: The summary may be truncated to make room for links, but never below this — a card with links and
#: no summary cannot answer *"is this worth a detour?"*, which is the one question a card exists for.
#: Below the floor, links yield instead.
MIN_SUMMARY_BYTES = 40

SILENCE_NO_INDEX = "no-index"                  # the store has no searched index — nothing CAN be offered
SILENCE_CONTEXT_TOO_SHORT = "context-too-short"  # below the checkpoint's minimum: too little to judge
SILENCE_LOW_INTENT = "low-intent-phrase"       # a known continuation phrase — wait for real context
SILENCE_NO_CANDIDATE = "no-candidate"          # no index row shared a single distinctive token
SILENCE_BELOW_FLOOR = "below-floor"            # something matched, nothing cleared RELEVANCE_FLOOR
SILENCE_ALL_EXCLUDED = "all-excluded"          # every candidate was already offered this session
SILENCE_NOT_TOPICAL = "not-topical"            # matched only incidental prose, never the page's identity
SILENCE_TIED = "tied"                          # nothing was distinctively the answer
SILENCE_UNKNOWN_CHECKPOINT = "unknown-checkpoint"  # a moment no schema entry declares — a WIRING fault
SILENCE_OUT_OF_SCOPE = "out-of-scope"          # pages MATCHED, but none may surface at this moment
SILENCE_ROW_DRIFTED = "row-drifted"            # the index row no longer matches the page
SILENCE_NO_PROJECT = "no-project"             # no session project: no scope to filter by
SILENCE_CARDS_OFF = "cards-off"               # `config.advisor_cards` is off: nothing is selected
SILENCE_FAILURE_UNMATCHED = "failure-unmatched"   # a failure was read and no in-scope page quotes it

#: Below this many distinctive tokens a context is too short to judge (e.g. "fix it", "go on"): the
#: floor is a ratio, so a 2-token context trivially hits 0.5 on one incidental match. Short prompts are
#: the common case mid-work, so guessing on them is how the advisor becomes wallpaper — stay silent.
MIN_CONTEXT_TOKENS = 4

MIN_TOOL_CONTEXT_TOKENS = 1

class PhraseFilter:
    """Phrases that carry NO retrieval intent, however distinctive their words look."""

    def __init__(self, phrases: tuple[str, ...] = ()) -> None:
        self._phrases = {self._norm(p) for p in phrases}

    @staticmethod
    def _norm(s: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())

    def add(self, *phrases: str) -> "PhraseFilter":
        self._phrases.update(self._norm(p) for p in phrases)
        return self

    def mutes(self, context: str) -> bool:
        """True iff the WHOLE context is one of these phrases and nothing else."""
        return self._norm(context) in self._phrases


#: A tie may only be answered with MULTIPLE cards above this score. Below it, a tie still means
#: "nothing is distinctively the answer" and the advisor stays silent — the off-topic prompts in the
#: labelled set tie at the bottom of the range, and a tie among weak candidates is noise, not choice.
MULTI_OFFER_FLOOR = 0.30


#: How close a runner-up must be to the winner to be offered ALONGSIDE it (k > 1). The point is to
#: answer a tie with "here are both" instead of silence — not to widen the net. At 1.0 it is a strict
#: tie; below ~0.9 it stops being a tie and starts being a second guess.
TIE_MARGIN = 0.95


#: The built-in low-intent list. Deliberately tiny and literal — every entry is a phrase that refers
#: to the conversation rather than to the store. Add here (or via `MUTED.add(...)`) as more surface.
MUTED = PhraseFilter((
    "fix it",
))


DISTINCTIVE_IDF = 4.0

_SEARCH_BINARIES = frozenset({"grep", "egrep", "fgrep", "rg", "ripgrep", "ag", "ack", "ack-grep",
                              "ugrep", "fd", "fdfind"})

#: Shell operators that end one command and begin another — this is all the grammar we need.
_OPERATORS = frozenset({"|", "||", "&&", ";", "&", "(", ")", "{", "}", "!"})

#: Commands that RUN another command. A search binary after one of these is still the real command. The ONE set lives
#: in `commands.WRAPPERS`: this was a third copy, without `setsid`, and it read `timeout 60s` as no wrapper value.
from engram.commands import WRAPPER_VALUE as _WRAPPER_VALUE, WRAPPERS as _WRAPPERS  # noqa: E402

#: `find`/`fd` declare the term in a FLAG VALUE rather than the first positional, so they need their
#: own tiny rule instead of being forced into the one above.
_FD_BINARIES = frozenset({"fd", "fdfind"})
_FD_VALUE_FLAGS = frozenset({"-e", "--extension", "-t", "--type", "-d", "--max-depth",
                              "-E", "--exclude", "-x", "--exec"})
_FIND_TERM_FLAGS = frozenset({"-name", "-iname", "-path", "-ipath", "-regex", "-iregex"})

_PATTERN_FLAGS = frozenset({"-e", "--regexp"})
_VALUE_FLAGS = frozenset({"-m", "--max-count", "-A", "-B", "-C", "-g", "-t", "--type",
                           "--include", "--exclude", "--glob", "-f", "--file"})

#: Regex metacharacters carry no topical signal; blank them so `_tokens` sees words, not syntax.
_REGEX_NOISE = re.compile(r"[\\^$.*+?()\[\]{}|/=]+")


def _clean(term: str) -> str:
    """Blank regex punctuation so `_tokens` sees words, not syntax (`foo.*bar` -> `foo bar`)."""
    return _REGEX_NOISE.sub(" ", term).strip()


def search_terms(command: str) -> str:
    """The declared search term inside a shell command, or `""` if this command is not a search."""
    try:
        tokens = shlex.split(command)
    except ValueError:                 # unbalanced quotes — a partial command is still worth reading
        tokens = command.split()

    at_command = True                  # the next real token is the command being run
    for i, token in enumerate(tokens):
        if token in _OPERATORS:
            at_command = True
            continue
        if not at_command:
            continue
        binary = token.rsplit("/", 1)[-1]          # /usr/bin/grep and grep are one declaration
        if binary in _WRAPPERS or token.startswith("-") or _WRAPPER_VALUE.fullmatch(token):
            continue                   # a wrapper or its argument — still before the real command
        at_command = False             # THIS token is the command; anything after it is an argument
        rest = tokens[i + 1:]
        if binary == "find":
            for j, tok in enumerate(rest):
                if tok in _FIND_TERM_FLAGS and j + 1 < len(rest):
                    return _clean(rest[j + 1])
            continue
        if binary not in _SEARCH_BINARIES:
            continue
        # `fd PATTERN` takes a positional like grep, but spells its value-flags differently.
        value_flags = _FD_VALUE_FLAGS if binary in _FD_BINARIES else _VALUE_FLAGS
        pattern_flags = frozenset() if binary in _FD_BINARIES else _PATTERN_FLAGS
        skip = False
        for j, tok in enumerate(rest):
            if skip:
                skip = False
                continue
            if tok in _OPERATORS:
                break                  # the search ended without naming a term
            if tok in pattern_flags and j + 1 < len(rest):
                return _clean(rest[j + 1])
            if tok in value_flags:
                skip = True
                continue
            if tok.startswith("-") and tok != "-":
                continue               # a bare flag, or --flag=value we do not need
            return _clean(tok)
    return ""


_DELIBERATED = (schema.PROMPT, schema.SESSION_START)
CHECKPOINT_MINIMUMS = {
    cp: (MIN_CONTEXT_TOKENS if cp in _DELIBERATED else MIN_TOOL_CONTEXT_TOKENS)
    for cp in schema.CHECKPOINTS
}


def eligible_kinds(checkpoint: str) -> frozenset[str]:
    """Page kinds the advisor may CONSIDER at this moment: the SCOPE stage."""
    return frozenset(schema.surfaces_at(checkpoint))

#: Tokens that carry no topical signal. `router._tokens` already drops ≤3-char words; these are the
#: longer ones that dominate coding-terminal prompts and would otherwise manufacture false overlap.
#: Kept SMALL and lexical on purpose: this is Stage 0's honest mechanism, not a pretend-semantic layer.
_STOPWORDS = frozenset("""
    about after again against all also and any are because been before being between both but can
    could did does doing down during each few for from further had has have having her here hers him
    his how into its itself just like made make many may more most must not now off once only other
    our out over own same she should some such than that the their them then there these they this
    those through too under until very was way were what when where which while who why will with
    would you your yours
""".split())


@dataclass(frozen=True)
class Card:
    """"""

    name: str
    summary: str
    score: float
    status: str = "provisional"

    links: tuple[str, ...] = ()
    #: the fact and the door, filled by `advise()` for the cards actually offered (`_card_facts`).
    kind: str = ""
    face: tuple = ()          # ((slot, text), (slot, text)): the situation, then what to do
    because: str = ""         # why it fired: the terms matched, or the question it answered before
    walk: str = ""            # the page's `session:`, first 8 — `engram_ask(session=...)` reaches that conversation
    walk_date: str = ""       # the page's `created:`
    answered: int = 0         # distinct earlier questions it answered — the `used` axis
    first: bool = False       # the session's FIRST card carries `CARD_TIP`, once

    def render(self, pull: str) -> str:
        """The card as the agent sees it mid-work."""
        from engram.telemetry import BYTES_PER_TOKEN     # the ONE token proxy, no second one

        def _card(summary: str, links: list[str]) -> str:
            mark = {"provisional": " ⟨provisional⟩", "decayed": " ⟨DECAYED — reverify⟩"}.get(
                self.status, "")
            also = "".join(f" · [[{l}]]" for l in links)
            return (f"💡 [[{self.name}]]{mark} — {summary} · "
                    f"{pull.format(name=self.name)} to pull it{also}")

        if len(self.face) == 2:
            return self._render_fact(pull, MAX_CARD_TOKENS * BYTES_PER_TOKEN)
        budget = TITLE_CARD_TOKENS * BYTES_PER_TOKEN
        summary = self.summary
        links = list(self.links)

        while True:
            room = budget - len(_card("", links).encode("utf-8"))
            if room >= min(len(summary.encode("utf-8")), MIN_SUMMARY_BYTES) or not links:
                break
            links.pop()

        overflow = len(_card(summary, links).encode("utf-8")) - budget
        if overflow > 0:
            keep = max(0, len(summary.encode("utf-8")) - overflow - 1)   # -1 for the ellipsis
            summary = summary.encode("utf-8")[:keep].decode("utf-8", "ignore").rstrip() + "…"
        return _card(summary, links) + (f"\n   {CARD_TIP}" if self.first else "")   # the tip, outside the budget


def _cut_text(text: str, nbytes: int) -> str:
    """`text` cut to at most `nbytes` UTF-8 bytes at a word, with `…` — or whole when it fits."""
    if len(text.encode("utf-8")) <= nbytes:
        return text
    head = text.encode("utf-8")[:max(0, nbytes - 3)].decode("utf-8", "ignore")
    if " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:—-") + "…"


def _render_fact(self, pull: str, budget: int) -> str:
    """The card as the FACT and a DOOR."""
    mark = {"provisional": " ⟨provisional⟩", "decayed": " ⟨DECAYED — reverify⟩"}.get(self.status, "")
    (_s1, situation), (_s2, action) = self.face
    walk: list[str] = []
    if self.walk:
        walk.append(f"↪ engram_ask(session='{self.walk}')" + (f" · {self.walk_date}" if self.walk_date else "")
                    + " — the session that learned this")
    if self.links:
        walk.append("also " + " ".join(f"[[{l}]]" for l in self.links))
    if self.answered:
        walk.append(f"answered {self.answered} earlier question{'s' if self.answered != 1 else ''}")
    tail = "\n   " + " · ".join(walk) if walk else ""

    def _compose(sit: str, act: str, cut: bool) -> str:
        because = f" · because {self.because}" if self.because else ""
        pulled = f" · {pull.format(name=self.name)} to pull it" if cut else ""
        return f"💡 {self.kind}{mark} · {sit} → {act}{because} · [[{self.name}]]{pulled}{tail}"

    # the tip is paid ONCE per session, so it sits OUTSIDE the budget — inside it, it cut the fix.
    _tip = f"\n   {CARD_TIP}" if self.first else ""

    whole = _compose(situation, action, False)
    if len(whole.encode("utf-8")) <= budget:
        return whole + _tip
    room = budget - len(_compose("", "", True).encode("utf-8"))
    sit_b, act_b = len(situation.encode("utf-8")), len(action.encode("utf-8"))
    sit_keep = max(MIN_SUMMARY_BYTES, room - act_b)                 # the situation yields first, to a floor
    situation = _cut_text(situation, sit_keep)
    if len(situation.encode("utf-8")) + act_b > room:                 # then the action
        action = _cut_text(action, max(MIN_SUMMARY_BYTES, room - len(situation.encode("utf-8"))))
    return _compose(situation, action, True) + _tip


Card._render_fact = _render_fact


MAX_CARD_LINKS = 2


def _expand(winner: str, kind_of: dict, rows_by_name: dict, ctx: set[str],
            idf: dict, n_rows: int, links_of: dict, strength: dict | None = None) -> tuple[str, ...]:
    """The winner's links, RESOLVED and ordered: the EXPAND stage."""
    # dangling ⇒ dropped; and only the rows it is HANDED (this project's) — `kind_of` spans every project,
    # so resolving against it let a card link to another project's page.
    resolved = [l for l in links_of.get(winner, ()) if l in kind_of and l in rows_by_name]
    def _relevance(name: str) -> float:
        row = rows_by_name.get(name, "")
        # the PROJECTS segment is metadata and may not earn relevance here either.
        overlap = ctx & _distinctive(_scorable_row(row))
        return _coverage(overlap, ctx, idf, n_rows) if overlap else 0.0
    from engram.links import strength_for
    st = strength or {}
    return tuple(sorted(resolved,
                        key=lambda n: (-strength_for(st, winner, n), -_relevance(n), n))[:MAX_CARD_LINKS])


def _row_matches_page(store: Store, name: str, summary: str) -> bool:
    """Does the index row still describe the page on disk?"""
    path = store.pages_dir / f"{name}.md"
    if not path.exists():
        return False
    if not summary:
        return True                       # nothing quoted, nothing to drift
    from engram.store import _lede
    body = path.read_text(encoding="utf-8").split("---", 2)[-1]
    kind = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("kind:"):
            kind = line.split(":", 1)[1].strip()
            break
    return _lede(body, kind=kind).strip()[:60] == summary.strip()[:60]


def _distinctive(text: str) -> set[str]:
    """The topical tokens of `text`: `router._tokens` (lowercase, >3 chars) minus stopwords."""
    return _tokens(text) - _STOPWORDS


def _coverage(overlap: set[str], ctx: set[str], idf: dict[str, float], n_rows: int) -> float:
    """How much of the context's INFORMATION this row covered — IDF mass, not token count."""
    unseen = math.log(n_rows) if n_rows > 1 else 0.0    # df=1 is the rarest a term can be
    mass = sum(idf.get(t, unseen) for t in ctx)
    if mass <= 0.0:                    # a corpus with one document has no opinion about rarity
        return len(overlap) / len(ctx)
    return sum(idf.get(t, unseen) for t in overlap) / mass


def _lede_of_row(row: str) -> str:
    """The human half of an index row: `- [[name]] · projects — summary` ⇒ `summary`."""
    _, sep, summary = row.partition(" — ")
    return summary.strip() if sep else row.strip()


def _projects_of_row(row: str) -> set[str]:
    """The `· a, b ·`-style project list of an index row."""
    match = re.match(r"^- \[\[[^\]]+\]\] · ([^—]*)—", row)
    if not match:
        return set()
    return {p.strip() for p in match.group(1).split(",") if p.strip()}


class Considered(NamedTuple):
    """ONE candidate as the ranker saw it: the components it was ranked on, recorded with every advise
    call.
    """

    name: str
    score: float
    home: float
    terms: int
    route: str


class Evidence:
    """WHAT THE RANKER SAW, collected as it ran and attached to the verdict at ONE site."""

    __slots__ = ("candidates", "rows", "excluded", "excluded_hit", "below", "scoped_out", "semantic", "matched")

    def __init__(self) -> None:
        self.candidates: list = []
        self.matched: dict = {}       # page -> the distinctive terms it matched (a card's `because`)
        self.rows = self.excluded = self.scoped_out = 0
        self.excluded_hit = False
        self.below = 0.0
        self.semantic: set = set()

    def top(self, n: int) -> tuple:
        out = []
        for score, home, name, _lede, terms in self.candidates[:n]:
            route = "semantic" if (name in self.semantic and not terms) else "lexical"
            out.append(Considered(name, float(score), float(home), int(terms), route))
        return tuple(out)

    def counts(self) -> dict:
        return {"rows": self.rows, "ranked": len(self.candidates), "excluded": self.excluded,
                "excluded_hit": self.excluded_hit, "below": round(self.below, 4),
                "scoped_out": self.scoped_out}


@dataclass(frozen=True)
class Verdict:
    """What the advisor decided — an OFFER or a NAMED silence."""

    card: Card | None
    reason: str = ""          # "" on an offer; one of the SILENCE_* slugs otherwise
    best_score: float = 0.0
    #: The full offer set when `advise(..., k>1)`. `card` stays the top one, so every existing
    #: caller is untouched. Ranking-only; `k=1` leaves this a 1-element list.
    cards: tuple = ()
    #: WHICH interpretation produced this offer, when it came through the context layer. A
    #: dispute is per-EDGE, so the caller that seals the offer needs the edge, not just the
    #: page. Empty on a fall-through offer: there is no edge yet, and nothing to dispute.
    via_interpretation: str = ""
    considered: tuple = ()
    #: the shape of the call: rows seen, rows ranked, how many the dedup excluded, the near-miss.
    counts: dict = field(default_factory=dict)

    #: WHICH pattern produced this offer, if one did. The caller seals it
    #: into the offer event's third slot, and that sealed event is the ONLY place a pattern's evidence
    #: accumulates — nothing is ever written back to the pattern file.
    via_pattern: str = ""
    #: the ASK of the interpretation that answered, on the context graph's observed route: the card's
    #: `because` ("it answered before: …"). Empty on every other route.
    via_ask: str = ""

    @property
    def offered(self) -> bool:
        return self.card is not None


_PATTERN_SCORE = 1.0


def _scope_applies(scope: "str | None", hosts: frozenset) -> bool:
    """Does a page's scope bring it into THIS call's scope? `box`: always, on this machine; `host:<name>`:
    when the call addresses that host; `project` or none: never — the projects list alone decides then.
    """
    from engram import store as _store
    if scope == _store.SCOPE_BOX:
        return True
    return bool(scope) and scope.startswith(_store.SCOPE_HOST_PREFIX) and scope[len(_store.SCOPE_HOST_PREFIX):] in hosts


def advise(store: Store, context: str, project: str | None = None,
            checkpoint: str = schema.PROMPT, exclude: set[str] | None = None,
            semantic: list[tuple[str, float]] | None = None, k: int = 1,
            raw_command: bool = False, hosts: frozenset = frozenset()) -> Verdict:
    """Decide, then ATTACH WHAT THE DECISION SAW."""
    ev = Evidence()
    verdict = _decide(store, context, project, checkpoint, exclude, semantic, k, raw_command, ev, hosts=hosts)
    verdict = replace(verdict, considered=ev.top(_TOP_CONSIDERED), counts=ev.counts())
    if verdict.card is not None:                       # the fact and the door, for what is OFFERED
        verdict = replace(verdict, card=_card_facts(store, verdict.card, ev, verdict.via_ask),
                          cards=tuple(_card_facts(store, c, ev, verdict.via_ask) for c in verdict.cards))
    return verdict


def _card_facts(store: Store, card: Card, ev: Evidence, via_ask: str) -> Card:
    """The card's FACT and DOOR, read for an offered card only."""
    try:
        from engram.store import _split_frontmatter
        # ONE read of the offered page, split by the store's own rule — not `parse_page`, which `_status` has already
        # called for this card: the advisor parses only the page it offers, once (`test_ask_is_index_bounded`).
        fm, body = _split_frontmatter((store.pages_dir / f"{card.name}.md").read_text(encoding="utf-8"))
        kind = fm.get("kind", "")
        t = schema.TYPES.get(kind)
        face: tuple = ()
        if t is not None and len(getattr(t, "card_face", ())) == 2:
            slots = schema.parse_slots(kind, body)
            pair = tuple((s, " ".join(str(slots.get(s) or "").split())) for s in t.card_face)
            if all(v for _s, v in pair):
                face = pair
        if via_ask:
            because = f"it answered before: '{_cut_text(' '.join(via_ask.split()), 90)}'"
        else:
            terms = sorted(ev.matched.get(card.name, ()))[:5]
            because = f"it matched: {', '.join(terms)}" if terms else ""
        return replace(card, kind=kind, face=face, because=because,
                       walk=(fm.get("session") or "")[:8], walk_date=fm.get("created", ""),
                       answered=int(store._cite_counts().get(card.name, 0)))
    except Exception as exc:                             # noqa: BLE001 — advisory: the card stays as it was
        from engram import logs as _logs
        _logs.swallowed("advise", f"reading the card facts of {card.name}", exc, advisory=True)
        return card


#: How many ranked candidates a verdict carries. The corpus question is *"was the right page rank
#: 2?"*, and five is past where that is ever true (`advise/replay.py` keeps the same number).
_TOP_CONSIDERED = 5


def _decide(store: Store, context: str, project: str | None = None,
            checkpoint: str = schema.PROMPT, exclude: set[str] | None = None,
            semantic: list[tuple[str, float]] | None = None, k: int = 1,
            raw_command: bool = False, ev: "Evidence | None" = None,
            consult_context: bool = True, hosts: frozenset = frozenset()) -> Verdict:
    """Return the single best card for `context`, or a NAMED silence."""
    # The advisor offers from the SEARCHED namespaces only — an episode is retrieved deliberately,
    # never offered mid-task, and offering one was a large part of why its precision was capped.
    ev = ev if ev is not None else Evidence()
    if not all(store.index_path_for(ns).exists() for ns in store.searched_namespaces()):
        return Verdict(None, SILENCE_NO_INDEX)

    if checkpoint not in CHECKPOINT_MINIMUMS:
        return Verdict(None, SILENCE_UNKNOWN_CHECKPOINT)
    allowed_kinds = eligible_kinds(checkpoint)
    if not project:
        return Verdict(None, SILENCE_NO_PROJECT)          # no scope, so no card

    if MUTED.mutes(context):
        return Verdict(None, SILENCE_LOW_INTENT)

    ctx = _distinctive(context)

    from engram import config
    from engram.advise import ledger as _ledger_mod
    _observed_score, _observed = (context_store.entry(store.root, context, checkpoint)
                                  if consult_context else (0.0, None))
    observed: list[str] = []
    if _observed:
        try:
            _off, _usd = _ledger_mod.edge_evidence(store)
            observed = context_store.rank_answers(_observed, _off, _usd,
                                                  config.load(store.root).context_dispute_threshold)
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("advise", "ranking observed answers by edge evidence", exc)
            observed = list(_observed.answers)      # evidence unreadable ⇒ original order, never fewer
    
    index_text = "\n".join(store.index_path_for(ns).read_text(encoding="utf-8")
                            for ns in store.searched_namespaces())
    rows = list(_index_rows(index_text))
    _scopes = store.scopes()
    home_rows = [(n, r) for n, r in rows if project in _projects_of_row(r) or _scope_applies(_scopes.get(n), hosts)]
    _home_by_name = dict(home_rows)

    # the pattern layer is told which pages may be offered in THIS call, by the filter above and no other.
    from engram import patterns as _patterns
    observed, _via_pattern = _patterns.consult(store.root, context, observed, project or "",
                                               raw_command=raw_command, in_scope=_home_by_name.__contains__)
    if observed and not _observed_score:
        _observed_score = _PATTERN_SCORE

    if not ctx and not observed:
        return Verdict(None, SILENCE_CONTEXT_TOO_SHORT)

    exclude = exclude or set()
    scoped_out: list[str] = []      # rows stage 1 removed — needed only if we end up silent
    ranked: list[tuple[float, int, str, str, int]] = []
    best_below = 0.0        # the near-miss: highest score that did NOT clear the floor
    excluded_hit = False    # did the dedup remove something that had actually matched?

    _keyrows: dict[str, str] = {}
    try:
        _kt = "\n".join(store.keys_index_path_for(ns).read_text(encoding="utf-8")
                        for ns in store.searched_namespaces()
                        if store.keys_index_path_for(ns).exists())
        _keyrows = dict(_index_rows(_kt)) if _kt else {}
    except Exception as exc:
        # Advisory: keys may never break recall. But RECORDED — this exact shape (swallow, carry on)
        # is how the advisor ran broken for a whole window with every surface reading healthy.
        from engram import logs as _logs
        _logs.swallowed("advise", "reading the retrieval-keys index", exc)
        _keyrows = {}
    from engram import keys as _keys
    _keyphrases: dict[str, list[set[str]]] = {n: _keys.parse_keys_row(r) for n, r in _keyrows.items()}

    def _kstrength(name: str) -> float:
        """0.0-1.0 — the best remembered phrase for this page, against THIS query. For RANKING."""
        return _keys.phrase_strength(ctx, _keyphrases.get(name, ()))

    def _kevidence(name: str) -> bool:
        """Is the phrase match EVIDENCE rather than a one-word coincidence? For GATING."""
        if raw_command:
            return _keys.command_evidence(ctx, _keyphrases.get(name, ()))
        return _keys.phrase_evidence(ctx, _keyphrases.get(name, ()))

    idf = _idf(rows)

    _key_hit = any(_kevidence(n) for n in _keyphrases) if _keyphrases else False
    if (len(ctx) < CHECKPOINT_MINIMUMS[checkpoint]
            and not any(idf.get(tok, 0.0) >= DISTINCTIVE_IDF for tok in ctx)
            and not _key_hit
            and not observed):
        return Verdict(None, SILENCE_CONTEXT_TOO_SHORT)
    _forbidden = set(schema.never_surfaced())
    kind_of: dict[str, str] = {}
    _links_of: dict[str, tuple] = {}
    try:
        for ns in store.searched_namespaces():
            mp = store.meta_index_path_for(ns)
            if not mp.exists():
                raise FileNotFoundError(mp)
            for nm, meta in _index_rows(mp.read_text(encoding="utf-8")):
                parts = [x.strip() for x in meta.split("·")][1:]
                kind_of[nm] = parts[0] if parts else ""
                _links_of[nm] = tuple(x for x in (parts[2].split(",") if len(parts) > 2 else []) if x)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("advise", "reading the meta index (falling back to the slow full-page read)", exc)
        # A store predating the meta index still works — it pays the old price rather than silently
        # losing the kind filter, which is a SAFETY gate (`never_surfaced`).
        _pages = store.pages()
        kind_of = {p.name: (p.kind or "") for p in _pages}
        _links_of = {p.name: tuple(p.links) for p in _pages}

    _status_cache: dict = {}

    def _status(name: str) -> str:
        if name not in _status_cache:
            _status_cache.update(store.status_for({name}) or {name: "provisional"})
        return _status_cache.get(name, "provisional")
    _strength_cache: dict = {}

    def _strength() -> dict:
        if not _strength_cache:
            from engram.links import observed_strength
            _strength_cache.update(observed_strength(store) or {(None, None): 0})
        return _strength_cache
    if observed:
        _rows_by_name = _home_by_name
        for _hit in observed:
            if _hit in exclude or _hit not in _rows_by_name:
                continue
            if kind_of.get(_hit) in _forbidden or kind_of.get(_hit) not in allowed_kinds:
                continue
            _row = _rows_by_name[_hit]
            return Verdict(
                Card(name=_hit, summary=_lede_of_row(_row), score=_observed_score,
                     status=_status(_hit),
                     links=_expand(_hit, kind_of, _rows_by_name, ctx, idf, len(rows),
                                   _links_of, _strength())),
                best_score=_observed_score, via_interpretation=(_observed.hash if _observed else ""),
                via_pattern=_via_pattern, via_ask=(getattr(_observed, "ask", "") or "") if _observed else "")

    for name, row in home_rows:
        if kind_of.get(name) in _forbidden:
            continue
        if kind_of.get(name) not in allowed_kinds:
            scoped_out.append(row)      # kept only to EXPLAIN a silence — see the resolution below
            continue
        overlap = ctx & (_distinctive(_scorable_row(row))
                         | _distinctive(_scorable_row(_keyrows.get(name, ""))))
        if not overlap:
            continue
        score = _coverage(overlap, ctx, idf, len(rows))
        if name in exclude:
            excluded_hit = excluded_hit or score >= RELEVANCE_FLOOR
            ev.excluded += 1
            continue
        if score < RELEVANCE_FLOOR and not (raw_command and _kevidence(name)):
            best_below = max(best_below, score)
            continue
        home = 0
        home = (2.0 * _kstrength(name)) + home
        ev.matched[name] = overlap               # what a card says it fired on
        ranked.append((score, home, name, _lede_of_row(row), len(overlap)))

    if semantic and SEMANTIC_MAY_OFFER:
        lexical_names = {r[2] for r in ranked}
        by_name = _home_by_name
        for page, sim in semantic:
            if page in exclude or page in lexical_names or page not in by_name:
                continue
            row = by_name[page]
            # Scored on its SIMILARITY, and marked as semantic by carrying 0 matched terms — the
            # lexical gates below are keyed on token evidence this route does not have, so it needs
            # its own bar (see `_semantic_ok`), never theirs by accident.
            ranked.append((sim, 0, page, _lede_of_row(row), 0))

    ev.candidates = ranked
    ev.rows, ev.excluded_hit, ev.below = len(rows), excluded_hit, best_below
    ev.scoped_out = len(scoped_out)
    ev.semantic = {p for p, _ in (semantic or ())}

    if not ranked:
        if excluded_hit:
            return Verdict(None, SILENCE_ALL_EXCLUDED)
        if best_below > 0.0:
            return Verdict(None, SILENCE_BELOW_FLOOR, best_below)
        if any(ctx & _distinctive(row) for row in scoped_out):
            return Verdict(None, SILENCE_OUT_OF_SCOPE)
        return Verdict(None, SILENCE_NO_CANDIDATE)

    if semantic:
        sim = {page: s for page, s in semantic}
        if any(r[2] in sim for r in ranked):
            ranked.sort(key=lambda r: (sim.get(r[2], -1.0), r[0], r[1], r[2]), reverse=True)
        else:
            ranked.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
    else:
        ranked.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)

    if raw_command:
        ranked.sort(key=lambda r: (_kevidence(r[2]), r[0], r[1], r[2]), reverse=True)
    score, _home, name, summary, n_terms = ranked[0]
    semantic_names = {p for p, _ in (semantic or [])}

    if name in semantic_names and n_terms == 0:
        return (Verdict(Card(name=name, summary=summary, score=score,
                             status=_status(name),
                             links=_expand(name, kind_of, _home_by_name, ctx, idf, len(rows), _links_of, _strength())),
                        best_score=score)
                if _semantic_ok(score, ranked) else Verdict(None, SILENCE_NOT_TOPICAL, score))

    if raw_command and not _kevidence(name):
        return Verdict(None, SILENCE_NOT_TOPICAL, score)

    if not _is_topical(name, ctx, n_terms) and not _kevidence(name):
        return Verdict(None, SILENCE_NOT_TOPICAL, score)

    if ((k == 1 or score < MULTI_OFFER_FLOOR) and len(ranked) > 1
            and (ranked[1][0], ranked[1][1]) >= (score, ranked[0][1])
            and not (raw_command and _kevidence(name) and not _kevidence(ranked[1][2]))):
        return Verdict(None, SILENCE_TIED, score)

    if not _row_matches_page(store, name, summary):
        return Verdict(None, SILENCE_ROW_DRIFTED, score)

    if k > 1:
        top = ranked[0][0]
        picked = []
        for sc, _h, nm, summ, nt in ranked[:k]:
            if sc < top * TIE_MARGIN:
                break
            if not _is_topical(nm, ctx, nt) and not _kevidence(nm):
                continue
            picked.append(Card(name=nm, summary=summ, score=sc,
                               status=_status(nm),
                               links=_expand(nm, kind_of, _home_by_name, ctx, idf, len(rows),
                                             _links_of, _strength())))
        if not picked:
            return Verdict(None, SILENCE_NOT_TOPICAL, score)
        return Verdict(picked[0], best_score=score, cards=tuple(picked))

    return Verdict(Card(name=name, summary=summary, score=score,
                        links=_expand(name, kind_of, _home_by_name, ctx, idf, len(rows), _links_of, _strength()),
                        status=_status(name)), best_score=score)


SEMANTIC_MAY_OFFER = False


def _semantic_ok(score: float, ranked: list) -> bool:
    """Is a SEMANTIC winner distinctive enough to offer?"""
    if not SEMANTIC_MAY_OFFER:
        return False
    return not (len(ranked) > 1 and ranked[1][0] >= score)


BREADTH_TERMS = 3


def _is_topical(name: str, ctx: set[str], n_terms: int) -> bool:
    """Is this page ABOUT the query, or does it merely mention its words?"""
    return bool(_matched_terms(name, ctx)) or n_terms >= BREADTH_TERMS


def _matched_terms(name: str, ctx: set[str]) -> set[str]:
    """The query tokens that appear in the page's NAME — its claim about what it is for."""
    return ctx & _distinctive(name.replace("-", " "))
