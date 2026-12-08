# Changelog

## 0.2.0 — first public release

- **Capture:** every session becomes a page at its end, and a crashed session is recovered at the next
  start. Typed pages — gotcha, fix, decision, memory, command, infra, deferred, secret — through one
  authoring door (`engram save` / `engram_save`) that requires each kind's fields.
- **Continuity:** each session closes with its arc (what it was about, what to do next); a per-project
  page derives what is still owed; session start leads with both.
- **Recall:** index-first `engram ask`, returning page names with labels and text on request; a context
  graph that records the question side; per-project and recent first.
- **The advisor:** pages offered on a prompt or before a tool call, when the work matches; runs in its own
  supervised process and says when it is absent.
- **Trust and integrity:** evidence-derived trust (verified · source authority · used); an append-only
  hash chain with typed sidechains; optional Bitcoin anchoring via OpenTimestamps.
- **Optional model layer:** session frames, cross-session threads, distilled pages — on any
  OpenAI-compatible endpoint, local or hosted, with per-tier model choice and an output cap on every call.
- **Safety:** one credential scrubber on every capture path; captured text defanged; owner-only store;
  encrypted, tamper-evident backups.
- **Interop:** `engram export --okf` writes an Open Knowledge Format v0.1 bundle; `engram bootstrap` seeds
  a store from existing `CLAUDE.md` / `MEMORY.md` notes.
- **Install:** one-command installers for Linux, macOS and Windows; `engram doctor` reports every part.
