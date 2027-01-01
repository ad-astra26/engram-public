---
name: engram
description: Your private, cross-project memory — provenance-sealed pages of gotchas, systems, decisions, and past sessions, recalled with `engram ask`. Use it BEFORE re-deriving, re-reading a large file, or grepping broadly; and capture what you learn the moment you learn it, not at the end.
when_to_use: Before re-deriving anything, or when about to read a big file or grep wide — ask first, the answer may already exist. When an answer or a card shows a `[[name]]` you want to read — the name opens the page. When a trap just cost time, a fix just landed, or a command finally worked — capture it now or it evaporates. When a decision is being made — it needs a record with a reversal condition. Before building near a subsystem — it may already be deferred with a tripwire. At session open — read what is owed and who else is working here. When engram asks for the arc, or a piece of work just landed — write where you got to and what is next. Trigger phrases — "how does X work", "why did we do it this way", "what was deferred", "that bit me before", "didn't we hit this already", "where were we", "have we solved this", "what's still open", "don't repeat that mistake", "what do I need to know about this subsystem".
allowed-tools: Bash(engram *)
---

# Engram — memory that survives the session

**One rule above the others: look before you derive.** The failure this prevents is not forgetting to
save. It is working out again something a page already holds.

Words used throughout. A **page** is one saved unit — a decision, a trap, a past session — and a **slot**
is one named field of it. A **hook** is a command the terminal runs for engram at a moment (session
start, a prompt, a tool call). The **session card** is what the session-start hook puts into your
context; an **advisor card** is a page a hook offers while you work. An **arc** is one session's
handover: what it did and what is next. The **superarc** is a project's arcs over time, the page
`superarc-<project>` (the session card's first line names the project). The **daemon** is engram's
background process.

---

## 1 · Which instrument, for which question

**PREFER THE MCP TOOLS.** They are live in every project with no shell in the way, and each drives the
same path as the command line: `engram_ask` · `engram_save` · `engram_extend` · `engram_note` ·
`engram_idea` · `engram_arc_so_far` · `engram_work_claim` · `engram_work_done` · `engram_stats` ·
`engram_judge`.
Everything else below is a command you run in a shell; it has no tool.

| The question you are actually asking | The instrument |
|---|---|
| *"has this been solved before?"* — before re-deriving, reading a big file, grepping wide | **`engram_ask`**, the task in your own words |
| *"I want to read that page"* — any `[[name]]` you see | **`engram_ask`**, the name: it opens the page (section 2) |
| *"I know what kind of answer I want, or whose"* — where something is, what was decided, this project only | **`engram_ask`** with `kinds` and/or `project` (section 2) |
| *"I just learned something a later session would work out again"* | **`engram_save`** — section 3 picks the kind |
| *"a page already says this, and needs adding to or correcting"* | **`engram_extend`**`(page="<name>", slots={"<slot>": "<text>"})` appends the text to that slot (in a shell: `engram extend <page> --<slot> '<text>'`) |
| *"where were we, and what is owed?"* | the session card (section 4) |
| *"engram is asking me for the arc"* | **`engram_arc_so_far`** (section 4) |
| *"another session is live here and I am about to edit"* | **`engram_work_claim`** (section 4) |
| *"is another session working here?"* | `engram work-list --project <project>` |
| *"a page is no longer true, or a newer page replaced it"* | `engram retire <page> --reason '<why>'`, with `--by <newer page>` when one replaced it. The page leaves recall; it is moved, never deleted, and `--undo` brings it back |
| *"recall found nothing useful"* | `engram missed "<query>"` |
| *"an advisor card changed what I did"* | `engram used <page>` |
| *"this command needs a password or a key"* | `engram secret list`, then `engram secret run <name> -- <command>` (section 3). Never ask for the value in the conversation |
| *"is engram itself healthy?"*, or a `🚨 ENGRAM FAULT` line | `engram doctor` |
| *"what does engram hold, and what has it saved me?"* | `engram_stats` |
| *"a page keeps being offered for a question it may not answer"* — a disputed link, listed in the store's `context_disputes.txt` | `engram_judge`: `denied` when the page does answer it, `confirmed` when it does not |
| *"a dated line for the record — what happened, a milestone"* | **`engram_note`**`(chain="epi", text="<the line>")`. `chain` is required: `epi` what happened · `mile` a milestone · `proc` a how-to · `idea`. Every note is sealed, and all but `idea` are written as a page: a question finds a `proc` note, an `epi` or `mile` note is opened by its name. A how-to you want found again is better a `command` or a `memory`; an idea, `engram_idea` |

---

## 2 · Recall — ask, then read what comes back

1. **Ask before you act**, in the words of the problem. An error string, or *"why does the build skip a
   step after a failure"*, finds the page. One keyword matches everything and ranks nothing.
2. **A question is searched; a name is opened.** The answer to a question cites pages from every
   project, one line each: `[[name]] · kind · project — what the page says`. The kind and the project
   tell you how to weigh a line before you open it: a page of another project is a lead, not a
   statement about this code. Pass a name back as `query`, with or without its
   brackets, and you get the page itself, with nothing searched:
   - `name` — the page.
   - `name#section` — one section: its heading, or how the heading begins. Capitals do not matter.
   - Whatever is too long for one answer — a page, a section, one item — comes as its start, then one
     line for each part not printed. The line says what the part is and how large, and ends
     `engram ask "<address>"`: when what the line describes is what you need, pass that address as
     `query`, unchanged.

   One answer holds about 12,000 characters. Nothing is dropped silently: what an opened answer does
   not print, it names. On a question, `engram_ask`'s `text=true` (`--text` in a shell) adds the cited pages' own
   text, as far as one answer holds.
   **Narrow a question when you know what you are looking for.** By default a question reaches every
   project, and the strongest matches take the places, whatever they are. Two filters change what
   competes, so the page you want is not pushed out by stronger matches of another sort:
   - `kinds` — `["infra"]` for where something is (a host, a port, a path), `["decision", "deferred"]` for
     what was settled or left, `["gotcha", "fix"]` for what went wrong before, `["command"]` for how to run it.
   - `project` — a project's name, `here` for the project of this folder, `box` for what is true of this
     machine whatever project wrote it. `all` is the default.

   Both together: `engram_ask(query="disk is full", kinds=["infra"], project="box")`; in a shell,
   `engram ask "disk is full" --kind infra --project box`. An answer that is not what you wanted is the
   moment to narrow, before you rephrase: when more matched than fit, its `↳ not it?` line names the kinds
   and the projects of the next candidates, so you can see which filter has something behind it. A filter
   nothing matches returns nothing, never the whole store, and the answer says the filter did it.
3. **Weigh what you read.** A page records what a session concluded. Sealing it to a hash chain proves
   it was not altered since, never that it is true. Check it against the code before you rest anything
   load-bearing on it; when they disagree the code wins, and you append the correction to the slot it
   belongs in with `engram extend`. No page's header says it was checked: `source_authority: inferred`,
   where a page carries it (a note, an idea, an imported or split page), says nobody checked it against
   the code. Whether a page was confirmed is shown on an advisor card (section 5).
4. **Walk up when one page is not enough**: its links, then the session that wrote it — `engram_ask`
   with `session="<id>"` (`query` is ignored with it), the id in the page's `session:` field or on an
   advisor card's `↪` line (section 5) — then `superarc-<project>`.
5. **Declare the hole.** When nothing answered, run `engram missed "<query>"` before you derive it; the
   answer ends with that command. A failed recall otherwise looks exactly like an empty store, and the
   store cannot grow where nobody says it is thin.

How to phrase a question: `reference/mining.md`.

---

## 3 · Capture — at the moment, not at the end

Save when a later session would otherwise work it out again. Do not save what the repo already records,
or what only matters to this conversation. Do not write a second page that restates one: `engram_save`
refuses a near-duplicate and its refusal carries the exact `engram_extend` call that adds to the page it
names. If the two really differ, call `engram_save` again with `force=true` (in a shell: `--force`).

| You just… | Kind |
|---|---|
| hit a trap that cost time | `gotcha` |
| got a command working after a fight | `command` |
| found what resolved an error | `fix` |
| learned a durable rule or fact, often something the user told you | `memory` |
| settled something, or refused it | `decision` — with what would reverse it |
| chose not to build something now | `deferred` — with its tripwire, the condition that makes it must-do |
| learned where something is: a host, a port, a path | `infra` |
| had an idea worth keeping | `engram_idea` — `origin` is `claude`, `maker` (the user) or `joint`, stated honestly both ways |

    engram_save(kind="gotcha", slots={"trap": "…", "tell": "…", "fix": "…"})

`engram_save` describes every kind's slots and marks the required ones; in a shell,
`engram save <kind> --help` does. You supply only the judgement: name, dates, project and provenance are
filled in for you.

**A password, a token or a key is never saved by you.** What you pass to a tool or type into a command stays in the
conversation. Ask the user to run `engram secret add <name>` in a terminal of their own: it asks for the value and hides
it. You see the names with `engram secret list` (no question finds them) and use one with
`engram secret run <name> -- <command>`, which puts it in that command's environment (`shop-mail` is `$SHOP_MAIL`; write
`VAR=<name>` to choose) and masks it in what the command prints. In single quotes, `sh -c '… "$SHOP_MAIL" …'`, or your
own shell expands the variable before the command runs. Do not print a value, and do not write it into a file. When the
user has already pasted one into the conversation, say that it stands there and should be made invalid and replaced.

