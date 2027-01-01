# Security

## Reporting a vulnerability

Please report security issues privately, not in a public issue: use GitHub's **"Report a vulnerability"**
(the Security tab of this repository). We aim to acknowledge a report within a few days and will keep
you informed while we fix it.

## What Engram protects, and what it does not

**Protects against**

- **A leak or a push.** The store is local, owner-only (`0700`/`0600`, re-asserted by the daemon), and never
  pushed or uploaded in plain text.
- **Credentials entering memory.** Every capture path runs one scrubber. Automatic capture replaces a
  detected secret with its category and says so; a deliberate save that carries one is refused. A value stored with
  `engram secret` is taken out of whatever is recorded afterwards, unless it is short or one plain word.
- **Stored prompt injection.** Captured transcript text is treated as data: its links never become live
  links, and summaries are fenced as quotations, so text smuggled into one session cannot reach a later
  one as a citation or an instruction.
- **Tampering with history.** Pages and events are sealed in an append-only hash chain; `engram
  verify-chain` detects an alteration. With Bitcoin anchoring on, even a consistent wholesale rewrite is
  caught against the anchored roots.
- **Altered backups.** Backups are encrypted and tamper-evident (AES-256, Encrypt-then-MAC); a flipped bit
  is refused on restore, never silently decrypted.

**Does not protect against**

- **The machine itself.** The live store is plain text on disk, and the keys that read it live on the same
  machine. Anything your operating system — or someone with your user account — can read, it can read.
- **Disk-image theft** on a machine without full-disk encryption. Use your OS's disk encryption.
- **Truth.** A seal proves *when* something was recorded and that it was not changed — never that it is
  correct.

## Keys you should know about

- `~/.engram/backup.key` encrypts your backups. **Copy it somewhere safe, off the machine, once.** Without
  it, every backup is permanently unreadable.
- `~/.engram/secret.key` opens what you stored with `engram secret`. No backup holds it: **copy it somewhere safe too.**
- `~/.engram/secrets.toml` holds API keys, owner-only, and is never part of the store.
