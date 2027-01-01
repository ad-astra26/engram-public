"""A stored secret leaves the store in two ways, and neither shows it: into one program's environment
(`run`), or onto the clipboard of a person at a terminal (`copy`).
"""
from __future__ import annotations

import base64
import os
import shutil
import signal
import subprocess
import sys
import threading

#: What stands where a program printed a secret it was given.
MASK = b"[stored secret]"


#: What a shell answers for a program that is not there. `run` answers with the program's own code, so this is not one of ours.
NOT_STARTED = 127


class NotAPerson(RuntimeError):
    """Nobody sits at this terminal, so a value may not go to a clipboard."""


def _mask(source, sink, values: list[bytes]) -> None:
    """Pass a program's output on as it comes, every value masked. What could be the beginning of one waits
    for the rest. When nobody reads any more, the program's pipe is closed, so it ends as it would in a
    plain `program | head`.
    """
    import re
    values = sorted(values, key=len, reverse=True)         # where two begin alike, the longer one is the one that stands there
    one = re.compile(b"|".join(map(re.escape, values)) or b"(?!)")
    held, more = b"", True
    try:
        while more:
            chunk = source.read1(65536)
            held, more, out = held + chunk, bool(chunk), b""
            while True:
                wait = max((n for v in values for n in range(1, min(len(v), len(held) + 1)) if held.endswith(v[:n])), default=0) if more else 0
                m = one.search(held)
                if not m or m.start() >= len(held) - wait:
                    break
                out, held = out + held[:m.start()] + MASK, held[m.end():]
            out, held = out + held[:len(held) - wait], held[len(held) - wait:]
            if out:
                while out:                                 # unbuffered: nothing is left to fail when the sink is closed
                    out = out[sink.write(out):]
    except OSError:                                        # silent-ok: the reader has gone or its disk is full, as in any pipe
        source.close()


def run(command: list[str], secrets: dict[str, str]) -> int:
    """Start `command` with `secrets` in its environment and return its exit code. At a terminal the
    program has the terminal to itself; where its output is read by something else (an agent, a log),
    the values in it are masked.
    """
    from engram.secrets_at_rest import spellings
    values = sorted({s.encode("utf-8") for v in secrets.values() for s in spellings(v) if len(s) >= 4}, key=len, reverse=True)
    sys.stdout.flush()
    sys.stderr.flush()
    pipes = {name: None if os.isatty(fd) else subprocess.PIPE for name, fd in (("stdout", 1), ("stderr", 2))}
    program = shutil.which(command[0]) or command[0]
    try:
        child = subprocess.Popen([program, *command[1:]], env={**os.environ, **secrets}, **pipes)
    except OSError as exc:
        print(f"engram secret: {exc}", file=sys.stderr)
        return NOT_STARTED
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl-C is the program's to answer
    ended = signal.signal(signal.SIGTERM, lambda *_: child.terminate())   # ending this ends the program that has the secret
    try:
        readers = [threading.Thread(target=_mask, args=(getattr(child, name), os.fdopen(os.dup(fd), "wb", 0), values))
                   for name, fd in (("stdout", 1), ("stderr", 2)) if pipes[name]]
        for t in readers:
            t.start()
        for t in readers:
            t.join()
        code = child.wait()
    finally:
        signal.signal(signal.SIGINT, before)
        signal.signal(signal.SIGTERM, ended)
    return code if code >= 0 else 128 - code


def copy(value: str) -> None:
    """Put `value` on the clipboard of the person at this terminal: the system's own tool where there is
    one, else the terminal's clipboard sequence, which also works over ssh.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise NotAPerson("copy works only for a person at a terminal; a program takes `engram secret run <name> -- <command>`")
    tools = [["pbcopy"]] if sys.platform == "darwin" else [["clip"]] if os.name == "nt" else \
        [["wl-copy"]] if os.environ.get("WAYLAND_DISPLAY") else [["xclip", "-selection", "clipboard"]] if os.environ.get("DISPLAY") else []
    for tool in tools:
        if shutil.which(tool[0]):
            subprocess.run(tool, input=value.encode("utf-16-le" if os.name == "nt" else "utf-8"), check=True,
                           stdout=subprocess.DEVNULL)
            return
    sys.stdout.write(f"\033]52;c;{base64.b64encode(value.encode('utf-8')).decode('ascii')}\a")
    sys.stdout.flush()
