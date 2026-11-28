"""``k``: talk to K hands-free.

Equivalent to ``jarvis chat --wake``, after making sure K's persona is in
place. Any ``jarvis chat`` option can be passed through, e.g. ``k -m <model>``
or ``k --no-wake`` to press Enter to talk instead of using the wake word.
"""

from __future__ import annotations

import sys

import click


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    from openjarvis.k.persona import ensure_k_persona

    try:
        ensure_k_persona()
    except OSError as exc:  # read-only home etc. -- K still works, just generic
        click.echo(f"Could not write K's persona: {exc}", err=True)

    if "--no-wake" in args:
        args = [a for a in args if a != "--no-wake"]
        if "--voice" not in args:
            args.append("--voice")
    elif "--wake" not in args:
        args.append("--wake")

    from openjarvis.cli.chat_cmd import chat

    chat.main(args=args, prog_name="k", standalone_mode=True)


__all__ = ["main"]
