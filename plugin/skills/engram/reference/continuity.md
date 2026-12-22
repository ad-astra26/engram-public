# Continuity — the arc's other slots, frames and threads

The skill covers `did`, `next`, `avoid`, `also` and `confirm`. The rest:

- **`priority`** is `high`, `low` or `deferred`. It sorts what is owed across a project's sessions. If
  nearly everything is `high`, the field stops meaning anything.
- **`priority_source`** is `stated` when the user said it and `inferred` when it is your reading. A stated
  priority outranks your judgement; do not pass your own inference off as stated.
- **`tripwire`** is required when the priority is `deferred`: the condition that makes it must-do. A
  deferral with no tripwire is a task that never happens.
- **`closes`** names earlier arcs whose `next` this session kept. It is a claim, not a proof.

On an existing arc every slot is optional. For a session that has no arc yet the tool also needs `priority`
and `priority_source`, beside `did` and `next`, and names what is missing.

## Frames and threads

**Frames and threads** are derived; nobody writes them. A frame is what happened in one finished piece of
work, a thread is one subject across sessions. They appear at each CHECKPOINT — a context compaction, or
about 6 MB more of the session's record — and at session end; the piece of work still in flight is held
back until the next one. So frames can appear in the middle of a session, and the piece you are working
on now is not among them.