**The slot marked as the recall key decides whether the page is ever found.** Write it as the problem
presents in the moment — the error text, the symptom — because that is what a later session will type.

A decision without what would reverse it is dogma. A deferral without a tripwire is a forgotten bug.
Record a refusal too: a "no" nobody wrote down gets proposed again. And save because something was
learned, never to fill a slot: "nothing worth keeping" is a valid answer.

Examples of a recall key that works: `reference/capture.md`.

---

## 4 · Continuity — across sessions

The arc is written by both of you: engram keeps what was touched and completed, and you write `did` and
`next` when asked. The superarc is derived from the arcs; nobody writes it.

### At session open

The session card is an instruction, not background. A long card can reach you as a preview
and the path of the file that holds all of it: read the file when `next` or its do-NOT lines are not
whole in the preview. Act on the card in this order:

1. **A `🚨 ENGRAM FAULT` line** means a part of engram itself is not working. `engram doctor` shows each
   fault's evidence and, under it, what to do: a command to run, where the cause is read, or that nothing
   needs running and when it clears. Where the repair is by hand, `engram doctor <fault-name>` writes the
   steps. Tell the user what it says, and while the fault stands do not read engram's silence as
   "nothing is known".
2. **`next`** is the previous session's instruction to you, and your first task. The **do-NOT** lines
   under it are that session's `avoid`: dead ends it already paid for.
