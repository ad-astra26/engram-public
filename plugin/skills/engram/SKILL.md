---
name: engram
description: Your private, cross-project memory — provenance-sealed pages of gotchas, systems, decisions, and past sessions, recalled with `engram ask`. Use it BEFORE re-deriving, re-reading a large file, or grepping broadly; and capture what you learn the moment you learn it, not at the end.
when_to_use: Before re-deriving anything, or when about to read a big file or grep wide — ask first, the answer may already exist. When a trap just cost time, a fix just landed, or a command finally worked — capture it now or it evaporates. When a decision is being made — it needs a record with a reversal condition. Before building near a subsystem — it may already be deferred with a tripwire. At session open — surface what is owed and claim your work. At session close — the arc and superarc are the continuity contract. Trigger phrases — "how does X work", "why did we do it this way", "what was deferred", "that bit me before", "didn't we hit this already", "where were we", "have we solved this", "what's still open", "don't repeat that mistake", "what do I need to know about this subsystem".
allowed-tools: Bash(engram *)
---

# Engram — memory that survives the session


**One rule above all the others:** *look before you derive.* The failure this exists to prevent is
not forgetting to save — it is **re-deriving something already known**, re-reading a file whose
answer is a page, re-grepping a repo whose trap is written down.

---

## 1 · The routing table — which instrument, for which question

Keyed by the question in your head, never by command name.

🔌 **PREFER THE MCP TOOLS.** They are registered user-scope, so they are live in EVERY project with
no shell prefix to remember, and each drives the same product path the CLI does. The ones that exist:
`engram_ask` · `engram_save` · `engram_note` · `engram_idea` · `engram_arc_so_far` ·
`engram_work_claim` · `engram_work_done` ·
`engram_stats` · `engram_judge`. Anything else in the table below is CLI-only **on purpose** — see section 7 below.

| The question you are actually asking | The instrument |
|---|---|
| *"has this been solved before?"* | **`engram_ask`** — **always before re-deriving** (CLI: `engram ask`) |
| *"what happened in this subsystem?"* | **`engram_ask`** — frames and threads surface as `[[page]]` citations |
| *"I just learned something durable"* | **`engram_save`** — `command\|gotcha\|decision\|deferred\|fix\|infra\|secret\|arc` |
| *"where were we, and what is owed?"* | **`engram_arc_so_far`** — writes the next arc |
| *"I am about to edit something"* | **`engram_work_claim`** — one line, intent verb first |
| *"that landed"* | **`engram_work_done`** — and this is when engram asks you for the arc |
| *"why is it built this way?"* | `decision` pages — read the **reversal condition** |
| *"is this knowingly postponed?"* | `deferred` pages and the tripwire that flips each to must-do |
| *"what trap is waiting here?"* | `gotcha` pages — their `tell` is how you recognise it |
| *"engram found nothing"* | `engram missed "<query>"` — **say so; a miss is data** |
| *"is engram itself healthy?"* | `engram doctor` |
| *"is another session working here?"* | `engram work-list` · claim with `engram work-claim` |
| *"is this page any good?"* | `engram used <page>` — what it has actually answered |

⚠️ **`engram missed` is the most under-used command here** — measured 2026-09-02: of 528 context
records the store holds, **398 were inferred silences and ZERO were declared misses.** There is still
no `engram_missed` tool, and you should not reach for one: the door was never the problem. `engram_ask`
now ends every answer — including *"no pages matched"* — with the exact command, so declaring is a
copy-paste at the moment of disappointment rather than an act of discipline. A failed recall looks
*exactly* like an empty corpus, and declaring the miss is the only thing that tells the difference.

---

## 2 · Mining — the half that is usually skipped

Most memory tooling optimises capture, because capture feels like the product. **The expensive
failure is not looking.** So, in order:

1. **Ask before you act.** `engram ask "<the task, in your own words>"`. Read the cited pages.
2. **Read the evidence state.** A page marked `inferred` is a hypothesis; never ride it for anything
   load-bearing. `traced` outranks `inferred`.
