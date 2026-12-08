"""THE SCHEMA — the ONE definition every other surface derives from."""
from __future__ import annotations

from dataclasses import dataclass, field

#: Bumped PER TYPE when its slots change. A page written under v1 stays readable when v2 lands — the
#: version travels with the page, so a reader never has to guess which shape it is.
DEFAULT_VERSION = 1


@dataclass(frozen=True)
class Slot:
    """One field an author must think about. Everything NOT a slot is machine-filled."""

    name: str
    help: str
    required: bool = True
    allowed: tuple[str, ...] = ()
    required_when: tuple[str, str] | None = None
    links_to: str = ""


@dataclass(frozen=True)
class Type:
    """One engram type: its judgement slots, where it surfaces, and how it is filed."""

    kind: str
    namespace: str
    actr: str                              # ACT-R store: declarative | procedural | episodic | prospective
    purpose: str
    slots: tuple[Slot, ...] = ()
    #: Checkpoints the advisor may surface this type at. **EMPTY MEANS NEVER** — and that is a
    #: load-bearing declaration, not an omission: it is what makes "a secret is never auto-surfaced" a
    #: testable property rather than a promise.
    surfaces_at: tuple[str, ...] = ()
    requires_session: bool = False
    context_slot: str = ""
    #: For a LEGACY kind: the canonical kind that replaces it (migration phase 5). Declared
    #: as DATA because the migration must derive from it — the supersession used to live only in the
    #: `purpose` prose, which means a script would have had to parse English to find it.
    succeeded_by: str = ""
    card_slot: str = ""
    lede_slot: str = ""
    #: the two slots a CARD shows: the situation, then what to do.
    #: Read only for the cards actually offered. Empty: the card falls back to the index lede.
    card_face: tuple = ()
    #: Can an author create one? `False` for DERIVED types — forbids hand-authoring
    #: a derived view, so `save` must refuse rather than let one be written by hand.
    authorable: bool = True
    stored: bool = True
    searchable: bool = True
    #: Kept only so 1,033 existing pages still parse. Migration is deliberately deferred:
    #: converting a corpus to a schema whose value is unmeasured is work we might have to undo.
    legacy: bool = False
    version: int = DEFAULT_VERSION
    notes: str = ""
    authoring: str = ""

    @property
    def slot_names(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.slots)

    @property
    def required_slots(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.slots if s.required)

    @property
    def key_slot(self) -> str | None:
        """The slot the page NAME is slugged from — always the first. It is also the RECALL KEY, which is why
        slot ORDER is part of the schema rather than cosmetic.
        """
        return self.slots[0].name if self.slots else None


# ── CHECKPOINTS ───────────────────────────────────────────────────────────────────────────────────
#: The moments the advisor can fire.
PROMPT = "UserPromptSubmit"
PRE_BASH = "PreToolUse[Bash]"
PRE_EDIT = "PreToolUse[Edit|Write]"
PRE_READ = "PreToolUse[Read]"
SESSION_START = "SessionStart"
POST_FAIL = "PostToolUse[failure]"

CHECKPOINTS: tuple[str, ...] = (PROMPT, PRE_BASH, PRE_EDIT, PRE_READ, SESSION_START, POST_FAIL)

WRITER_OPERATOR = "operator"       # a human or agent, through a door they chose to open
WRITER_PRODUCER = "producer"       # engram itself: digest, frames, distiller, miner, arc, wiki
WRITERS: tuple[str, ...] = (WRITER_OPERATOR, WRITER_PRODUCER)

UNPRODUCED: dict[str, str] = {
    SESSION_START: "ENG-128 — the advisor is never invoked at session start: that hook runs "  # canary-ok: an exemption must name its finding
                   "`session-open`/`session-catchup`/`work-auto`, none of which is `advise`, and "
                   "`core.eligible_kinds()` has exactly one caller (the advise scoring path). So "
                   "`arc` and `session-brief` declare a moment nothing evaluates. Which surface owns "
                   "that moment is the open decision — the session digest may well be the right "
                   "renderer and the declaration merely misplaced.",
}