3. **Every `[[name]]`** on the card — a decision, a deferral, the arc, the superarc — is an address. Open
   the one you need (section 2); do not search for it.
4. **Owed** lists promises still open across sessions, and **Mid-flight** work left unresolved, each
   with the page that holds it. `next` comes first; read these so you neither redo nor drop something
   already promised.
5. **Who else is here.** The card lists this project's live work claims. Run `engram work-list --project
   <project>` to see also the sessions that are live and have claimed nothing: "no claims yet" means they have not said what they
   are touching, not that they are idle. A `🚨 CONTENTION` line means two live sessions hold one file:
   tell the user before you touch it.

*"No arc from a previous session"* means no session in this project has written an arc yet, or the
last one did not close cleanly. An arc whose `next` was not authored still carries what that session
touched and completed: open the arc the card names and read those.

### At the first edit — claim it when another session is live here

    engram_work_claim(subsystem="<path>", claim="editing: <what you are doing to it>")

Alone in the project, skip the claim: nobody is there to read it. `subsystem` is the path of what you are touching. Start the line with what you are doing: editing,
reading, blocking, reviewing, refactoring, deleting.
Engram already records *that* you touched a file. A claim adds *why*, which is what lets the other
session decide whether to wait. Not at session open: you do not know yet what you will touch, and a
vague claim teaches everyone to ignore the list. `engram work-release --subsystem <path>` frees a file
you have finished with while the session goes on; the close frees the rest.

### When something lands

A `git commit` you make is recorded as a completion by itself, with the commit's subject as its note.
Call `engram_work_done` for what a commit cannot say: work that finished without one, or why it
mattered and what was ruled out (`problem`, `ruled_out`).

### When engram asks for the arc

The ask is one line on your next prompt after a commit — *arc: N completion(s) since you last wrote it*
— with the call. Answer it in that turn. An ask you leave unanswered comes back: once more on a prompt,
then once when you end a turn — that one time the turn goes on, and the ask arrives as feedback from the
hook that runs at the end of a turn (Claude Code shows the person a line that begins `Stop hook says:`).
It is the same ask, not a failure. The end of a turn is also where engram asks
after `engram_work_done`, with a draft of the arc to edit and send, and where it asks, once, a session
that changed files and finished nothing.

    engram_arc_so_far(session="<the id the ask prints; leave it out and engram infers it>",
                      did="<what this session was about — not a list of edits>",
                      next="<the one thing to do first, blocker first>",
                      avoid="<dead ends, each with its reason>",
                      also="<what else is owed>")

For a session that has no arc yet the tool also needs `priority` and `priority_source`, and names what is
missing.

- **`did` and `next` are yours.** Engram keeps what was touched and completed and never writes these
  two itself; a draft it shows you becomes the arc only when you send it. An instruction written by a
  machine under your name is one the next session cannot tell from a real one.
- **`next` is one instruction, blocker first.** It is what the next session does first.
- **`avoid` is the line nothing else can recover**: what was tried and killed is in no commit and no file.
- **When `did` and `next` still hold**, do not type them again: `confirm="did,next"` records that you
  checked. A slot you leave out is carried unchanged, but leaving it out cannot say you looked.
- **One paragraph per slot: a slot is read back only as far as its first blank line, so join paragraphs into one, or separate items with ` | `.**
- **The tool, not the shell.** Inside a double-quoted shell argument the shell runs your backticks before
  engram sees the text. With only a shell, put every slot in single quotes, or in a heredoc when the
  text itself holds a `'` (the quoted `'EOF'` is what keeps the shell out of it):

      engram arc-so-far --session <id> --next "$(cat <<'EOF'
      run `make lint` first — it's what blocks the rest
      EOF
      )"

