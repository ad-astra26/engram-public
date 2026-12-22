# Core concepts

Engram is opinionated about honesty. A handful of ideas do most of the work. None of them are
complicated — they are just followed strictly, in places where most systems quietly cut a corner. The
first four are about **trust**; the last three are about **how memory is made and brought back**.

---

## 1. Provenance, not veracity

This is the foundation. **A sealed record proves that something was recorded, in a particular form, at
a particular time, and has not been altered since.** It does not prove the content is *true*.

The distinction sounds pedantic until you see what it prevents. Imagine a page that says "the payment
webhook retries three times." Sealing that page proves your agent genuinely wrote it down on a
specific day and that nobody has edited it since. It does **not** prove the webhook actually retries
three times — maybe it was two, maybe the code changed last week.

Engram never blurs this line. It is honest about what it can check (did we really record this, and is
the record intact?) and honest about what it cannot (is the world still like this?). Sold as a
"hallucination detector," a seal would be a lie. Used correctly, it attacks a specific, real problem:
**memory confabulation** — an agent being unsure whether an event it "remembers" actually happened.
With Engram, "show me the sealed record" becomes a check the agent can run on itself.

Every page also wears its evidence state openly:

- **`traced`** — someone checked this against reality (read the code, ran the test).
- **`inferred`** — reasoned, plausible, but not verified. The honest default.
- **`stale`** — it was checked once, but the thing it described has since moved.

Engram surfaces that state whenever it shows you a page. Nothing `inferred` is ever presented as
established fact.

---

## 2. Index-first recall (recall beats grep)

When you ask a question, Engram does **not** scan your whole store. It reads a single catalog — a
one-line summary of every page, organized by kind and project — picks the handful of pages that
actually answer, reads *only those*, and hands them back with citations to where each came from.

Compare that to plain `grep`. Grep drags back every file that mentions your search words — a haystack
of tens of thousands of tokens that something still has to read and sift. Engram reads one index,
opens the two or three pages that answer, and stops.

![Grep prints every matching line; Engram reads one index, then opens only the pages that answer — about 50% fewer tokens.](diagrams/recall-vs-grep.svg)

The payoff is measured, not asserted: on a real store, broad questions read on the order of **50%
fewer bytes** into the context window than the lines `grep -rin` prints — and that number is computed from
the actual command and printed, never a figure you are asked to take on faith.

There is a deeper idea underneath the speed. Instead of re-discovering knowledge from raw sources on
every question, Engram compiles what you have learned into an interlinked wiki *once*. So knowledge
**compounds**: the answer to "why did we do it this way?" is a page that already exists, not a search
you run again.

To keep this cheap as pages grow, Engram can split a sprawling page that covers many topics into
smaller focused ones, so a narrow question pulls a small precise answer instead of a giant page.

---

## 3. Decay by evidence (trust is derived, never stored)

Here is a trap almost every knowledge system falls into: it writes a trust score into the record. "This
page is 90% reliable." The moment the evidence underneath that page changes, the score is a lie — it
was frozen at the moment it was written, while the world kept moving. You end up with confident,
stale numbers: the worst kind.

Engram refuses to store trust. **A page's freshness and trustworthiness are worked out fresh, from the
evidence, every single time the page is read.** Nothing is cached that can rot. There are three signals
it derives:

- **Is it still true?** — from sealed vouching events, each bound to the *exact* text of the page. Edit
  the page and any prior vouch silently no longer applies; the page reverts to unverified. It cannot be
  faked by typing a date into the file.
- **What kind of knowing is this?** — an evidence-weighted spectrum, strongest wins: a page bound to a
  passing test, then one traced to a real source line, then one a human personally vouched for, then one
  corroborated by several independent pages, and finally plain reasoning. The rule that orders them is
  blunt and deliberate: **verifiable bytes outrank human memory, and human memory outranks inference.** A
  human vouch never outranks a checkable fact — memory and emotion make even a well-meaning person a
  fallible witness.
- **Did it ever actually help?** — a live count of the times a page was genuinely pulled into a session
  and used. This is derived from sealed usage events (each recall seals one), so it cannot be inflated by
  hand.

Crucially, **usage never inflates trust.** A page being popular does not make it correct; only evidence
raises its standing. And a page that nobody verifies and nobody uses sinks in rank and quietly archives
itself — it is never deleted. A future session can always re-open it on new evidence.

> **Symbol-first, and honest about it.** Trust here is *symbolic*: explicit rules over explicit
> evidence, worked out on every read — nothing learned, nothing you can't inspect. That approach comes
> straight from the production systems Engram descends from (see
> [where Engram comes from](lineage.md)). Separately, an **optional** embedding pass can suggest *latent
> links between pages* — a curation aid that helps you notice two pages belong together. It never
> touches recall and never overrides the evidence.

---

## 4. The sealed chain, and Bitcoin anchoring

Every page is hash-linked to the one before it, so your whole memory forms a single tamper-evident
**hash-chain**. Change one word in a month-old page and the chain visibly breaks — the alteration
cannot hide.