# ── THE TYPES ─────────────────────────────────────────────────────────────────────────────────────
_TYPES: tuple[Type, ...] = (
    Type(
        kind="command", card_face=("intent", "run"), namespace="procedures", actr="procedural",
        context_slot="intent",   # the question side
        purpose="the thing you run",
        slots=(Slot("intent", "what you are trying to do — the recall key"),
               Slot("run", "the literal command"),
               Slot("caveat", "the thing that bites", required=False)),
        surfaces_at=(PRE_BASH, PROMPT, POST_FAIL),
        authoring=(
            'Write `intent` in the words you would type BEFORE you knew the command — the goal, not the t'
            "ool ('strip audio from a video', not 'ffmpeg -an'). You cannot search for the flag you are t"
            'rying to find. `run` is the exact line, copy-pasteable, no placeholders you would have to gu'
            'ess. `caveat` is what bites you the SECOND time.'),
        notes="Self-confirming: if PostToolUse observes this command exit 0, the page flips "
              "provisional→confirmed and inferred→traced with no LLM and no human. `run` is "
              "exact-matchable so the advisor can fire on 'about to run something like this' — a "
              "stronger trigger than any keyword overlap measured.",
    ),
    Type(
        kind="gotcha", card_face=("trap", "fix"), namespace="knowledge", actr="declarative",
        context_slot="tell",   # the question side
        purpose="the trap that looks fine",
        slots=(Slot("trap", "what looks fine but is not"),
               Slot("tell", "how you recognise it in the moment — the recall key"),
               Slot("fix", "what to do instead"),
               Slot("evidence", "the measurement or incident", required=False)),
        surfaces_at=(PRE_BASH, PRE_EDIT, PRE_READ, PROMPT, POST_FAIL),
        authoring=(
            'Write `trap` as the thing you were ABOUT TO DO, phrased by someone about to do it — a gotcha'
            ' is reached by the ACTION that triggers it, never by the damage it caused. `tell` is what yo'
            'u would actually observe, verbatim, including the misleading part. `evidence` is what proves'
            ' it happened here: a measurement, a commit, a date. No evidence means you are guessing.'
            ' \U0001f6a8 WHEN A FIX EARNS A PAGE AT ALL: only when its SHAPE can recur. A defect '
            'that could only ever happen once is git history, not an engram - and a page per bug '
            'makes recall WORSE, which is the failure a 2,000-defect lint backlog already '
            'demonstrates. Save the CLASS, never the instance. \U0001f501 WHICH KIND is decided by '
            'HOW YOU WOULD FIND IT, not by what happened: if you would find it by pasting the '
            'error it is a `fix`; if you would need it BEFORE making the mistake it is a `gotcha`. '
            '\u26d4 Point at the commit, never restate it - the engram POINTS, so the ledger and '
            'the diff stay the one home.'),
        notes="Best-measured type in the store at 2.79 uses/page. Auto-links at save time to any "
              "`command` surfaced or run this session — deterministic, free, no judgement slot.",
    ),
    Type(
        requires_session=True,
        kind="memory", card_face=("remember", "apply"), namespace="knowledge", actr="declarative",
        context_slot="remember",
        purpose="a durable, non-obvious fact worth keeping — and the session it came from",
        slots=(Slot("remember", "the fact, in ONE paragraph, stated so it is usable next time "
                                "without re-reading the session. Imperative when it is a rule "
                                "('stage explicit paths, never git add -A'); a plain statement when it "
                                "is a fact. The recall key"),
               Slot("why", "why it is DURABLE — ideally the incident or measurement that earned it. "
                           "A memory with no why is a preference, and a preference nobody can argue "
                           "with is dogma"),
               Slot("apply", "how to use it next time: the moment it binds, and what to do then")),
        surfaces_at=(PROMPT,), card_slot="remember",
        authoring=(
            'A `memory` is ONE durable, non-obvious fact — the kind of thing you would otherwise write into '
            'an assistant memory file. \U0001f511 It carries the SESSION that produced it (machine-filled, '
            'enforced), which is what makes it a handle: from it, that session\'s frames, threads and '
            'small engrams are one step away. \U0001f501 WHICH KIND: if you would need it BEFORE making a '
            'mistake it is a `gotcha`; if you would find it by pasting an error it is a `fix`; if it is '
            'an answer to a question about the environment it is `infra`; if it is what was SETTLED and '
            'what re-opens it, `decision`. A `memory` is what none of those hold — how to work here, and '
            'why. \u26d4 Never what the repo already records (code, git history, CLAUDE.md); point at it '
            'instead. \u26d4 One fact per page: a memory that needs an index of its own is several.'),
        notes="Distinct from `gotcha`/`decision`/`infra` by ONE property those lack: the session "
              "handle. If `ask --session` is never followed from a memory over a month, that property is "
              "decoration and the kind should be folded back.",
    ),
    Type(
        requires_session=True,
        kind="decision", card_face=("question", "verdict"), namespace="knowledge", actr="declarative",
        purpose="what was SETTLED, so it is not re-litigated — and REFUSALS above all",
        slots=(Slot("question", "the phrasings someone would ACTUALLY ASK, separated by ` | `. "
                                "🔑 THE ONES THAT MATTER ARE WHAT A SESSION TYPES WHILE IT IS ABOUT "
                                "TO MAKE THE MISTAKE — an INTENT ('wire Edit into the matcher', "
                                "'turn the LLM lane back on'), never a retrospective ('what did we "
                                "decide about Edit'). Nobody asks about history on their way to "
                                "repeating it. Write 4-6, mostly intents. "
                                "The recall key, and the one thing a derivation cannot produce."),
               Slot("verdict", "what was settled, in one line"),
               Slot("reverses_when", "what would make this wrong — the condition that re-opens it"),
               Slot("ledger_ref", "where the full reasoning lives (file#anchor, URL, commit sha)",
                    required=False)),
        surfaces_at=(PRE_BASH, PRE_EDIT), card_slot="verdict", context_slot="question",
        authoring=(
            "Write `question` as what a session TYPES WHILE ABOUT TO MAKE THE MISTAKE — an intent ('wire "
            "Edit into the matcher'), never a retrospective ('what did we decide about Edit'). Nobody ask"
            's about history on their way to repeating it, so a retrospective phrasing defeats the kind s'
            'ilently. `verdict` should REFUSE something where a refusal is what was settled — the decisio'
            "ns worth recording have the shape 'the obvious move is wrong, and here is why'. `reverses_wh"
            'en` is mandatory: a decision with no reversal condition is dogma. Point at the reasoning, ne'
            'ver restate it — `ledger_ref` keeps the ledger the one home. '
            '🔤 VARY THE VOCABULARY across the phrasings; do not restate one wording. Say folder in one '
            'and directory in another, tick and lane, credential and secret. Measured 2026-08-16: 5 of 7 '
            'paraphrases recalled the right decision and BOTH misses were synonym drift, not shape — you '
            'write the word you happen to use, the reader uses the other one.'),
        notes="AUTHORED, never derived, and that IS the mechanism. A derivation can only reuse the "
              "words the source happens to contain, and a correct "
              "page can share 0 of 6 tokens with the question that needs it. So `question` is REQUIRED "
              "and holds the phrasings the author would search with — and writing one seeds its own "
              "context edges, instead of waiting for a first lucky hit. "
              "Earned 2026-08-15: a design that had been measured and REFUSED (precision 0.19) was "
              "re-proposed by the same author two weeks later, because the refusal lived in a "
              "5,700-line markdown ledger that recall cannot reach. A decision that is not an engram "
              "cannot stop you making it twice. "
              "`ledger_ref` is OPTIONAL on purpose: some workflows keep a decision log, and most "
              "users' will not — requiring it would make the kind unusable outside this repo. "
              "The engram POINTS; it never restates the reasoning, so the ledger stays the one home.",
    ),
    Type(
        kind="deferred", card_face=("not_done", "tripwire"), namespace="knowledge", actr="declarative",
        purpose="what we knowingly did NOT build, and the condition that makes it urgent",
        slots=(Slot("question", "the phrasings someone would ACTUALLY ASK on their way to this "
                                "subsystem — an INTENT ('wire the git-history bootstrapper', 'add "
                                "live-store encryption'), never a retrospective ('what did we defer "
                                "about bootstrap'). Nobody asks about history on their way to "
                                "rebuilding it. Write 4-6, mostly intents, and VARY THE VOCABULARY. "
                                "The recall key, and the one thing a derivation cannot produce."),
               Slot("not_done", "what was left unbuilt, in one line — the ABSENCE itself"),
               Slot("safe_because", "why the absence is acceptable TODAY. If you cannot say this, "
                                    "it is not a deferral — it is an open bug, and it belongs in "
                                    "the ledger instead."),
               Slot("tripwire", "REQUIRED: the condition that flips this to MUST-DO. 🚨 Not "
                                "*'deferred'* but *'deferred until X'* — the condition is what makes "
                                "it surface at the RIGHT MOMENT instead of nagging at every session "
                                "start, which is the difference between a registry and a backlog. "
                                "A deferral with no tripwire is just a forgotten bug."),
               Slot("decision_ref", "the `decision` engram behind this absence — WHY it was "
                                    "acceptable to skip. A tripwire without its reasoning fires and "
                                    "leaves the reader with a condition and no argument. Name the "
                                    "page; brackets optional, several allowed comma-separated.",
                    required=False, links_to="decision"),
               Slot("ledger_ref", "where the full entry lives (`DEFERRED-nn`, file#anchor, URL)",
                    required=False)),
        surfaces_at=(PRE_EDIT,), context_slot="question", card_slot="tripwire",
        lede_slot="not_done",   # the card asks *does this trip?*; the index says WHAT.
        requires_session=True,
        authoring=(
            "Write `question` as what a session TYPES ON ITS WAY INTO this subsystem — an intent, never a "
            "retrospective; a page nobody can phrase their way to is unreachable however true it is. "
            "`safe_because` is the honesty check: if you cannot say why the absence is acceptable TODAY, you "
            "are not deferring, you are ignoring a bug — file it in the ledger instead. `tripwire` is "
            "mandatory and it is the whole object: name the CONDITION that makes this urgent, not a date and "
            "not 'when we have time'. Point at the reasoning with `decision_ref` rather than restating it. "
            "\U0001f524 VARY THE VOCABULARY across the phrasings — say folder in one and directory in another; "
            "measured 2026-08-16 on the sibling kind, both recall misses were synonym drift, not shape."),
        notes="The TWIN of `decision`, and the asymmetry is the design: a decision records a PRESENCE "
              "(*we chose X*) and reverses when it becomes wrong; a deferral records an ABSENCE "
              "(*we knowingly did not do Y*) and trips when it becomes urgent. Those are not the same "
              "sentence, which is why `reverses_when` could not simply be reused. "
              "🔑 It is its OWN KIND rather than a field on the `arc` because the "
              "field version measured **0 uses in 16 arcs**: the arc has ONE `next` and ONE `priority`, and "
              "`priority` conflated an axis (`high|low`) with a state (`deferred`), so a deferral "
              "competed with the session's real next step and lost every time. It also has a "
              "different LIFECYCLE — a deferral can stay true for months and be nobody's next "
              "step, so a standing omission inside an append-only session record would have to be "
              "re-written into every later arc, which is two homes for one fact. "
              "⚖️ `arc.priority='deferred'` is NOT retired by this (it is the field whose content "
              "exists nowhere else); it goes only if deferrals are WRITTEN and then never READ for a month.",
    ),
    Type(
        kind="fix", card_face=("symptom", "fix"), namespace="knowledge", actr="declarative",
        context_slot="symptom",   # the question side
        purpose="what resolved it",
        slots=(Slot("symptom", "what you OBSERVE — the error text, as it presents. The recall key."),
               Slot("cause", "the root, not the location"),
               Slot("fix", "what resolved it")),
        surfaces_at=(PROMPT, POST_FAIL), card_slot="symptom",
        authoring=(
            'Write `symptom` as the error EXACTLY AS IT PRESENTS — paste it, do not summarise it. You sea'
            "rch with what you can see, not with what you understood afterwards: 'AF_UNIX path too long' "
            "is recallable, 'socket path length constraint violation' is what you write once you already "
            'know, and nobody types it. `cause` is the root, not the file it threw in.'
            ' \U0001f6a8 WHEN A FIX EARNS A PAGE AT ALL: only when its SHAPE can recur. A defect '
            'that could only ever happen once is git history, not an engram - and a page per bug '
            'makes recall WORSE, which is the failure a 2,000-defect lint backlog already '
            'demonstrates. Save the CLASS, never the instance. \U0001f501 WHICH KIND is decided by '
            'HOW YOU WOULD FIND IT, not by what happened: if you would find it by pasting the '
            'error it is a `fix`; if you would need it BEFORE making the mistake it is a `gotcha`. '
            '\u26d4 Point at the commit, never restate it - the engram POINTS, so the ledger and '
            'the diff stay the one home.'),
        notes="Slot ORDER enforces the discipline: symptom before cause, in the order you met them. "
              "'AF_UNIX path too long' is recallable; 'socket path length constraint violation' is "
              "what you write once you already know, and nobody searches for it. `commits:` is "
              "auto-captured and VERIFIABLE — a reverted sha decays the page on evidence.",
    ),
    Type(
        kind="infra", card_face=("ask", "answer"), namespace="knowledge", actr="declarative",
        context_slot="ask",   # the question side
        purpose="the answer you need to know",
        slots=(Slot("ask", "the question as asked — the recall key"),
               Slot("answer", "the literal value"),
               # how this answer CHECKS ITSELF. Optional because not every answer is
               # machine-checkable, but declared as a SLOT so the CLI flag, the MCP inputSchema and
               # the lint rule all derive from one definition rather than growing a bespoke flag.
               Slot("probe", "how to verify it: `port:<host>:<n>` · `host:<name>` · `path:</abs>` "
                             "(comma-separated); the daemon runs these and seals `observed`",
                    required=False)),
        surfaces_at=(PRE_BASH, PROMPT, POST_FAIL), card_slot="answer",
        authoring=(
            "Write `ask` as the question in the form you would type it at 2am ('what is the box IP'). The"
            ' `answer` IS the card — it must be complete enough that the page never has to be opened. `pr'
            'obe` is the command that RE-VERIFIES it, because infra facts rot silently and a stale answer'
            ' passes every check a missing one fails.'),
        notes="An ATOM, not a page: the card IS the answer, so there is nothing to open. Boundary — "
              "if the answer is something you RUN it is a `command`; if it is something you NEED TO "
              "KNOW it is `infra`. Self-verifying where the answer is probe-able (port open, host "
              "resolves, path exists), so `verified` becomes a check that ran.",
    ),
    Type(
        kind="secret", namespace="secrets", actr="declarative",
        purpose="a credential, encrypted at rest",
        slots=(Slot("id", "short handle, e.g. vps2-sudo"),
               Slot("ask", "the question as asked"),
               Slot("value", "the secret itself — ENCRYPTED, never indexed")),
        surfaces_at=(),                    # ← NEVER. The empty tuple is the security property.
        searchable=False,                  # ← and NEVER rankable. split these two questions.
        authoring=(
            'Never auto-surfaced — `surfaces_at` is empty by design, and that is a tested property, not a'
            ' promise. `value` is sealed at the write path (`secrets_at_rest.seal`) before any by'
            'te is rendered, so every entrypoint inherits it. Keep `id` and `ask` free of the credential '
            'itself: they are NOT sealed, and a secret pasted into its own label is on disk in plaintext.'
            '\n\n'
            '🚨 THIS PAGE WILL BE UNREACHABLE BY `engram ask`, FOREVER. `secrets` is in '
            '`store.UNSEARCHED` and `searchable=False` — both layers agree, deliberately: a credential '
            'must not be one autosearch away from a transcript. The consequence is that NOTHING you '
            'write here can ever be recalled by asking a question. Read it back only with '
            '`engram secret-reveal <id>`, which needs the id you are choosing right now.\n'
            '🔑 SO GIVE IT A POINTER, or it is lost. Write a searchable `infra` page holding the '
            'LOCATION and the reveal command — never the value. Measured 2026-08-21: this exact page '
            'existed for ten days holding a live DigitalOcean token, and a session that needed it '
            'searched, found nothing, and went hunting through dead credential files instead. The '
            'boundary worked; the findability did not.'),
        notes="Namespace `secrets` is NOT searched. Excluded from every SEARCHED index, the digest, "
              "the OKF export and the public export. ⚠️ Known limitation: the value IS written "
              "verbatim into `index-secrets.md` — not a recall leak (that namespace is UNSEARCHED), "
              "but it is on disk in plaintext there. "
              "Its own key, never the backup key — vault.py's master "
              "key is shared to the backup destination. An `infra` atom is the safe pointer: knowing "
              "a credential EXISTS is not a leak, the value is.",
    ),
    Type(
        kind="wiki", namespace="knowledge", actr="declarative",
        purpose="synthesised prose linking the atoms beneath it",
        authorable=False,
        surfaces_at=(),                    # never injected; `ask` may still return it deliberately
        notes="LARGE by design, because it is read deliberately and never enters a hook. Derived, so "
              "the daemon may rebuild, decay or drop it without loss. The atoms "
              "are the truth.",
    ),
    Type(
        requires_session=True,
        kind="arc", namespace="knowledge", actr="declarative",
        purpose="where this session got to — the frame the NEXT session starts from",
        slots=(Slot("did", "what this session was ACTUALLY about, in one or two sentences — the "
                           "project-level arc, never a list of edits. The trace already proves what "
                           "was touched; it proves no REASON, which is why this is authored."),
               Slot("next", "the one thing the next session should do first, and why. 🔑 You are "
                            "writing INSTRUCTIONS TO YOURSELF: say what a reader with no memory of "
                            "this session needs in order to act, not what happened. "
                            "🚨 LEAD WITH THE BLOCKER. If the obvious next step is blocked by "
                            "something this session found, the blocker IS the next step — say so in "
                            "the first sentence. Measured 2026-08-17: an arc said 'build the arc "
                            "writer' when the writer's output would have been unfindable; the reader "
                            "avoided the wrong move only by following a pointer to the RFP. Build "
                            "order is worthless if step one cannot land. "
                            "\U0001f6a8 WRITE THE BLOCKER AS THE ACTION IT BLOCKS, never as an "
                            "explanation of what is broken. Measured 2026-08-20: an arc opened with "
                            "180 characters of diagnosis \u2014 *'BLOCKER: capture has still NEVER "
                            "run live \u2014 the deployed hooks load at process start, so no session "
                            "on this box has produced a `fidelity: live` page (all 158 are "
                            "full/prose-only)'* \u2014 before the first verb a reader could act on. "
                            "The reader can always PULL the diagnosis; the instruction exists nowhere "
                            "else, so it gets the first position. Write "
                            "*'FIRST: <the command> \u2014 <why nothing else lands until it works>'*. "
                            "\u26d4 NAME WHAT NOT TO RE-DO. The one thing a reader cannot derive from "
                            "the repo is the wrong turn you already took: *'do NOT re-litigate X \u2014 "
                            "I concluded it twice from <the flawed measurement>'* is worth more than "
                            "any step you could list, because everything else is recoverable and that "
                            "is not. "
                            "\u26d4 THE DEAD ENDS GO IN `avoid`, NOT HERE. This slot is ONE "
                            "blocker; a prohibition packed into it competes with the action for the "
                            "reader's first line. Name them in `avoid` and keep this a single "
                            "instruction. "
                            "\U0001f4cf If `next` is longer than `did` you are SUMMARISING, and "
                            "`did`'s own rule applies \u2014 it has become a small discussion page. "
                            "Measured 2026-08-20: 831 chars against 354."),
               Slot("priority", "`high`, `low` or `deferred` — one of exactly those three (`unjudged` "
                                "is a MACHINE state for an arc nobody has authored; no authoring door "
                                "offers it, and everything that sorts filters unauthored arcs first). "
                                "It sorts "
                                "the AGGREGATE across sessions in the superarc, which is where a "
                                "five-sessions-ago `deferred` becomes findable. ⚠️ If nearly "
                                "everything is `high` the field is dead — the tell is `high` above "
                                "about a third of open items, and the superarc SAYS SO rather than "
                                "sorting by them.",
                    allowed=("high", "low", "deferred", "unjudged")),
               Slot("priority_source", "`stated` when the USER said it ('let us defer this', 'this is "
                                       "highest priority'), `inferred` when it is your own reading. "
                                       "🔑 This is a PROVENANCE claim, not a formality: a stated "
                                       "priority OUTRANKS your judgement and may never be silently "
                                       "downgraded. And for a user who marks nothing, inference is "
                                       "the whole value — so it must be honest about being inference. "
                                       "Same rule as `source_authority`: generating is fine, "
                                       "mislabelling is not.",
                    allowed=("stated", "inferred")),
               Slot("tripwire", "REQUIRED when priority is `deferred`: the condition that flips it to "
                                "MUST-DO. A deferral with no tripwire is just a task that never "
                                "happens — the same shape as a decision with no reversal condition. "
                                "A deferral registry is *a tripwire registry*. "
                                "🚨 Not *'deferred'* but *'deferred until X'* — the condition is what "
                                "makes it surface at the RIGHT MOMENT instead of nagging at every "
                                "session start, which is the difference between a registry and a "
                                "backlog. It is the only field whose content exists nowhere else: a "
                                "deferral is an ABSENCE, and absences leave no commit, no page, no "
                                "test and no ledger row.",
                    required=False, required_when=("priority", "deferred")),
               Slot("avoid", "the DEAD ENDS — what the next session must NOT re-do, separated by "
                             "` | `, at most three. 🔑 This is the highest-value line on the card "
                             "and the only one that competes with nothing: a handout, a ledger and "
                             "a spec all describe what WAS decided; none of them records what was "
                             "tried and killed. Measured across two session-start reviews: *\"a "
                             "rejected-paths list… is the one thing that stops a fresh session from "
                             "spending an hour re-deriving a dead end.\"* ⚖️ Write the REASON with "
                             "it — *'do NOT re-measure the corpus: it is post-migration and the "
                             "numbers are meaningless'* — because a prohibition without its ground "
                             "is one the next session will overturn the moment it seems "
                             "inconvenient. 📏 Bounded: twelve dead ends is a backlog, not a "
                             "handover.",
                    required=False),
               Slot("also", "what ELSE this session leaves owed, separated by ` | ` — at most "
                            "three. 🔑 `next` is the ONE blocker; these are the items that would "
                            "otherwise be lost, because the superarc derives *what is owed* from "
                            "arcs' `next` fields and a session can contribute only one. ⛔ NOT a "
                            "deferral: a deferral asserts *we knowingly did not do this, and here is "
                            "the TRIPWIRE that makes it must-do*. These have no tripwire — they are "
                            "simply still owed, and filing them as deferrals makes that registry "
                            "unreadable. 📏 Bounded on purpose: a long session must hand over a "
                            "handover, not a backlog.",
                    required=False),
               Slot("closes", "ids of previous arcs' `next` items this session finished, comma-"
                              "separated. You PROPOSE closure and a deterministic gate may only veto "
                              "it — nothing else can know a promise was kept.",
                    required=False, links_to="arc")),
        authorable=True, stored=True,
        authoring=(
            "Write `did` as what the session was ABOUT, not what happened in it — the trace already "
            "proves every file you touched and every command you ran, and proves no REASON. If `did` "
            "starts narrating, it has become a small discussion page and should be deleted. "
            "Write `next` as INSTRUCTIONS TO YOURSELF: a reader with no memory of this session must "
            "be able to ACT on it, so name the file, the claim, the command — never 'continue the "
            "work'. Set `priority` honestly and say `stated` when the user said it: their word "
            "outranks your judgement and you may not silently downgrade it. A `deferred` without a "
            "`tripwire` is a task that never happens, so name what flips it. Use `closes` to say "
            "which earlier promises this session actually kept — nothing else can know that. "
            "🚨 LEAD `next` WITH ANY BLOCKER this session found, written as the ACTION it "
            "blocks rather than as an explanation of what broke: a build order whose first "
            "step cannot land sends the next session at the wrong thing confidently, and a "
            "diagnosis the reader could have pulled anyway costs the position the "
            "instruction needed. "
            "⏱️ `ended` is written for you (frontmatter, not a slot) — it is the ISO timestamp this "
            "session closed, and the reader uses it to know how much time has LAPSED. That is not "
            "decoration: an arc six minutes old can be acted on as written, while one three weeks "
            "old should have its claims re-verified before you trust them. Elapsed time is a "
            "STALENESS signal, and it is also what lets a human place the work in their own week."),
        surfaces_at=(),
        notes="HYBRID: `did`/`next`/`priority` are AUTHORED (judgement the trace cannot hold); "
              "`ended`, `touched`, `produced`, `open`, `shape`, `session` and `project` are DERIVED "
              "into frontmatter by the arc writer and are deliberately NOT slots — a slot is a "
              "question put to the author, and asking one to retype what the trace already proves is "
              "how an object stops being filled. ⚠️ The old note here described a *derived skeleton "
              "with one authored slot*, which was the old per-project object; that producer "
              "is retired and its role belongs to `superarc`.",
    ),
    Type(
        kind="superarc", namespace="knowledge", actr="declarative",
        purpose="one derived page per project: where I am, what is owed, what proved worth returning to",
        authorable=False, stored=True,
        surfaces_at=("SessionStart", "SessionStart:compact"),
        notes="Answers THREE questions and nothing else: where am I (the newest arc) · what is owed "
              "(every open `next`, priority-sorted, each deferred one with its tripwire) · what "
              "proved worth returning to (ranked by the `used` axis). ⚠️ Ranking is head=RECENCY, "
              "tail=UTILISATION, because a new arc has `used: 0` and the session I most need would "
              "otherwise rank LAST — the cold-start defect is part of the design. 📏 Bounded to ~1–2 "
              "screens: current arc, ALL open promises, top-N by utility. Never a full list; the "
              "index POINTS and never duplicates. 🚫 No `task` kind is invented — every workflow "
              "differs, and *'the thing I said I would do next'* is universal, so what is owed "
              "derives from the `next` series and nothing else.",
    ),
    Type(
        kind="session-brief", namespace="knowledge", actr="declarative",
        purpose="what you were doing, at session start",
        authorable=False, stored=False,
        surfaces_at=(),   # see `arc` above —
        notes="Budgeted (~400 tokens), ranked by used + link strength and CO-RANKED BY RECENCY — "
              "recency belongs to the brief only, never the advisor: a frame from a month ago is "
              "exactly as true as one from yesterday. Includes provisional atoms awaiting "
              "confirmation, which closes the lifecycle loop.",
    ),
    Type(kind="system", namespace="knowledge", actr="declarative", legacy=True, authorable=False,
         purpose="superseded by `infra`", surfaces_at=(PRE_BASH, PROMPT), succeeded_by="infra"),
    Type(kind="reference", namespace="knowledge", actr="declarative", legacy=True, authorable=False,
         purpose="superseded by `infra`", surfaces_at=(PROMPT,), succeeded_by="infra"),
    Type(kind="concept", namespace="knowledge", actr="declarative", legacy=True, authorable=False,
         purpose="never used — 0 pages on disk", surfaces_at=()),
    Type(kind="proc", namespace="procedures", actr="procedural", legacy=True, authorable=False,
         purpose="superseded by `command`", surfaces_at=(PRE_BASH, PROMPT), succeeded_by="command"),
    Type(requires_session=True,
        kind="discussion", namespace="episodes", actr="episodic", legacy=True, authorable=False,
         purpose="a session transcript — episodic, retrieved deliberately", surfaces_at=(),
         card_slot="FACT"),
    Type(
        requires_session=True,
        kind="session-frame", namespace="frames", actr="episodic", authorable=False,
        purpose="one CLOSED SUBARC of a session — a problem, its diagnosis and what closed it",
        surfaces_at=(),
        slots=(Slot("problem", "what was stuck or being solved — ONE sentence, and it must name "
                               "something concrete from this session (a path, an id, a symbol, an "
                               "error, a number). This is the LEDE, and the only text `ask` matches "
                               "on: a weak `problem` makes the frame unfindable however "
                               "good the body is."),
               Slot("outcome", "what closed it — or the literal `unresolved: <why>`. Required so "
                               "the model must state closure or admit there was none; demanding "
                               "problem→solution measurably made it INVENT resolutions.")),
        card_slot="problem",
        notes="Body is the VERBATIM turns in original transcript order, never rewritten, assembled "
              "from possibly NON-ADJACENT ranges — a real subarc is interrupted and returned to, and "
              "contiguous-only frames measured as task logs rather than subarcs (the ANATOMY "
              "moved non-contiguity 5/35 → 20/35). Immutable once written, so identity is a CONTENT "
              "HASH and never a title — a re-run must land on the same page instead of minting "
              "duplicates. `authorable: False`: only the producer writes these.",
    ),
    Type(
        requires_session=True,
        kind="thread", namespace="threads", actr="episodic", authorable=False,
        purpose="one CROSS-SESSION thread — a problem, how it closed, and what was ruled out",
        # `surfaces_at=` — the advisor never offers an arc. An arc is the HIGHEST-level askable
        # unit, reached by FOLLOWING a derived link from a small engram or by an explicit ask; push
        # stays cheap and small, depth is pulled when the reader judges it warranted.
        surfaces_at=(),
        slots=(Slot("problem", "what the thread was about — ONE sentence naming something concrete. "
                               "This is the LEDE and the only text a search matches on."),
               Slot("resolution", "what actually closed it — or the literal `abandoned: <why>`. "
                                  "CLOSED ≠ RESOLVED: a thread that ran four sessions and was "
                                  "dropped is real, and forcing it to look resolved is fabrication."),
               Slot("path", "what was TRIED AND RULED OUT, one waypoint per line. This is why an "
                            "arc beats the engrams inside it: a gotcha names the trap, an arc names "
                            "the three things that did not work first — and that survives nowhere "
                            "else once the transcript is pruned.")),
        card_slot="problem",
        notes="SELF-CONTAINED by requirement, not by taste: arcs exist so discussions can eventually "
              "be pruned (347 pages x ~650 KB is ~220 MB and nothing prunes them today), so an arc "
              "that merely LINKS to its frames becomes a dangling pointer the moment they go. "
              "Closure is proposed by a model and can only be VETOED deterministically — no "
              "rule may CONFIRM it, or a false green becomes reachable. `path` is bounded by "
              "WAYPOINTS, never characters: a byte cap yields a truncated arc that looks complete.",
    ),
    Type(kind="epi", namespace="episodes", actr="episodic", legacy=True, authorable=False,
         purpose="an episodic note", surfaces_at=()),
    Type(kind="mile", namespace="episodes", actr="episodic", legacy=True, authorable=False,
         purpose="a milestone", surfaces_at=()),
    Type(kind="idea", namespace="ideas", actr="prospective", legacy=True, authorable=False,
         purpose="a backlog item meant to be RECONSIDERED", surfaces_at=(PROMPT,)),
    Type(kind="fact", namespace="substrate", actr="declarative", legacy=True, authorable=False,
         purpose="a distilled claim (RETIRED — readable, never written)", surfaces_at=()),
)