The arc's other slots — `priority`, `tripwire`, `closes` — and what frames and threads are:
`reference/continuity.md`.

### At session close — nothing to run

When the terminal ends the session, or dies, the daemon closes it: it releases your work claims, writes
the conversation's page and seals the close. No command closes a session. If a session seems not to have
been kept, `engram doctor` says so, and `~/.engram/hooks.log` holds what failed.

---

## 5 · Advisor cards — a page offered while you work

Advisor cards are off unless the user has set `advisor_cards = true` in the store's `config.toml`. The
session card and the arc ask do not depend on it. With them on:

    💡 gotcha · <the situation> → <what to do> · because <why it matched> · [[page]]
       ↪ engram_ask(session='<id>') · <date> — the session that learned this

An advisor card offers a page from this project's history. Act on it or ignore it. Open `[[page]]`, or
the session on its `↪` line, only when you need more.

- **Ask first, then work.** Cards are matched against the question you are working on: your last
  `engram_ask`, or the user's prompt when a card was offered on it. Before your first `engram_ask` there
  is little to match, so the first tool calls of a session are usually silent, by design. Ask again when you switch
  tasks.
- **A page is offered once a session, and only this project's pages are offered.** `engram_ask` reaches
  every project. The absence of a card says nothing: ask.
- **`⟨provisional⟩`** on a card means the page was saved and never confirmed; **`⟨DECAYED — reverify⟩`**,
  that it was confirmed once and has since been edited or refuted. Check either against the code before
  you rely on it.
- **`engram used <page>`** when a card changed what you did. It records that the card worked.

---

## 6 · What looks like a failure and is not

- **A timeout on a write.** `TIMED OUT` means nobody saw the outcome. `engram_ask` for the page first, with the recall
  key you just wrote: if it is there, you are done; if it is not, save again. Never answer a timeout with `--force` on
  `engram save`: that flag overrides a duplicate refusal, so after a write that may have landed it is
  the one thing that makes the duplicate.
- **An update that does not show.** New hooks and tool descriptions reach the next session: on Claude
  Code both are read when a session starts. What a tool call or a command *does* is new at once.

---

## 7 · When the tools are not there

`engram_ask` and the other tools may be absent — a terminal without MCP, or a server that failed to
start. **Never dead-end.** Fall back to the CLI: `engram ask "<query>"` returns the same citations and
opens the same addresses. If `engram` is not on PATH either, say Engram is not installed and point at
`https://engram.is/install.sh` (Windows: `install.ps1`). Do not go on as though there were nothing to
recall.