3. **Walk up when a page is not enough.** page → its links → the thread above it → the arc → the
   superarc. Each answers a *different* question; going up is cheap, re-deriving is not.
4. **Declare the hole.** If nothing matched, `engram missed "<query>"` before you go and derive it.

Detail: `reference/mining.md`.

---

## 3 · Capture — at the moment, not at the end

A page earns its place if a **future session would otherwise re-derive it**. That is the whole test.

| You just… | Write |
|---|---|
| hit a trap that cost time | `engram save gotcha --trap … --tell … --fix …` |
| got a command working after a fight | `engram save command --intent … --run …` |
| understood how a system behaves | `engram save infra --ask … --answer …` |
| had an idea worth keeping | `engram idea "<one sentence>" --origin claude\|maker\|joint` |

⛔ **There is ONE authoring door and it is TYPED: `engram save <kind>`.** The old untyped writer was deleted 2026-09-01 — it accepted a `--kind` whose contract it could not satisfy, so it wrote pages that declare a type and fail it: 10 in the live store, plus one of a kind that had been RETIRED that same morning. `save` surfaces exactly the kind's slots, requires the required ones, and derives name, dates, project and provenance itself — so the only thing you supply is judgement.

🔑 **`tell` is the most important field you will write.** It is *how you recognise the trap in the
moment* — which is literally what a future session will type into `ask`. A page whose `tell` does not
match how the problem presents is a page that will never be found.

⛔ Do **not** capture: what the repo already records, what only matters to this conversation, or a
restatement of a page that exists — **refine that page instead**.

Detail: `reference/capture.md`.

---

## 4 · Continuity — across sessions and projects

| Object | The question it answers | When |
|---|---|---|
| **arc** | *what did this session do, and what is owed next?* | **written for you** at each completed reply; you author `did`/`next` when something lands |
| **superarc** | *what is the shape of this project over time?* | derived from the arcs |
| **frames / threads** | *what happened, in this subsystem, across sessions?* | derived from the session's record — at each CHECKPOINT (a context compaction, or ~6 MB of new trace) and at session end; the piece of work still in flight is held back until the next one |
| **decisions** | *why is it this way, and what would reverse it?* | at the moment of deciding |
| **DEFERRED** | *what did we knowingly postpone, and what flips it?* | when postponing |

### At session open — three things, in this order

**1. Read `▶ NEXT` first — it is the top block, and it is your instruction.** The session-start
injection leads with the previous session's arc for THIS project: `next` (verbatim, never
truncated), `priority`, and the arc's linked `decisions` / `deferreds` **by name**. Act on `next`
before anything else; everything below it is context for it.

- **Walk one link, don't grep.** The `decision · [[name]] — label` / `deferred · …` lines are the
  arc's settled pages, *stored* on it exactly so you never search for them — the
  newest ten, each with its complete label. `engram ask "<name>" --text` pulls one and
  prints its text; without `--text` you get the name and label back, which is the default surface
  (bodies are an explicit verb, never the default: an unbounded injection once took 79% of a 56 KB payload).
- **`+N more settled` is not a loss — it is a walk.** Session start stays small on purpose; the rest
  are one command away: `engram ask --session <id>` lists every page that session wrote, with its
  kind and label. Walk it — and the superarc above it — when the ten shown are not enough.
- **Go UP when one session back is not enough.** The block prints a `history ·` line naming the
  **superarc** — the project's shape across all its sessions: what is owed, what was deliberately
  not done. That is the object to read when you need the arc of the *project*, not the session.
- **`no arc from a previous session` now means something NARROWER**, and the change matters. Since
  the Stop gate shipped, an arc exists for every session that *did* something — claimed a subsystem
  or wrote a page. So this line means the last session genuinely did none of that, or it predates the
  gate. It is not a broken surface.
- **`the last session did not author one`** is the OTHER absence, and it is common: the arc is there,
  its derived half is real (`touched`, `completed`, `produced`, `open`), and nobody wrote the
  instruction. Read `did`/`completed`/`touched` on the page — that is where the session got to.