assert len({t.kind for t in _TYPES}) == len(_TYPES), \
    "duplicate `kind` in _TYPES — a later entry silently replaces an earlier one, moving its pages " \
    "to another namespace with nothing raising: " + str(
        sorted(k for k in {t.kind for t in _TYPES} if [x.kind for x in _TYPES].count(k) > 1))

TYPES: dict[str, Type] = {t.kind: t for t in _TYPES}


# ── THE DERIVATIONS ───────────────────────────────────────────────────────────────────────────────

def get(kind: str) -> Type:
    """The type, or a loud KeyError. **No default, by design** — a default silently mis-files every kind
    added later, and the failure is invisible because the page still turns up somewhere.
    """
    try:
        return TYPES[kind]
    except KeyError:
        raise KeyError(
            f"kind {kind!r} is not in the schema. Add it to `engram/schema.py` deliberately — a "
            f"default would file it somewhere plausible and nobody would notice it was wrong."
        ) from None


def actr_map() -> dict[str, tuple[str, str]]:
    """`{kind: (actr_type, namespace)}` — what `store._ACTR` reads, so the mapping has ONE home."""
    return {t.kind: (t.actr, t.namespace) for t in _TYPES}


NO_PROBE: dict[str, str] = {
    "secret": "a secret is NEVER auto-surfaced (`surfaces_at=()`), so being unreachable by "
              "autosearch is the CORRECT state for it, not a defect. Probing it would accuse every "
              "secret of doing exactly what it is built to do — and a gate that is always red gets "
              "switched off, which is worse than none because it still looks like protection.",
    "arc": "an arc is addressed BY NAME — every session-born page is addressable as "
           "`arc-<project>-<date>-<time>-<session>` — and it is surfaced by the SessionStart hook "
           "rather than found by a question. Its `did`/`next` report on one session; they are not a "
           "question anyone will type: an arc is reached along the timeline.",
}


