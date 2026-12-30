"""Derived identity — the display name and avatar."""
from __future__ import annotations

import hashlib

#: Domain separation. A distinct label per derived artefact, so the display name can never coincide
#: with a key, an object id or the account id itself; the account id is derived with one too.
_PERSON = b"engram-display-identity-v1"

#: 256 adjectives x 256 nouns. Curated to be neutral and pronounceable: this is what a user reads
#: aloud to support, so it must not be embarrassing, ambiguous over the phone, or a slur in any
#: reading. Both lists are exactly 256 so a single byte selects one with no modulo bias.
ADJECTIVES = [
    "amber", "ancient", "arctic", "autumn", "azure", "boreal", "brave", "brisk", "bronze", "calm",
    "candid", "cobalt", "coral", "cosmic", "crimson", "crisp", "curious", "dapper", "daring", "dawn",
    "deep", "dense", "diligent", "distant", "dusty", "eager", "early", "earnest", "eastern", "electric",
    "elegant", "ember", "endless", "epic", "even", "fabled", "faint", "fair", "falling", "fearless",
    "feral", "fertile", "fierce", "final", "firm", "first", "flint", "fluent", "flying", "fond",
    "forest", "formal", "frank", "free", "fresh", "frosted", "gallant", "gentle", "genuine", "gilded",
    "glacial", "gleaming", "gliding", "golden", "grand", "granite", "grateful", "green", "hardy", "harbor",
    "hazel", "hidden", "high", "hollow", "honest", "humble", "ideal", "idle", "indigo", "inland",
    "iron", "ivory", "jade", "jolly", "keen", "kind", "lakeside", "lasting", "late", "lavender",
    "leafy", "level", "lively", "lofty", "lone", "long", "loyal", "lucid", "lunar", "lush",
    "magnetic", "marble", "marine", "meadow", "mellow", "merry", "mighty", "mild", "mindful", "misty",
    "modern", "modest", "moonlit", "mossy", "mountain", "narrow", "native", "neat", "nimble", "noble",
    "northern", "novel", "oaken", "obsidian", "ocean", "olive", "opal", "open", "orbital", "outer",
    "pacific", "painted", "pale", "patient", "peaceful", "pearl", "perfect", "petite", "pewter", "pine",
    "placid", "plain", "pleasant", "polar", "polished", "prairie", "precise", "prime", "prompt", "proud",
    "prudent", "pure", "quartz", "quick", "quiet", "radiant", "rapid", "rare", "raven", "ready",
    "real", "regal", "resolute", "restless", "rich", "rising", "river", "robust", "rolling", "rooted",
    "rosy", "royal", "ruby", "rugged", "runic", "rustic", "sable", "sacred", "sage", "sandy",
    "sapphire", "scarlet", "seaside", "second", "secret", "serene", "shaded", "sharp", "sheer", "shining",
    "silent", "silver", "simple", "sincere", "single", "skilled", "sleek", "slender", "smooth", "snowy",
    "soaring", "solar", "solemn", "solid", "sombre", "sound", "southern", "spare", "spirited", "spring",
    "square", "stable", "stark", "steady", "steel", "stellar", "stern", "still", "stone", "stormy",
    "stout", "straight", "strong", "sturdy", "subtle", "sudden", "summer", "sunlit", "sunny", "supple",
    "sure", "swift", "tall", "tangerine", "teal", "tender", "thankful", "thorough", "tidal", "tidy",
    "timber", "timely", "tireless", "topaz", "tranquil", "true", "trusty", "twilight", "umber", "unbent",
    "upland", "upper", "urban", "valiant", "valley", "vast",
]

NOUNS = [
    "acorn", "alder", "anchor", "antler", "arbor", "arrow", "ash", "aspen", "atlas", "aurora",
    "badger", "basin", "bay", "beacon", "beech", "bell", "birch", "bison", "bloom", "bluff",
    "boulder", "branch", "brook", "buffalo", "burrow", "cabin", "cairn", "camber", "canyon", "cardinal",
    "cascade", "cavern", "cedar", "chain", "chalk", "channel", "chart", "cliff", "cloud", "clover",
    "coast", "comet", "compass", "coral", "cove", "crane", "crater", "creek", "crest", "crocus",
    "crow", "current", "cypress", "dagger", "dale", "dawn", "delta", "dune", "eagle", "echo",
    "eddy", "elder", "elk", "ember", "estuary", "falcon", "fern", "field", "finch", "fjord",
    "flare", "flint", "forge", "fossil", "fountain", "fox", "gale", "garden", "gate", "geode",
    "glacier", "glade", "glen", "granite", "grove", "gull", "gully", "harbor", "harvest", "hawk",
    "haven", "hazel", "heather", "hedge", "heron", "hill", "hollow", "horizon", "ibis", "inlet",
    "iris", "island", "ivy", "jasper", "jetty", "juniper", "kestrel", "key", "kite", "knoll",
    "lagoon", "lake", "lantern", "larch", "lark", "ledge", "lily", "linden", "lodge", "lotus",
    "lynx", "magnet", "magnolia", "mallard", "maple", "marsh", "meadow", "mesa", "mill", "mist",
    "moor", "moraine", "moss", "moth", "mountain", "nebula", "nest", "nettle", "night", "north",
    "oak", "oasis", "orchard", "orbit", "osprey", "otter", "owl", "palm", "pass", "path",
    "peak", "pearl", "pebble", "pelican", "pier", "pike", "pine", "pinnacle", "plain", "plateau",
    "plover", "pond", "poplar", "prairie", "quarry", "quill", "rapids", "raven", "reed", "reef",
    "ridge", "rill", "river", "robin", "rook", "root", "rowan", "sable", "saddle", "sage",
    "sail", "sandbar", "sapling", "scarp", "sequoia", "shale", "shore", "shrike", "signal", "silo",
    "slate", "sleet", "slope", "solstice", "sparrow", "spire", "spring", "spruce", "squall", "stag",
    "star", "steppe", "stone", "stork", "strait", "stream", "summit", "sundial", "swallow", "swan",
    "sycamore", "talon", "tarn", "teal", "thicket", "thistle", "thorn", "thrush", "tide", "timber",
    "torrent", "tower", "trail", "tundra", "vale", "valley", "vane", "vault", "vector", "verge",
    "vessel", "vine", "vista", "vulture", "wagtail", "walnut", "warbler", "waterfall", "wave", "weald",
    "willow", "wind", "wing", "wolf", "woodland", "wren", "yarrow", "yew", "zenith", "zephyr",
    "abbey", "acre", "alcove", "altar", "amber", "anvil",
]


