"""the recovery phrase: the one thing standing between a lost laptop and a lost decade."""
from __future__ import annotations

import hashlib
import os

#: 32 bytes of seed. The X25519 keypair is derived from it, so this is the entire secret — anyone
#: holding it can read the vault, which is exactly why it is written down and never transmitted.
SEED_BYTES = 32

#: Characters per group when the phrase is written out. Short groups are easier to transcribe and to
#: check against paper without losing your place.
_GROUP = 4

#: How many checksum characters ride along. 4 Base32 chars = 20 bits ≈ 1 in a million that a typo
#: slips through — enough that "it decoded" means "you typed it right", cheap enough to write down.
_CHECK_CHARS = 4


from engram.sync.bip39_wordlist import INDEX, WORDS


class BadPhrase(ValueError):
    """The phrase is malformed or fails its checksum — almost always a transcription error."""


class PhraseNotConfirmed(Exception):
    """A vault founding was attempted without confirming the phrase is saved."""


#: BIP39: 24 words carry 256 bits of entropy plus an 8-bit checksum = 264 bits = 24 x 11.
WORD_COUNT = 24
_BITS_PER_WORD = 11
_CHECKSUM_BITS = SEED_BYTES * 8 // 32          # 8 bits for a 32-byte seed, per BIP39


def encode(seed: bytes) -> str:
    """Seed -> the 24 BIP39 words a human writes down."""
    if len(seed) != SEED_BYTES:
        raise BadPhrase(f"a seed is {SEED_BYTES} bytes, not {len(seed)}")
    checksum = hashlib.sha256(seed).digest()[0] >> (8 - _CHECKSUM_BITS)
    bits = int.from_bytes(seed, "big") << _CHECKSUM_BITS | checksum
    total = SEED_BYTES * 8 + _CHECKSUM_BITS
    words = [WORDS[(bits >> (total - _BITS_PER_WORD * (i + 1))) & 0x7FF]
             for i in range(total // _BITS_PER_WORD)]
    return " ".join(words)


def decode(phrase: str) -> bytes:
    """The phrase -> the seed, or `BadPhrase`."""
    words = phrase.replace("\n", " ").replace("-", " ").lower().split()
    if len(words) != WORD_COUNT:
        raise BadPhrase(
            f"a recovery phrase is {WORD_COUNT} words; that one has {len(words)}")

    unknown = [w for w in words if w not in INDEX]
    if unknown:
        raise BadPhrase(
            f"not in the recovery wordlist: {', '.join(unknown[:3])}. Check it against what you "
            f"wrote down — every word is one of 2048 and the first four letters identify it.")

    bits = 0
    for w in words:
        bits = (bits << _BITS_PER_WORD) | INDEX[w]
    checksum = bits & ((1 << _CHECKSUM_BITS) - 1)
    seed = (bits >> _CHECKSUM_BITS).to_bytes(SEED_BYTES, "big")

    if hashlib.sha256(seed).digest()[0] >> (8 - _CHECKSUM_BITS) != checksum:
        raise BadPhrase(
            "that recovery phrase failed its checksum — it is almost certainly a typo, or two words "
            "swapped. Check it against what you wrote down; your data is fine.")
    return seed


#: how many words the confirmation asks for, by position.
CONFIRM_WORDS = 3


def confirm_positions(word_count: int, k: int = CONFIRM_WORDS) -> list[int]:
    """`k` distinct 1-based positions to ask for, chosen freshly each time."""
    import secrets
    if word_count < k:
        return list(range(1, word_count + 1))
    return sorted(secrets.SystemRandom().sample(range(1, word_count + 1), k))


def check_positions(phrase: str, positions: list[int], typed: str) -> bool:
    """Do the typed words match the phrase at those positions? Case- and space-insensitive."""
    words = phrase.split()
    want = [words[i - 1].lower() for i in positions if 1 <= i <= len(words)]
    got = [w.strip().lower() for w in typed.replace(",", " ").split()]
    return bool(want) and got == want


def new_phrase() -> tuple[bytes, str]:
    """A fresh seed and its phrase. The ONLY place a recovery seed is minted."""
    seed = os.urandom(SEED_BYTES)
    return seed, encode(seed)


def _keypair(seed: bytes):
    import nacl.bindings as b
    return b.crypto_box_seed_keypair(seed)       # (public, secret), deterministic in the seed


def public_key(seed: bytes) -> bytes:
    """The public half — enrolled as a keyring member, so the keyring is sealed to it like any device."""
    return _keypair(seed)[0]


def secret_key(seed: bytes) -> bytes:
    """The secret half. Derived on demand and never stored: the paper IS the storage."""
    return _keypair(seed)[1]