@dataclass(frozen=True)
class Outcome:
    """HOW a kind's claim is observed to have HELPED —.B."""

    #: the slot holding the thing to watch for
    slot: str
    #: `exact` — the observed command must EQUAL the slot. `contains` — the slot's value must appear
    #: within it. Declared per kind because the strictness is a property of the CLAIM: a `command`
    #: attestation asserts *this invocation happened*, so a substring would assert one that did not.
    match: str
    #: why this observation is evidence for this kind
    why: str
    #: Does observing the outcome ATTEST the page? `command`: yes — its claim IS *running this works*. The
    #: kinds (`match="backticked"`): NO — running a gotcha's fix proves the COMMAND works, not that the trap is real
    #: ('s lesson, learned on `infra`).
    attests: bool = True


#: What each authorable kind's OUTCOME is —.B,.
OUTCOMES_BY: dict[str, Outcome] = {
    "gotcha": Outcome("fix", "backticked", "ACTING ON THE CARD is observed — the command written in backticks in the card's action slot ran and succeeded after the card was offered in the session (match `backticked`, EXACT per command), or the agent said so with `engram used`. Gated on the OFFER and on the card's own exact command, so the agent's ordinary work scores nothing. It never ATTESTS the page. ⚠️ What stays unobservable, as before: the trap NOT biting is a non-event, and an absence reads identically to a success.", attests=False),
    "decision": Outcome("verdict", "backticked", "ACTING ON THE CARD is observed — the command written in backticks in the card's action slot ran and succeeded after the card was offered in the session (match `backticked`, EXACT per command), or the agent said so with `engram used`. Gated on the OFFER and on the card's own exact command, so the agent's ordinary work scores nothing. It never ATTESTS the page. ⚠️ What stays unobservable, as before: *cited rather than re-litigated* — no hook distinguishes following a decision from never reading it.", attests=False),
    "deferred": Outcome("tripwire", "backticked", "ACTING ON THE CARD is observed — the command written in backticks in the card's action slot ran and succeeded after the card was offered in the session (match `backticked`, EXACT per command), or the agent said so with `engram used`. Gated on the OFFER and on the card's own exact command, so the agent's ordinary work scores nothing. It never ATTESTS the page. ⚠️ What stays unobservable, as before: *read it and chose not to build* — and a tripwire FIRING is the deferral becoming work, not the card helping.", attests=False),
    "command": Outcome("run", "exact",
                       "the claim is *running this achieves that intent*, and an observed exit 0 is "
                       "that claim happening. EXACT: an attestation must never assert an invocation "
                       "that did not occur."),
}

