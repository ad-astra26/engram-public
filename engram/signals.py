"""Which evidence may be RANKED on, and who has to produce it."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

#: How the evidence comes into existence. The whole rule turns on this axis.
AUTOMATIC = "automatic"   #: a machine writes it on the product path; nobody can forget
DECLARED = "declared"     #: a person or agent must stop and say it — and measurably does not

MODES = (AUTOMATIC, DECLARED)

RANKING_READERS: dict[str, str] = {
    "advise/ledger.py::used_pages":
        "the set `patterns.score` and `daemon.adjudicate` test membership in — a page in it counts "
        "as the card having worked",
    "advise/ledger.py::edge_evidence":
        "the same derivation in one pass, handed straight to `context_store.rank_answers` on the "
        "advisor's hot path, `advise/core.py`",
    "advise/ledger.py::offered_edges":
        "the denominator of the suspicion an edge carries",
    "advise/ledger.py::offered_by_pattern":
        "the numerator of a pattern's score in `patterns.score`",
    "axes.py::rebuild":
        "folds attest/refute into the trust axes every card is ranked by",
    "axes.py::note_event":
        "the incremental half of the same fold, one event at a time",
    "axes.py::rebuild_cocite":
        "derives the co-citation groups that set link ORDER",
    "links.py::_cocite_from_chain":
        "the same groups, read at query time",
}

#: The modules a ranking reader can live in. Read for the derivation; a missing one is a FAILURE.
RANKING_MODULES = ("advise/ledger.py", "advise/core.py", "patterns/__init__.py", "axes.py",
                   "links.py")


@dataclass(frozen=True)
class Signal:
    """One event kind and HOW IT COMES INTO EXISTENCE. Whether it is ranked on is DERIVED."""

    kind: str
    mode: str
    why: str

    def __post_init__(self) -> None:
        if self.mode not in MODES:                # fail closed: an unclassified mode is not a mode
            raise ValueError(f"{self.kind}: mode {self.mode!r} is not one of {MODES}")


#: 🚨 THE DECLARATION, and it carries exactly ONE fact per row: who produces this evidence. Every
#: event kind a ranking module compares is here or `undeclared()` reports it.
SIGNALS: tuple[Signal, ...] = (
    Signal("offer", AUTOMATIC,
           "The advisor seals one every time it surfaces a card — the denominator of every rate in `funnel`."),
    Signal("pull", AUTOMATIC,
           "OBSERVED: a command that actually ran and read the page, DERIVED from sealed offers and "
           "cites rather than reported."),
    Signal("acted", AUTOMATIC,
           "OBSERVED: the card's claim was watched happening. Sits BESIDE the declared count in `funnel`, "
           "never summed with it."),
    Signal("use", DECLARED,
           "DECLARED by an agent typing `engram used`, which no hook, skill or MCP tool calls. It may be "
           "REPORTED — `funnel` names it `used_declared` — and may not be RANKED on: self-reported signal is "
           "never summed with observed signal or ranked on."),
    Signal("cite", AUTOMATIC,
           "Sealed by `cmd_ask` for every page an answer used; the `used` axis and the co-citation groups "
           "are both derived from it."),
    Signal("attest", AUTOMATIC,
           "Written by `engram attest` and folded by the daemon into the trust axes."),
    Signal("refute", AUTOMATIC,
           "`daemon.py` appends one whenever an attestation is contradicted. Keyed on the PRODUCER, never "
           "on the count: a kind with zero records can be correct, and a rule reading the count would send "
           "a session at healthy code."),
    Signal("rename", AUTOMATIC,
           "Sealed by the rename path so an attestation made under a former name still attests the page "
           "it was made about."),
)

_BY_KIND = {s.kind: s for s in SIGNALS}


def by_kind(kind: str) -> Signal | None:
    return _BY_KIND.get(kind)


def ranked_kinds(package: Path) -> dict[str, list[str]]:
    """`{kind: [the ranking readers that compare it]}` — DERIVED from the source, never declared."""
    out: dict[str, list[str]] = {}
    for where, kinds in _reader_kinds(package).items():
        for kind in kinds:
            out.setdefault(kind, []).append(where)
    return out


def violates(kind: str, package: Path) -> bool:
    """THE RULE, in one line: a signal someone must remember may not be ranked on."""
    sig = _BY_KIND.get(kind)
    return bool(sig and sig.mode == DECLARED and kind in ranked_kinds(package))


def violations(package: Path) -> dict[str, list[str]]:
    """`{kind: [readers]}` for every DECLARED signal an order is computed from."""
    ranked = ranked_kinds(package)
    return {k: v for k, v in ranked.items() if violates(k, package)}


def _reader_kinds(package: Path) -> dict[str, set[str]]:
    """`{"<module>::<function>": {kinds it compares}}` for the declared ranking readers."""
    out: dict[str, set[str]] = {}
    for decl in RANKING_READERS:
        mod, _, fn = decl.partition("::")
        path = package / mod
        if not path.is_file():
            out[f"<missing module {mod}>"] = set()
            continue
        src = path.read_text(encoding="utf-8")
        node = _function_named(src, fn)
        if node is None:
            out[f"<missing function {decl}>"] = set()
            continue
        out[decl] = _kinds_in(node, _module_constants(src))
    return out


def _function_named(source: str, name: str) -> ast.AST | None:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _module_constants(source: str) -> dict[str, str]:
    """`OFFER = "offer"` and friends, so a compare against a constant is seen as what it is."""
    consts: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    consts[t.id] = node.value.value
    return consts


def _kinds_in(tree: ast.AST, consts: dict[str, str]) -> set[str]:
    """Every string compared against a `.kind` attribute inside this tree."""
    def _literal(node: ast.AST) -> set[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name) and node.id in consts:
            return {consts[node.id]}
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            out: set[str] = set()
            for e in node.elts:
                out |= _literal(e)
            return out
        return set()

    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not (isinstance(node.left, ast.Attribute) and node.left.attr == "kind"):
            continue
        for comparator in node.comparators:
            found |= _literal(comparator)
    return found


def undeclared(package: Path) -> dict[str, list[str]]:
    """`{kind: [modules that read it]}` for every kind a ranking module compares and nothing declares."""
    out: dict[str, list[str]] = {}
    for rel in RANKING_MODULES:
        path = package / rel
        if not path.is_file():
            out.setdefault(f"<unreadable module {rel}>", []).append(rel)
            continue
        src = path.read_text(encoding="utf-8")
        for kind in _kinds_in(ast.parse(src), _module_constants(src)):
            if kind not in _BY_KIND:
                out.setdefault(kind, []).append(rel)
    return out