⛔ **What the block deliberately does NOT contain**: a sample of the corpus, a lint count,
or prose about how engram works. Session start cannot know your task yet, so it carries **actionable
state only**. Relevance is the ADVISOR's job, one turn later, when it has your actual prompt.

### ⏳ Why your FIRST tool call of a session is silent — and that is correct

The advisor fires at `PreToolUse[Bash]`, `[Edit]` and `[Read]`, but it does **not** match on the
payload. A `Read` yields only the FILE IDENTITY (`Read engram/cli.py` → the context `cli cli.py`); a
`Bash` yields a command key bag (`git push origin main` → `git main origin push`). **No remembered
question is worded in file-path or command tokens** — a payload says what you are DOING, never what
you are trying to LEARN.

**It matches the QUESTION THIS SESSION IS WORKING ON**. Two queries run in order — the
question first, then the payload as a fallback — **never blended**, because blending was measured
*worse* than either half alone (`tied` at 0.44, against 1.0 and 0.8). So:

| when | what happens |
|---|---|
| your first tool call, before any ask | **silence** — the session has no active question yet |
| after an `engram_ask` succeeds, or the advisor offers on a prompt | that becomes the session's active question |
| every `Read` / `Bash` / `Edit` after that | matched against the question — fires **whenever** a page clears the floor |

⛔ **`Read` never falls back to the payload.** A file path is not worth matching, so a question-less
`Read` returns before reading any index. `Bash` and `Edit` *do* keep their payload query — carrying
the question **adds** a way in and never removes one.