#: Kinds with NO observable outcome, each with the reason — never a default.
NO_OUTCOME: dict[str, str] = {
    "infra": "Withdrawn pending the redesign of what acting on a card means"
             ". It matched by `value` — any non-alphabetic token of the answer in a successful "
             "command — and `.venv/bin/python`, `.py` and `-av` are such tokens: within an hour of the "
             "confirmation first running it recorded 14 false `acted` and confirmed infra pages that nothing had "
             "confirmed. An infra page is still confirmed by its PROBE (`CONFIRMS_BY`), which is a different "
             "question from whether surfacing it helped.",
    "fix": "its `fix` slot is prose describing a change, not a command to watch. The observable "
           "version is the same NON-EVENT as `gotcha` — the symptom stops recurring — and inherits "
           "the same caution rather than a weaker imitation of it.",
    "secret": "never auto-surfaced (`surfaces_at=()`), so it is never offered and there is no offer "
              "for an outcome to attach to. Unreachable by autosearch is the CORRECT state for it.",
    "arc": "a continuity object, surfaced by the SessionStart hook rather than found by a question "
           "and addressed by name. It is not offered, so nothing can be acted on.",
    "memory": "the same NON-EVENT as `gotcha` and `decision` — the fact was applied and nothing went "
              "wrong. No hook distinguishes *read this memory and worked accordingly* from *never saw "
              "it*. What IS observable is the session handle being FOLLOWED (`ask --session` from a "
              "memory), and that is the kind's own reversal measure, not an outcome of the fact itself.",
}


