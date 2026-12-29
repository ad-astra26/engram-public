# Contributing

Thanks for looking. Engram is small enough to read and strict about a few things; this page says which.

## Before you start

- Read [ARCHITECTURE.md](ARCHITECTURE.md) — the module map and the principles the code follows.
- For anything bigger than a fix, open an issue first so we can agree on the shape.

## Setting up

```bash
git clone https://github.com/ad-astra26/engram-public && cd engram-public
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[secrets]" pytest
pytest tests
```

The tests never touch your own store: they run in a temporary home with `ENGRAM_PERSIST=off` (no
background service) and no model. Do the same when you try things by hand:

```bash
HOME=$(mktemp -d) ENGRAM_PERSIST=off engram init
```

## What a good change looks like

- **One change, one claim.** Say in one sentence what is now true that was not before.
- **A test that fails without it.** Write the test first and watch it fail; a test that cannot fail proves
  nothing. Drive the real `engram` command where you can, rather than constructing internals by hand.
- **No second copy of a fact.** If the change needs a list, a rule or a format that already exists
  somewhere, use that one.
- **Say it when something fails.** No bare `except: pass`; an error is logged, reported, or carries a
  comment saying why it may stay quiet.
- **No model on the core path.** Capture, recall and integrity must keep working with no API key.
- **No user data in the repo.** Never commit a store, a key or a config with real paths.

## Reporting bugs

Open an issue at https://github.com/ad-astra26/engram-public/issues. Include `engram --version`, your OS and Python
version, the command, and what `engram doctor` prints. Read what you paste first: an error's text can name one of
your files, and the page is public.

## Security

Please do not open a public issue for a vulnerability — see [SECURITY.md](SECURITY.md).

By contributing you agree that your contributions are licensed under the Apache-2.0 license.
