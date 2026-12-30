"""THE canonical user-facing notices. One wording, many surfaces."""
from __future__ import annotations

#: The full statement. Rendered verbatim wherever there is room for it.
UNRECOVERABLE = (
    "Engram encrypts your store on this machine, before anything leaves it. "
    "That means we cannot read it — and we cannot recover it. "
    "If you lose your recovery phrase and no enrolled device remains, your store is gone "
    "permanently. No support request can undo that. Keep the phrase somewhere safe and offline."
)

#: The one-line form, for a status line or a terminal footer where the full text will not fit.
#: ⚠️ It must still carry BOTH halves — *we cannot read it* and *we cannot recover it*. A short form
#: that keeps only the reassuring half is exactly the softening this module exists to prevent.
UNRECOVERABLE_SHORT = (
    "Encrypted on this machine: we cannot read your store, and we cannot recover it. "
    "Lose the phrase and it is gone."
)

#: The sentence every surface must contain, in some form. The check that reads the surfaces greps for the
#: distinctive claim rather than the whole paragraph, so a surface may format it but not weaken it.
UNRECOVERABLE_KEY_CLAIM = "cannot recover"

LOST_PHRASE_STATE = (
    "None of your enrolled devices can decrypt this store any more. "
    "The data is unrecoverable — we never held a key to it. "
    "Your subscription is still active; you can cancel it from this page."
)