![Pages hash-chained in sequence; altering one breaks the link to it; the tip of the chain is timestamped into Bitcoin.](diagrams/sealed-chain.svg)

That catches casual tampering. To also catch a determined, wholesale rewrite (which could re-link every
hash consistently and look intact on its own), Engram periodically takes the tip of that hash-chain and
**anchors it into Bitcoin's timechain** — recording it against the most secure public clock there is. A
rewrite cannot reproduce a value that was already committed to Bitcoin days ago, so it gets caught.

And this loops right back to concept #1. Anchoring proves **when** a thing was recorded and that it has
not moved since — *provenance, never veracity*. It does not vouch that the content is correct. What it
buys you is **portable trust**: any future instance, even on a brand-new machine, can verify a memory's
authenticity and timestamp without having to trust the environment it is running in. That is the real
prize — continuity you can check, not just protection against a local intruder.

> Bitcoin anchoring is optional and **off by default**: it runs under the `full` profile
> (`engram config-set profile full`) with the `anchor` extra installed. The hash chain itself is always
> on; anchoring adds environment-independent proof of *when* something entered your memory.

---

## 5. How memory is made — captured, typed, linked

**Nothing depends on remembering to write things down.** Every session becomes a page when it ends,
turn by turn; if a session crashes, it is recovered the next time one starts. Trivial sessions are
skipped, and credentials are scrubbed before anything is written (see section 7).

On top of that raw record, your agent saves **typed pages** at the moment it learns something. Each kind
has fields it must fill, because a vague note is never found again:

| Kind | Holds | Found by |
|---|---|---|
| **gotcha** | the trap, the *tell* that you are about to hit it, the fix | what you are about to do |
| **fix** | the symptom as it presents, the root cause, what resolved it | pasting the error |
| **decision** | the verdict, and what would reverse it | the question you would ask before repeating it |
| **memory** | one durable fact, and the session it came from | the fact |
| **command** | what you were trying to do, and the command that worked | the intent |

There is one door for all of them — `engram save <kind>` on the command line, `engram_save` for your
agent — and it fills in everything that can be derived (name, date, project, provenance), so the author
supplies only judgement.

With a model configured, a background pass goes further: it splits each session into **frames** — closed
pieces of work, each with its problem and what closed it — turns the ones worth keeping into typed pages,
and joins frames from different sessions that worked the same problem into **threads**, keeping what was
tried and ruled out. See [Choosing a model](choosing-a-model.md).

---

## 6. Continuity — the right page at the right moment

A memory is only useful if it arrives when it matters. Engram has three moments:

- **When a session starts**, it shows state to act on: what the previous session in this project left as
  its next step, what earlier sessions promised and have not delivered, and work still in flight. Not a
  list of "maybe relevant" pages — at the start of a session, nobody knows yet what the work will be.
- **While you work**, the advisor matches the question you are working on — and, before a command or an
  edit, what you are about to do — against what is already known, and offers a page only when it clears
  a bar. Silence is the normal case. These offers are a setting, off unless you turn it on:
  `engram config-set advisor_cards true`.
- **When your agent asks** (`engram ask` / `engram_ask`), recall starts from an index and returns page
  names with one-line labels; the text of a page is a second, explicit step.

Search also learns the **question side**. When a question misses and the answer is then found another
way, the question is recorded against that page, so the next person who asks in those words finds it
directly. That is how a question about a "secret scanner" reaches a page about a "credential scanner".

Recall is **per project first**: what this project learned recently is nearest at hand. A page reaches
across projects by being genuinely general, not by default.

---

## 7. What gets in — and what never does

A memory that is searched into every future session is an attack surface, so Engram is strict about what
enters it:

- **Credentials never enter the store.** Every capture path runs the same scrubber. Automatic capture
  replaces a secret with the category of what was withheld (and says so); a deliberate save that carries
  one is refused.
- **Captured text is treated as data, not instructions.** Links inside a captured transcript are never
  turned into live links, and summaries are fenced as quotations — so a sentence smuggled into one
  session cannot reach a later one as a citation or a command.
- **The store stays on your machine.** It is owner-only, and never pushed or uploaded in plain text. Backups
  that leave the machine are encrypted and tamper-evident — and need their key, which you should copy
  somewhere safe once.

And what Engram does **not** protect against, said plainly: the live store is plain text on your disk.
Anything your own operating system can read, it can read.

---

## How it fits together

Sessions are captured automatically and distilled into typed, linked pages (section 5). They come back at the
moment they apply (section 6), filtered by what may enter memory at all (section 7). Every page's trust is derived live
from evidence (section 3), recall reads the index first (section 2), and everything is sealed into a tamper-evident chain
(section 4). The thread running through all of it is the rule from section 1: **prove provenance, be honest about
veracity.**

Next: see these ideas as commands in **[Everyday commands](commands.md)**, or wire them into your editor in
**[Using it in your editor](editors.md)**.
