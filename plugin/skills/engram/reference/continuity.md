# Continuity — carrying knowledge across sessions and projects

## The objects, and the question each answers

| Object | Answers | Written |
|---|---|---|
| **arc** | *what did this session do, and what is owed next?* | at close |
| **superarc** | *what is the shape of this project over time?* | derived from arcs |
| **frames** | *what happened inside one session?* | derived from the transcript |
| **threads** | *what happened in this subsystem across sessions?* | derived from frames |
| **decisions** | *why is it this way, and what would reverse it?* | at the moment of deciding |
| **DEFERRED** | *what was knowingly postponed, and what flips it?* | at the moment of postponing |

## At session open

1. Read what is **owed** — it is the previous session telling you what it could not finish.
2. **`engram work-list` — read it, do not just run it.** Two sessions on one subsystem is a real and
   recurring collision, and on 2026-08-25 the ledger reported it correctly for hours while neither
   session looked. Note both sections: claimed files, and `👀 live, no claims yet` — a session holding
   no claims has not said what it is touching *yet*.
   Claim at your **first edit** of a subsystem, not at session open: at open you do not know yet, and
   a vague claim is noise that teaches everyone to ignore the ledger.
3. Check `DEFERRED` **before** building near a subsystem it names. A tripwire that has already been
   met turns a deferred item into a must-do, and finding that out afterwards is the expensive order.

## At session close

```
engram arc-so-far --did "<what this session actually did>" \
                  --next "<the ONE next thing, blocker first>" \
                  --priority high|low|deferred --priority-source stated|inferred
```

- **`next` is singular and blocker-first.** It is the first line the next session reads; a list of
  five is a list of none.
- **`--priority-source stated`** means the user said so; **`inferred`** means you concluded it. Do not
  launder your own inference as a stated priority.
- **`--tripwire` is required for `deferred`** — a deferral with no condition that flips it is not a
  decision, it is forgetting with extra steps.

## Decisions

A decision record without **what would reverse it** is dogma, not a decision. Record your own errors
too: a ledger of only good decisions is a brochure, and it is useless for re-opening a question on
evidence weeks later.
