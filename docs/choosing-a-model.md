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
- **Recall** (`engram ask`), **session-start continuity**, and **pages offered while you work** — all
  retrieval, no model. The published recall figure (at least half the bytes `grep` would print) is
  measured with no model at all.
- **Integrity and trust** — the hash chain, `verify-chain`, the evidence-derived trust of every page.
- **Lint, backups, OKF export.**

---

## What a model adds

With a model configured, a background daemon does work that needs reading and judgement. None of it is
on the path you wait for — it runs between and after sessions:

- **Session frames** — a long session is split by meaning into closed pieces of work: the problem, what
  closed it (or "unresolved, and why"), and the exact turns where it happened.
- **Typed pages from frames** — a frame worth keeping becomes a gotcha, fix or decision page, so lessons
  your agent never stopped to save are still kept.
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

Engram talks to any **OpenAI-compatible** endpoint (`/v1/chat/completions` and `/v1/models`). The
default is Ollama's cloud. The key is read from the environment variable `OLLAMA_CLOUD_API_KEY`, or
from `~/.engram/secrets.toml`:

```toml
[llm]
api_key = "…"
```

That file is machine-scoped and is never part of your store.

**A local model** (for example [Ollama](https://ollama.com) on your own machine) keeps everything on your
machine. Point Engram at it, and give it any placeholder key — a local server ignores it, but Engram makes
no call without one:

```bash
export ENGRAM_LLM_BASE_URL=http://localhost:11434/v1
export OLLAMA_CLOUD_API_KEY=local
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

## Which should I pick?

- **Just want recall and continuity, zero setup:** stay on the default. You are not missing the core.
- **Want the structured layer and full privacy:** run a model locally. Slower on a laptop is fine — the
  work happens in the background.
- **Want the best quality and accept sending session text to a provider:** use a hosted model with a key.

Whichever you choose, you can change it later. What is already captured stays as it is.