# 🚨 Asserted at import, because this went wrong once: the lists were 290 and 280, so entries 256+
# were UNREACHABLE — a single byte selects — while the docstring claimed 256 for no modulo bias. Dead
# vocabulary is invisible: the names look fine, the space is simply smaller than advertised.
assert len(ADJECTIVES) == 256 and len(set(ADJECTIVES)) == 256, "ADJECTIVES must be 256 distinct words"
assert len(NOUNS) == 256 and len(set(NOUNS)) == 256, "NOUNS must be 256 distinct words"


#: Domain separation for the ACCOUNT ID. Distinct from `_PERSON` above and from every `subkey`
#: purpose, so the account id cannot collide with a key, an object id or a display
#: name derived from the same seed.
_ACCOUNT_PERSON = b"engram-account-id-v1"

#: 26 base32 characters ≈ 130 bits — comfortably inside `ACCOUNT_ID_PATTERN`'s 8..64
#: and far beyond any collision concern, while staying short enough to read aloud.
ACCOUNT_ID_CHARS = 26


def account_id(seed: bytes) -> str:
    """THE ACCOUNT ID, DERIVED FROM THE RECOVERY SEED. Deterministic, forever."""
    if len(seed) != 32:
        raise ValueError(f"a recovery seed is 32 bytes, not {len(seed)}")
    import base64
    digest = hashlib.sha256(_ACCOUNT_PERSON + seed).digest()
    return base64.b32encode(digest).decode("ascii").lower()[:ACCOUNT_ID_CHARS]


def _digest(account_id: str) -> bytes:
    """The ONE hash every derived artefact reads from."""
    if not account_id:
        raise ValueError("no account id — refusing to derive an identity from nothing")
    return hashlib.sha256(_PERSON + account_id.encode("utf-8")).digest()


def display_name(account_id: str) -> str:
    """`amber-otter-4f2a91c3` — deterministic, stored nowhere, identical in every surface."""
    h = _digest(account_id)
    return f"{ADJECTIVES[h[0]]}-{NOUNS[h[1]]}-{h[2:6].hex()}"


def avatar_cells(account_id: str) -> list[list[bool]]:
    """An 8x8 MIRRORED grid, the shape Ethereum-style identicons use."""
    h = _digest(account_id)
    cells: list[list[bool]] = []
    for row in range(8):
        left = [bool((h[8 + row] >> bit) & 1) for bit in range(4)]
        cells.append(left + list(reversed(left)))
    return cells


def avatar_color(account_id: str) -> str:
    """The foreground colour, as `#rrggbb`."""
    h = _digest(account_id)
    r, g, b = (0x60 + (h[i] % 0xA0) for i in (16, 17, 18))
    return f"#{r:02x}{g:02x}{b:02x}"


def avatar_svg(account_id: str, *, size: int = 64) -> str:
    """The dashboard's rendering. Inline SVG — no request, no tracking, no external asset."""
    cells, color = avatar_cells(account_id), avatar_color(account_id)
    unit = size / 8
    rects = "".join(
        f'<rect x="{c * unit:.3f}" y="{r * unit:.3f}" width="{unit:.3f}" height="{unit:.3f}"/>'
        for r, row in enumerate(cells) for c, on in enumerate(row) if on)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 {size} {size}" role="img" aria-label="{display_name(account_id)}">'
            f'<rect width="{size}" height="{size}" fill="#161b22"/>'
            f'<g fill="{color}">{rects}</g></svg>')


def avatar_text(account_id: str) -> str:
    """The terminal's rendering — the SAME grid in block characters."""
    return "\n".join("".join("██" if on else "  " for on in row) for row in avatar_cells(account_id))