⛔ **The silence is not a broken advisor.** A card fires only when a page of **this project** clears
`RELEVANCE_FLOOR` (another project's page is never a card — ask for it with `engram_ask`), and
**each page is offered at most once per session**, so a page you have already seen does not come back.

### 💡 When a card appears

A card is a **FACT from this project's history**, not a title — the situation, then what to do, and
why it fired:

```
💡 gotcha · <the trap> → <the fix> · because it matched: … · [[page]]
   ↪ engram_ask(session='6f1616ba') · 2026-07-30 — the session that learned this · answered 2 earlier questions
```

- **Read the fact and act on it — or ignore it.** It is meant to be usable without opening anything.
- **Walk only when you need more.** `↪ engram_ask(session='…')` returns the session that learned it —
  its frames, its arc and its transcript — in one call. `[[links]]` name related pages.
- **A card that ends in a pull command was cut short** — `engram_ask(query='<page>', from_advisor=true)`
  reads the whole page and credits the card.
- **`engram used <page>` when a card changed what you did** — that is the evidence the advisor learns from.
- The **first** card of a session repeats this in one line; no later card does.

🔑 **So to get value early, ASK FIRST, then work.** One `engram_ask` at the start of a piece of work
pins the question, and **every file you open, command you run and edit you make afterwards** is matched
against it. Re-ask when you switch tasks — the pin follows the session, and matching against a question
you have moved on from is worse than matching nothing.

That is also the point: your ask is the input the six background refinement jobs are starved of. They
do not run on what you *meant*; they run on what you *asked*.

⚠️ **A plugin update does NOT reach a running session.** Hooks are read at SESSION START, so a newly
installed or updated hook is inert until the next session — a config can be correct while every live
process still carries the old hook set. See [[hooks-are-read-at-session-start-installing-a]].

**2. Read the ledger before you touch anything.** `engram work-list` — who else is live, in which
project, on which files. This is not optional and it is not a formality:

> On 2026-08-25 two sessions edited three of the same files. The ledger reported `🚨 CONTENTION` on
> all three, correctly, for hours. **Neither session read it.** The cost was a merge where one side's
> file was a stale copy of the other's, five id collisions, and an hour spent establishing that
> nothing had been lost.

⚠️ Look for **both** things it reports: claimed files, *and* `👀 live, no claims yet`. A session that
has claimed nothing is not idle — it has not said what it is touching **yet**, and it is about to.

**3. Read `⏳ OWED` and `🔁 MID-FLIGHT`.** `OWED` is the superarc's cross-session promises and the
deferrals with their **tripwires** — a deferral coming due is the one thing the repo cannot tell you.
`MID-FLIGHT` is unresolved threads: work you are *already inside*, each with a page name to walk.

### At the first edit of a subsystem — claim it

```
engram work-claim --subsystem <path> --claim "<one line: what you are doing to it>"
```
*(or the **`engram_work_claim`** tool — same door. A terminal without a shell has the tool; a
terminal without MCP has the command. Neither audience is left without the ledger.)*

⛔ **Not at session open.** At open you do not yet know what you will touch, so a claim made then is
vague, and a vague claim is noise that trains everyone to ignore the ledger. Claim when you know.

⚖️ `work-auto` already records *that* you touched a file, mechanically, from `git status`. What it
cannot know is **why** — and *"editing the observe path"* is what lets another session decide whether
to wait or proceed. The mechanical half is free; the intent is the part only you have.

### When it LANDS — say so

```
engram work-done --subsystem <path> --note "<one line: what actually landed>"
```
*(or the **`engram_work_done`** tool.)*

🔑 **This is the single most load-bearing line in this file for your own continuity**, because it is
what makes the arc get written at all. A completion is the moment engram asks you for `did` and
`next` — and it asks *because* there is now something to say. Skip it and nothing ever asks; the
session ends with a derived arc and no instruction, and the next session opens with no orientation.

- The `--note` is the **reason**, and it is the half the trace can never recover. It is quoted back
  to you verbatim in the draft, so one honest line now is one you do not have to reconstruct later.
- `done` is not `release`. Done says *"there is something to hand over"*; release says *"another
  session may take this"*, and the close does that for you.

### The carried promise — last session's `next`, already in the ledger

Session start registers the previous session's authored `next` as a **carried** item. It is not a
claim: nothing shows the subsystem as occupied, because a claim on work you may not do is a lie to
every other session. Promote it by claiming what you actually touch. It is also the **first**
candidate the completion draft proposes for your next `next`.

### Session close — what happens WITHOUT you, and what only happens IF YOU DO IT

🔑 **Read this line before you do anything at close.** The two failures are opposite and both cost
real work: doing again what is already automatic, and assuming something is automatic when it is a
claim only you can make.

**AUTOMATIC — the `SessionEnd` hook runs `engram session-end`, and it is deterministic**. One command, in this order, whether or not you remember it:

| | |
|---|---|
| 1. seal `session-close` | first, so a crash below cannot make the session look un-ended |
| 1b. **release your work claims** | a `work-release` per subsystem you held — the ledger cleans itself |
| 2. `queue.correct` | pending records enriched from the trace, **before** it is deleted |
| 3. `queue.maintain` / 4. `retire_unenrichable` | expiry, reclaim, and records whose evidence is about to vanish |
| 5. **the `discussion` page** | your transcript, distilled from *our own trace* — this is the capture |
| 6. `trace.delete` | **only if the digest succeeded**, so a failure leaves the recovery signature |

⛔ **So do NOT** re-run the digest by hand with `engram digest-session` (a second trigger
double-digests), do not `engram work-release` your own claims, and do not "close the session" — there
is exactly ONE path and no subcommand you can call. If a close seems not to have happened, the answer is `~/.engram/hooks.log`
and `engram doctor`, never a second attempt.

**PARTLY AUTOMATIC NOW — the arc itself is written for you, and asked for.** The `Stop` hook runs
`engram arc-gate` at every completed reply: it creates this session's arc the first time you claim a
subsystem or write a page, and refreshes its derived half — `touched`, `completed`, `produced`,
`open`, `shape` — for the rest of the session. You never type any of that.

⛔ **It never authors `did` or `next`**, and it never will: a machine-written instruction under your
name is a stub the next session cannot distinguish from a real one. So the arc carries
`— not authored —` until you answer, and says so out loud everywhere it is read.

**YOURS — the judgement, and the moment you are asked for it:**

```
engram_arc_so_far(session="<the id the Stop block prints>",
                  next="<blocker first>",
                  did="<what this session was about>",
                  avoid="<dead ends the next session must NOT re-do>",
                  also="<what else is owed>", confirm="did,next")
```

🚨 **AUTHORED PROSE GOES THROUGH THE TOOL, NOT THE SHELL — and this is not a preference.** A slot
typed as a *double-quoted* shell argument has its backticks **executed before engram is called**, so
the bytes that arrive are already wrong and still read as sentences. Measured on a real arc,
2026-09-09: three load-bearing words vanished — `labelled`, `unstated`, `read` — leaving *"renders as
a real fifth authority , NEVER defaulted to ."*, and a second slot had `git rev-list --count
HEAD..main` **run** and replaced by its output, yielding *"DO NOT use 1 to check an agent's base"*.
Engram cannot un-mangle that and cannot detect it either: a detector was measured and rejected
(`\s[,.;:)]` catches the real damage **and 10 legitimate lines across 33 live arcs**). The MCP tools
put no shell in the path at all — `_run_installed` execs an argv list — so the class disappears.
The same holds for every authoring surface: `engram_save`, `engram_work_claim`, `engram_work_done`,
`engram_idea`, `engram_note`.

⚠️ **If only the CLI is available** — a terminal with no MCP, or a script — **single-quote every
slot**, never double:

```bash
engram arc-so-far --session <id> --next '<blocker first>' \
    [--did '…'] [--avoid '…'] [--also '…'] [--confirm did,next]