def authorable() -> tuple[str, ...]:
    """Kinds `engram save` will accept. Excludes derived views and legacy kinds."""
    return tuple(t.kind for t in _TYPES if t.authorable and not t.legacy)


def derived_views() -> tuple[str, ...]:
    """Kinds that are PAGES ON DISK the daemon owns — generated from other pages, never authored."""
    return tuple(t.kind for t in _TYPES if not t.authorable and t.stored and not t.legacy)


def surfaces_at(checkpoint: str) -> tuple[str, ...]:
    """Kinds the advisor may offer at this checkpoint — the router's SCOPE stage."""
    return tuple(t.kind for t in _TYPES if checkpoint in t.surfaces_at)


NEVER_MODEL_MINTED = frozenset({"secret"})

NOT_DISTILLED = frozenset({"arc"})


def distillable() -> tuple[str, ...]:
    """Kinds a frame may be distilled into — the ONE home for the drafter's kind list."""
    return tuple(k for k in authorable() if k not in NEVER_MODEL_MINTED and k not in NOT_DISTILLED)

def never_surfaced() -> tuple[str, ...]:
    """Kinds the advisor may NEVER inject. `secret` is here by declaration, which is what makes it
    assertable by a falsifier rather than a promise in prose.
    """
    return tuple(t.kind for t in _TYPES if not t.surfaces_at)


