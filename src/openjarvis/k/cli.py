"""``k``: talk to K hands-free.

Equivalent to ``jarvis chat --wake``, after making sure K's persona is in
place. Any ``jarvis chat`` option can be passed through, e.g. ``k -m <model>``
or ``k --no-wake`` to press Enter to talk instead of using the wake word.
``k agent install`` keeps K listening in the background at login (macOS).
"""

from __future__ import annotations

import sys

import click


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["agent"]:
        from openjarvis.k.launch_agent import main as agent_main

        sys.exit(agent_main(args[1:]))
    from openjarvis.k.persona import ensure_k_persona

    try:
        ensure_k_persona()
    except OSError as exc:  # read-only home etc. -- K still works, just generic
        click.echo(f"Could not write K's persona: {exc}", err=True)
    try:
        from openjarvis.k.defaults import ensure_k_defaults

        ensure_k_defaults()
    except OSError as exc:
        click.echo(f"Could not update K's settings: {exc}", err=True)

    if "--no-wake" in args:
        args = [a for a in args if a != "--no-wake"]
        if "--voice" not in args:
            args.append("--voice")
    elif "--wake" not in args:
        args.append("--wake")

    from openjarvis.cli.chat_cmd import chat

    chat.main(args=args, prog_name="k", standalone_mode=True)


__all__ = ["main"]


if __name__ == "__main__":  # used by the login agent: python -m openjarvis.k.cli
    main()