```

Single quotes stop the shell from touching the text; double quotes do not. And a slot whose text
itself contains a `'` needs a heredoc, not a cleverer quote.

📏 **One paragraph per slot: a slot is read back only as far as its first blank line, so join paragraphs into one, or separate items with ` | `.** Engram refuses a slot it could not read back rather than keep a prefix and report success, so write each slot as one paragraph from the start.

🔑 **THE `Stop` BLOCK IS AN INSTRUCTION, NOT THE ARC.** It carries four things and no arc text: what
you just finished, how many completions have landed since the arc was last written or confirmed, whether a slot is
still **DERIVED** (engram proposed it and nobody has stood behind it — do **not** `confirm` one of
those, author it), and the page plus the call. **You do not have to read the page.** The arc's derived half is already maintained for
you, and you usually AUTHORED `did`/`next` earlier in the same session, so they are already in your
context — re-reading them is paying twice for one fact. Open the page when you genuinely need it,
never as a reflex. *(Measured 2026-09-09: the page held `did` 1,920 chars and `next` 2,589; the block
used to recite 249 of each — 6% of a document whose path it printed on the next line, at 1,300 chars
a firing.)*

⚖️ **Slots you leave out are CARRIED UNCHANGED.** Naming a slot is the confirmation
(*confirmation is an ACT, not a diff*), so re-passing text verbatim counts. `--confirm did,next`
records the same act **without** re-passing the text: it says *I checked and they still hold*, which
omission alone cannot distinguish from *I forgot*. It lands in the page's frontmatter and is sealed
on the work chain, because the page can be rewritten and the chain cannot.

🚨 **`--avoid` IS EXPECTED WHENEVER THIS SESSION MADE A MISTAKE WORTH NOT REPEATING** — it is the
highest-value line for the next session and the least written. It is what carries *"do not re-derive
why the arc gate is on `Stop`"* or *"the mixed-window hypothesis is WRONG, do not re-run it"*. A
session that repeated its own error and did not write `avoid` has left the next one to repeat it too.

⚠️ **The block is addressed to the AGENT.** The terminal prefixes every blocking hook with `Stop hook
error:` — that label is the harness's, not engram's, and it is used for a healthy blocking decision
and a crashed hook alike. Exit 0 with JSON on stdout is the correct, documented shape.
🔑 **You will be ASKED, once, at the moment it has an answer.** When you `engram work-done` a
subsystem, the next `Stop` holds the turn open and hands you a draft: `did` seeded from your recent
completion notes (newest first, bounded), `next` proposed from the carried promise or your remaining
claim. **Edit it — it is derived, not written by you** — and the same completion never asks twice.