def is_searchable(kind: str) -> bool:
    """May `ask` rank this kind in tier 1? — the other half of 's split."""
    try:
        return get(kind).searchable
    except (KeyError, ValueError):
        return True


def missing_slots(kind: str, values: dict) -> tuple[str, ...]:
    """Required slots absent or blank — the lint rule, derived rather than hand-written per type."""
    return tuple(name for name in get(kind).required_slots
                 if not str(values.get(name) or "").strip())


def cli_flags(kind: str) -> tuple[tuple[str, bool, str], ...]:
    """`(flag, required, help)` for `engram save <kind>` — the argparse spec, derived."""
    return tuple((f"--{s.name.replace('_', '-')}", s.required, s.help) for s in get(kind).slots)


def mcp_input_schema(kind: str) -> dict:
    """The JSON Schema for `engram_save`, derived — so the MCP surface cannot drift from the CLI."""
    t = get(kind)
    return {
        "type": "object",
        "properties": {s.name: {"type": "string", "description": s.help} for s in t.slots},
        "required": list(t.required_slots),
    }


class MalformedPage(ValueError):
    """A page that may not be written. Raised at the WRITE POINT, never on read."""


#: The ENVELOPE every page owes, whatever wrote it and whatever type it is. These are the fields the
#: advisor and `ask` actually select on, which is exactly why they may not be optional.
ENVELOPE = ("name", "summary", "kind", "projects")


def validate(kind: str, *, name: str, summary: str, projects, values: dict | None = None,
             authored: bool | None = None) -> None:
    """Refuse a malformed page, loudly, naming what is missing."""
    t = get(kind)                                       # raises on an unknown kind, before anything else
    missing = []
    if not (name or "").strip():
        missing.append("name")
    if not (summary or "").strip():
        missing.append("summary")
    if not [x for x in (projects or []) if str(x).strip()]:
        missing.append("projects")
    if authored is None:
        authored = bool(t.authorable) and t.namespace != "substrate"
    bad: list[str] = []
    if authored:
        vals = values or {}
        for slot in t.slots:
            _v = str(vals.get(slot.name, "")).strip()
            # CONDITIONALLY required. The rule travels with the slot that owns it, so a
            # future type gets it by declaring, not by editing this function.
            _needed = slot.required
            if slot.required_when and not _needed:
                _other, _when = slot.required_when
                _needed = str(vals.get(_other, "")).strip().lower() == _when.lower()
            if _needed and not _v:
                missing.append(f"{kind}.{slot.name}")
            # a CLOSED SET is refused loudly rather than stored and mis-parsed later.
            # Only a value that is PRESENT is checked: absence is `missing`'s job, and reporting one
            # fault as two is how an error message stops being read.
            if _v and slot.allowed and _v.lower() not in slot.allowed:
                bad.append(f"{kind}.{slot.name}={_v!r} (allowed: {', '.join(slot.allowed)})")
    if bad:
        raise MalformedPage(
            f"refusing to write {name or '<unnamed>'!r} ({kind}): " + "; ".join(bad)
            + ".\n    These slots are a CLOSED SET because something COMPUTES over them — the superarc "
              "sorts every open promise by `priority` and owes an inflation warning when `high` "
              "exceeds a third of them. A field that is only ever read by a substring match dies "
              "silently the first time it is written in prose."
        )
    if missing:
        raise MalformedPage(
            f"refusing to write {name or '<unnamed>'!r} ({kind}): missing " + ", ".join(missing)
            + ".\n    A page missing these cannot be SELECTED — `summary` is what matching scores "
              "against, and a required slot is what the type promises it carries. Measured: 190/190 "
              "`frame` pages and 15/15 `fix` pages were written without theirs, and no ranker could "
              "repair it afterwards."
        )


