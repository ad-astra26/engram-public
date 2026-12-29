# Where Engram comes from

Engram was not designed in isolation. It grew up alongside three other projects by the same team, and
ideas have moved in both directions the whole time: patterns proven in one were carried into the others,
and Engram itself became the memory all of them are built with.

---

## The family

**[Titan AI](https://iamtitan.tech)** — sovereign AI beings: a fleet of self-learning AI entities, each
with its own on-chain identity and its own timechain, running identical code.

**[Mnemosyne](https://getmnemosyne.com)** — a self-learning knowledge agent for regulated organisations,
built to stay breach-proof even if the model itself is compromised.

**[aimate](https://aimatehq.com)** — a managed, always-on personal AI mate for professionals: continuous
memory, a tool workshop it builds for itself, on isolated per-user infrastructure.

---

## What Engram took from them

- **Trust worked out from evidence, never stored** — the `verified` / `source_authority` / `used` axes
  come from Mnemosyne's evidence graph.
- **The sealed chain** — the typed chain topology (a genesis chain plus procedural, episodic, ideation,
  milestone and attestation sidechains) and the rule that anchoring proves *provenance, not veracity*
  come from the timechain work in Titan and Mnemosyne.
- **The engineering discipline** — every claim must have a test that dies when the code is sabotaged; the
  wiring check that refuses code nothing calls; ledgers of findings and of knowingly-deferred work, each
  with the condition that re-opens it. These were hardened in Mnemosyne and Titan first.
- **The build ledger** — every decision states what it promises, and what is built is derived from
  proofs rather than typed by hand. That came from aimate.

## What went back

Engram is the memory the other three are developed with. Every working session in each of them is
captured into Engram, and what one project learned — a trap, a fix, a decision and its reasons — is
recalled when another project is about to hit the same thing. On the store this page was written from,
as counted on 8 December 2026, that is **3,950 pages from aimate, 707 from Mnemosyne and 429 from
Titan**, alongside Engram's own.

The patterns Engram refined along the way — session continuity, the typed authoring door, recall that
starts from the question rather than the answer's words — flow back into those projects through the same
memory.

---

## Others we build on

Engram's retrieval model is **Andrej Karpathy's "LLM Wiki"**: read a small index first, open only the
pages it points to, answer with citations, and let knowledge compound instead of being rediscovered.
Its on-disk format converges with **Google's Open Knowledge Format**, so `engram export --okf` produces a
bundle any OKF tool can read. Full credits, including community extensions, are in
[ATTRIBUTION.md](https://github.com/ad-astra26/engram-public/blob/main/ATTRIBUTION.md).
