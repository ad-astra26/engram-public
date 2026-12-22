# Capture — writing a page that will actually be found

## The recall key decides whether the page is ever found

Each kind has one slot that is searched for: `tell` on a gotcha, `intent` on a command, `symptom` on a fix,
`remember` on a memory, `question` on a decision or a deferral, `ask` on an infra fact. Write it as the
problem presents in the moment, because that is, almost literally, what a later session will type.

- ✅ `tell: AttributeError: 'Type' object has no attribute 'requires_session', mid-session, MCP only`
- ❌ `tell: a version problem` — true, and unfindable.
- ✅ `intent: push a branch when the remote rejects the hook` — what you were trying to do.
- ❌ `intent: git push --no-verify origin HEAD` — the flags you ended with, which nobody searches for.

For a decision or a deferral, write the `question` as what a session types on its way to the mistake —
*"turn the cache back on"* — not as history — *"what did we decide about the cache"*. Nobody asks about
history on their way to repeating it. Several phrasings, separated by ` | `.