def render(kind: str, values: dict, *, name: str, projects: list[str], created: str,
           links: list[str] | None = None, commits: list[str] | None = None,
           extra: dict | None = None) -> str:
    """The page, rendered. **Everything except the slots is machine-filled** — that is the whole point."""
    t = get(kind)
    fm = [f"schema_version: {t.version}", f"name: {name}", f"kind: {kind}",
          f"projects: [{', '.join(projects)}]", f"created: {created}"]
    if commits:
        fm.append(f"commits: [{', '.join(commits)}]")
    if links:
        fm.append(f"links: [{', '.join(links)}]")
    for key, value in (extra or {}).items():
        if key in ("schema_version", "name", "kind", "projects", "created", "commits", "links"):
            raise ValueError(
                f"`extra` may not set the reserved frontmatter key {key!r} — it is rendered above "
                f"from the page's own identity, and overriding it here would change what the page IS "
                f"through a side door while leaving it perfectly parseable.")
        fm.append(f"{key}: {value}")

    body: list[str] = []
    for i, slot in enumerate(t.slots):
        text = str(values.get(slot.name) or "").strip()
        if not text:
            continue
        body.append(text if i == 0 else f"\n**{slot.name.replace('_', ' ').title()}:** {text}")
    return "---\n" + "\n".join(fm) + "\n---\n" + "\n".join(body) + "\n"


LIFECYCLE = {"unattested": "provisional", "attested": "confirmed", "stale": "decayed"}


def lifecycle(verified_state: str) -> str:
    """The author-facing lifecycle state for a page, from its DERIVED `verified` state."""
    return LIFECYCLE.get(verified_state, "provisional")


CONFIRMS_BY = {
    "command": ("observed", "the command was observed to exit 0"),
    "fix": ("traced", "the cited commit resolves"),
    "infra": ("observed", "a probe confirmed the answer"),
    "gotcha": None,
    "secret": None,
    # `frame` removed with — a self-confirmation rule for a kind nothing can author is dead
    # policy, and `confirms_by` is only ever reached from the authoring path.
}


def confirms_by(kind: str) -> tuple[str, str]:
    """The `(method, evidence)` a self-confirming type seals — the ONE definition, read by the product."""
    entry = CONFIRMS_BY.get(kind)
    if entry is None:
        raise ValueError(f"{kind!r} does not self-confirm — no method is declared for it")
    return entry


def _slot_label(slot_name: str) -> str:
    """`problem` → `**Problem:**`. ONE spelling of the label, so the reader cannot drift from it."""
    return f"**{slot_name.replace('_', ' ').title()}:**"


def slot_label(slot_name: str) -> str:
    """The PUBLIC spelling of a slot's label, for a writer that composes a body itself."""
    return _slot_label(slot_name)


def append_to_slot(kind: str, body: str, slot: str, text: str) -> str:
    """Append `text` to ONE slot of `body`, leaving every other byte exactly where it was."""
    spec = get(kind)
    names = [s.name for s in spec.slots]
    if slot not in names:
        raise KeyError(f"{kind!r} has no slot {slot!r}; its slots are {names}")
    text = (text or "").strip()
    if not text:
        return body

    lines = body.splitlines()

    def _label_at(name: str) -> int:
        """The line index where `name`'s block starts, or -1. Handles the LEDE both ways."""
        lab = _slot_label(name)
        for i, ln in enumerate(lines):
            if ln.strip().startswith(lab):
                return i
        if name == names[0]:
            # the first slot may be written BARE (`render`'s own lede form)
            for i, ln in enumerate(lines):
                if ln.strip():
                    return i if not ln.strip().startswith("**") else -1
        return -1

    at = _label_at(slot)
    if at >= 0:
        end = at
        while end + 1 < len(lines) and lines[end + 1].strip():
            end += 1                      # the value runs to the first blank line (how `render` writes)
        lines[end] = f"{lines[end].rstrip()} {text}"
        return "\n".join(lines) + ("\n" if body.endswith("\n") else "")

    # ── the slot is ABSENT: insert it, in the type's declared order ────────────────────────────────
    block = f"{_slot_label(slot)} {text}"
    after = names.index(slot)
    nxt = next((i for i in (_label_at(n) for n in names[after + 1:]) if i >= 0), -1)
    if nxt >= 0:
        lines[nxt:nxt] = [block, ""]
    else:
        prev_ends = []
        for n in names[:after]:
            i = _label_at(n)
            if i < 0:
                continue
            e = i
            while e + 1 < len(lines) and lines[e + 1].strip():
                e += 1
            prev_ends.append(e)
        at_end = (max(prev_ends) + 1) if prev_ends else len(lines)
        lines[at_end:at_end] = ["", block] if at_end < len(lines) else ["", block]
    out = "\n".join(lines)
    return out + ("\n" if body.endswith("\n") else "")


SLOT_READ_BOUNDARY = ("One paragraph per slot: a slot is read back only as far as its first blank line, "
                      "so join paragraphs into one, or separate items with ` | `.")


def parse_slots(kind: str, body: str) -> dict[str, str]:
    """The INVERSE of `render` — read a page's slots back out of its body."""
    spec = get(kind)
    if not spec.slots:
        return {}
    if body.lstrip().startswith("---\n") and "\n---\n" in body:
        body = body.lstrip()[4:].partition("\n---\n")[2]
    lines = [ln for ln in body.strip().splitlines()]
    out: dict[str, str] = {}

    def _value_at(i: int, cut: int) -> str:
        """The slot's WHOLE value: this line past `cut`, plus every line up to the first blank one."""
        parts = [lines[i][cut:].strip()]
        j = i + 1
        while j < len(lines) and lines[j].strip():
            parts.append(lines[j])
            j += 1
        return "\n".join(parts).strip()

    lede_i = next((i for i, ln in enumerate(lines) if ln.strip()), -1)
    first = _slot_label(spec.slots[0].name)
    if lede_i >= 0:
        lede = lines[lede_i].strip()
        if lede.startswith(first):
            out[spec.slots[0].name] = _value_at(lede_i, lines[lede_i].index(first) + len(first))
        elif not lede.startswith("**"):
            out[spec.slots[0].name] = _value_at(lede_i, 0)
    for slot in spec.slots[1:]:
        label = _slot_label(slot.name)
        for i, ln in enumerate(lines):
            if ln.strip().startswith(label):
                out[slot.name] = _value_at(i, ln.index(label) + len(label))
                break
    return out
