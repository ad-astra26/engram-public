# Choosing a model

Short version: **Engram needs no AI model to be useful.** Installing, capturing sessions, saving pages,
asking questions, the hints offered while you work, linting, sealing and exporting all run with no model
and no API key. A model adds a layer on top: it turns raw sessions into structured knowledge in the
background.

---

## What works with no model

Out of the box (`engram init`'s default `minimal` profile):

- **Every session is captured** — recorded as a page, turn by turn, at the end of the session (and
  recovered after a crash).
- **Pages your agent saves** — gotchas, fixes, decisions, memories, commands — are typed, linked and
  sealed exactly the same way.
- **Recall** (`engram ask`) and **session-start continuity** — all retrieval, no model. The published
  recall figure (at least 50% fewer bytes than `grep` prints for the same question) is measured with no
  model at all.
- **Pages offered while you work** — no model either, but off out of the box. Turn them on with
  `engram config-set advisor_cards true`.
- **Integrity and trust** — the hash chain, `verify-chain`, the evidence-derived trust of every page.
- **Lint, backups, OKF export.**

---

## What a model adds

With a model configured, a background daemon does work that needs reading and judgement. None of it is
on the path you wait for — it runs between and after sessions:

- **Session frames** — a long session is split by meaning into closed pieces of work: the problem, what
  closed it (or "unresolved, and why"), and the exact turns where it happened.
- **Typed pages from frames** — a frame worth keeping becomes a gotcha, fix, command or infra page, so
  lessons your agent never stopped to save are still kept.
- **Threads** — frames from different sessions that worked on the same problem are joined, with what was
  tried and ruled out along the way.
- **Summaries and clusters** — prose for groups of related pages, and drafted pages for commands that
  repeatedly failed and then worked.

Without a model these layers simply do not form; nothing else degrades.

---

## Turning it on

The model layer is opt-in, so nothing costly starts by accident:

```bash
engram config-set profile full        # enables the model, embeddings and Bitcoin anchoring
```

Two of those three need packages the installer does not bring: the text encoder that runs on your machine
(`embeddings`) and the client for the Bitcoin timestamp (`anchor`). Add them with engram itself, so they land in the
Python engram runs on:

```bash
engram extras add embeddings anchor   # or one of them; `engram extras` shows what is installed
```

`engram update` adds them to the new version again. The encoder's package is built from source on your machine, so it
needs a C/C++ compiler and several minutes (about eight on two processor cores, measured in December 2026); the
command says both before it starts. Without these packages nothing breaks: the daily seal is made
without a Bitcoin stamp, and the work the encoder helps with falls back to matching words.

`engram ask` always matches words, with the encoder or without it. The encoder is used beside it: by
`engram suggest-links` when you run it, and in background work to repair a missed question and to join
frames into threads.

Engram talks to any **OpenAI-compatible** endpoint (`/v1/chat/completions` and `/v1/models`). The
default is Ollama's cloud.

**Getting a key.** With an Ollama account, create one at <https://ollama.com/settings/keys>. What it costs is on
Ollama's own page, <https://ollama.com/pricing>; prices change, so they are not repeated here. Our own figure, for
scale: on the machine Engram is developed on, one full working day of this background work was counted by the
provider as 0.17 USD (December 2026, model `deepseek-v4.1-flash`). Engram's default limit for a day allows about
half of that work (*A limit for the day*, below).

**Where the key goes.** Into `~/.engram/secrets.toml`:

```toml
[llm]
api_key = "…"
```

That file is machine-scoped and is never part of your store. It is where the background worker reads the key, and
the worker makes nearly all the calls.

A key in an environment variable is read too: `OLLAMA_CLOUD_API_KEY`, or `OLLAMA_API_KEY`, the name Ollama's own
pages use (Engram uses that one only when the address is Ollama's own, so an Ollama key is never sent to another
provider). But a variable exported in a shell reaches only the commands typed in that shell. The worker is started
by the system and does not see it, and `engram doctor` then says *the key is in this shell only*.

To see whether it works, run `engram doctor` and read its `model` row. It says whether the model is on, where the
key was found (or every place it was looked for), and whether a call has been answered yet. `engram doctor` never
calls the model: the row shows the outcome of the worker's own calls, so until the worker has had model work to do
it reads "no call has been made yet". The worker makes a one-word call of its own only to re-check a failure older
than 15 minutes, or before it moves to a newer version of a retired model.

Turning a session into **frames** is the heaviest thing the model does, and it has its own switch, off by default:

```bash
engram config-set frames_enabled true
```

The `model` row says which way that switch stands.

**A local model** (for example [Ollama](https://ollama.com) on your own machine) keeps everything on your
machine. Point Engram at it with one command:

```bash
engram config-set llm.base_url http://localhost:11434/v1
```

Any service that speaks the OpenAI chat format works the same way: give its address as far as `/v1`.
`engram config-set llm.base_url https://ollama.com/v1` returns to the default. The address is kept in this
machine's own settings, `~/.engram/config.toml`, and not in the store: it names a program on this machine.

Then give it any placeholder key in `~/.engram/secrets.toml`. A local server ignores it, but Engram makes no call
without one:

```toml
[llm]
api_key = "local"
```

The default tiers name hosted models, so also name models your local server has (the tiers are explained just
below):

```bash
engram config-set llm.heavy <model>
engram config-set llm.light <model>
```

Models are chosen per **tier**: `light` for short judgements, `heavy` for framing and drafting. Each is
an ordered list, and the first model your provider actually serves is used:

```bash
engram config                                               # every setting, its value, its default, and what it does
engram config-set llm.heavy deepseek-v4.1-flash             # the heavy tier: one model
engram config-set llm.heavy deepseek-v4.1-flash,gemma4:31b  # or several, tried in order
```

A setting that lives in a section of the config file is named `<section>.<key>`, as above. The file itself
(`config.toml` in your store) can also be edited by hand.

Two safeguards are built in: when a configured model is retired by the provider, Engram moves only to a
newer version of the **same** model line, and says so; and every call carries an output cap, so a run-away
answer fails instead of silently burning tokens.

---

## What it may spend

Two limits stand in front of every call to a model.

**A limit for the day.** `llm_tokens_per_day` (350,000 unless you change it) is the most tokens Engram sends and
receives in one day. When it is used up nothing more is sent that day: the work waits in its queue, and
`engram doctor` says so in the worker's row.

While the limit is spent, or a function of your own refuses, no attempt is counted and the work waits. Otherwise
each session gets three attempts at being split into frames, and each frame three at becoming a page; after a
third attempt that produced nothing, Engram no longer tries it. `engram doctor` then shows a row `given-up`, with
the cause of each attempt. `engram reframe --given-up --reason "<why>"` gives all of them another round, for
example after an outage.

**A question of your own.** If your key is shared with other work, or you want a rule Engram does not have, name a
function of your own. Engram asks it before each paid call. Write the file first (below): the command checks
that it exists, and wants its whole path.

```bash
engram config-set llm_before_call ~/engram_limits.py:ask
```

```python
import datetime


def ask(*, op, purpose, model, tokens_in, tokens_out):
    """Nothing returned allows the call. A text refuses it, and the text is the reason."""
    if purpose == "background" and 8 <= datetime.datetime.now().hour < 18:
        return "background work waits until the evening"
```

It is told the operation (`op`), whether somebody waits for the answer (`purpose` is `person` or `background`), the
model, an estimate of the input tokens and the most tokens the answer may have. It may also return a function;
Engram calls that one after the call with the input and output tokens really used, or with `None, None` when the
call failed. If your function cannot be loaded or raises an error, the call is **not** sent, and `engram doctor`
names the setting and the file. To take it out again: `engram config-set llm_before_call ""`.

After a refusal Engram does not ask again for 15 minutes for calls of the same purpose, so a refusal of background
work never stops a call somebody waits for. The refused work stays in its queue, and the worker's row in
`engram doctor` shows the reason your function gave and when it is asked again.

The setting is kept in this machine's own file (`~/.engram/config.toml`) and is never synced, because it names code
to run. A copy written into a store's settings is ignored.

---

## Which should I pick?

- **Just want recall and continuity, zero setup:** stay on the default. You are not missing the core.
- **Want the structured layer and full privacy:** run a model locally. Slower on a laptop is fine — the
  work happens in the background.
- **Want the best quality and accept sending session text to a provider:** use a hosted model with a key.

Whichever you choose, you can change it later. What is already captured stays as it is.
