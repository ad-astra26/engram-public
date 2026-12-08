# Capture — writing a page that will actually be found

## The test a page must pass

> **Would a future session otherwise re-derive this?**

If no, do not write it. Specifically **do not** capture: what the repo already records, what only
matters inside this conversation, or a restatement of an existing page — **refine that page instead**.

## Choosing the kind

| kind | for | required slots |
|---|---|---|
| `gotcha` | a trap that cost time | `trap`, `tell`, `fix` |
| `command` | an invocation that took a fight to get right | `intent`, `run` |
| `system` | how something works | free-form body |

## `tell` is the field that decides whether the page is ever found

`tell` is **how the problem presents in the moment** — the error text, the symptom, the thing you
noticed. It is, almost literally, what a future session will type into `ask`.

- ✅ `tell: AttributeError: 'Type' object has no attribute 'requires_session', mid-session, MCP only`
- ❌ `tell: a version problem` — true, and unfindable.

The same logic makes `intent` the probe for a `command`: you search for *what you were trying to do*,
not for the flags you eventually used.

## Write it at the moment

Capture when the thing is still in front of you. A page written an hour later loses the `tell` — by
then you remember the *fix*, which is the half you no longer need.

## Honesty

`--origin claude|maker|joint` is a **provenance claim**. Do not reflexively credit the user for your
own idea, and do not over-credit yourself. Attribution is honest in both directions or it is noise.


## A timeout is not a failed write

`TIMED OUT` means the command was **killed mid-flight**, not that it refused. The work may have
completed. `engram ask` for the page before doing anything else, and **never** answer a timeout with
`--force`: that flag exists to override a *duplicate refusal*, so using it after a write that may
have landed is the one action that reliably creates the duplicate.

Measured live 2026-08-25: a write timed out at 120 s and the page existed at similarity 1.00.