🧾 **A COMMIT YOU MAKE IS A COMPLETION, RECORDED WITHOUT ASKING**. Each `git commit` this session runs is
sealed as a completion — its note is the commit's subject — and lands in the arc's `completed:` list by itself. It does
NOT stop your turn. Instead, on your NEXT prompt you get one line: *"arc: N completion(s) since you last wrote it —
update it in this turn"*, with the call. **Answer it inside the turn you are already in**; it costs nothing extra. Only
if the arc is still behind after two such lines does the `Stop` hold the turn open.

⚠️ **If you neither commit nor mark anything done, you are asked once** (the floor), and the session ends with a
derived arc and no instruction. That is strictly better than nothing, and strictly worse than a sentence you could have
written in ten seconds.

The `next` is **singular** and blocker-first: it is the first thing the next session reads. Then the
records that live in the repo, not in Engram — the session handout, `CURRENT_ARC.md`, and the two
kinds of thing a future session cannot reconstruct from the code:

| what you settled | what you knowingly did NOT do |
|---|---|
| a **decision** page — **with its reversal condition**, because *a decision with no reversal condition is dogma*, and with the phrasings someone would actually search | a **deferred** page — **with its TRIPWIRE**, the condition that flips it back to must-do |

🚨 **A deferral without a tripwire is just a forgotten bug**, and it is worse than not deferring at
all: it reads as a considered choice while carrying no way to ever revisit it. Write what you did not
build, why it is safe *today*, and the exact condition under which it stops being safe — *"if anyone
adds a second writer here"*, *"if the corpus passes 5,000 pages"*. That condition is what lets a
session months from now grep before it builds near your subsystem and find out you already thought
about this.

⚖️ **Both are recorded even when the answer was NO.** The decisions worth keeping have the shape
*"the obvious move is wrong, and here is why"* — a refusal nobody wrote down gets re-proposed, which
is exactly how a design that had been measured and rejected came back two weeks later.

**An automatic step you skip is caught by a gate; a claim you skip is simply never made**, and the
next session inherits a branch it has to discover.

⚠️ **Your claims are released at close, not before.** If your work is genuinely finished on a
subsystem while the session continues, release it explicitly — otherwise it reads as live, and
another session waits on you for no reason.

Detail: `reference/continuity.md`.

---

## 5 · Honesty rules that are not negotiable

- **A sealed record proves provenance, not veracity** — that a thing was recorded, unaltered, at a
  time. **Never that it is true.** Do not present a recalled page as fact because it is sealed.
- **Attribution is honest both ways.** `--origin` is a provenance claim: do not reflexively credit
  the user for your own idea, and do not over-credit yourself.
- **Never nudge on a timer.** Capture because something was *actually* learned. A prompt that always
  fires becomes scenery and stops being read exactly when it starts being true.

---

## 6 · A timeout is NOT proof the write failed

> ### `TIMED OUT` means *nobody observed the outcome* — never *it did not happen*.

Reported from a real session: a WRITE timed out through MCP and the page **had already been
written** — found afterwards at similarity 1.00. Reaching for `--force` there would have created the
duplicate the refusal exists to prevent. *(It was the untyped writer, retired 2026-09-01; the lesson
belongs to `engram_save` now, and to every write that crosses a process boundary.)*

**When a write times out:** `engram ask` for it first. If it landed, you are done. **Never pass
`--force` to get past a timeout** — `--force` overrides a *duplicate refusal*, which is precisely the
wrong tool for *"I am not sure it saved."*

A refusal is observed and actionable. A timeout is unknown, and the only safe first move is to look.

---

## 7 · When the tools are not there

`engram_ask` and the other MCP tools may be absent — a terminal without MCP, or a server that failed
to start. **Never dead-end.** Fall back to the CLI: `engram ask "<query>"` returns the same `[[page]]`
citations. If `engram` is not on PATH either, say Engram is not installed and point at
`https://engram.is/install.sh` — do not silently proceed as though there were nothing to recall.
