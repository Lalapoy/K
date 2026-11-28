"""``k``: talk to K hands-free.

``k mail setup`` connects Gmail; ``k whatsapp link|install|status`` connects
WhatsApp (see docs/k/MESSAGING.md).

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
    if args[:1] == ["mail"]:
        sys.exit(_mail_main(args[1:]))
    if args[:1] == ["whatsapp"]:
        sys.exit(_whatsapp_main(args[1:]))
    if args[:1] == ["screen"]:
        from openjarvis.k.screen.server import main as screen_main

        sys.exit(screen_main(args[1:]))
    if args[:1] == ["tool"]:
        from openjarvis.k.runtools import main as tool_main

        sys.exit(tool_main(args[1:]))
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

    try:
        chat.main(args=args, prog_name="k", standalone_mode=True)
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception as exc:
        # Tell Owen what broke (spoken + WhatsApp on the next start), then
        # let launchd restart K.
        from openjarvis.k.report import report_crash

        report_crash(exc)
        raise


def _mail_main(args: list[str]) -> int:
    from openjarvis.k import mail

    if args[:1] != ["setup"]:
        print("Usage: k mail setup", file=sys.stderr)
        return 2
    try:
        address = mail.setup()
    except mail.MailError as exc:
        print(f"Not connected: {exc}", file=sys.stderr)
        return 1
    print(f"Connected {address}. K can read your inbox; sending needs your yes.")
    return 0


def _whatsapp_main(args: list[str]) -> int:
    from openjarvis.k import whatsapp
    from openjarvis.k.launch_agent import WHATSAPP_LABEL, install, status, uninstall

    action = args[0] if args else "status"
    if action == "daemon":
        phone = args[args.index("--phone") + 1] if "--phone" in args else ""
        return whatsapp.run_daemon(phone)
    if action == "link":
        if "--phone" not in args:
            print("Usage: k whatsapp link --phone <number with country code>",
                  file=sys.stderr)
            return 2
        phone = args[args.index("--phone") + 1]
        print("Starting the link. In WhatsApp on your iPhone: Settings > Linked "
              "Devices > Link a Device > 'Link with phone number instead', then "
              "type the code shown below. Ctrl-C when it says connected.")
        return whatsapp.run_daemon(phone)
    if action == "install":
        path = install(["whatsapp", "daemon"], label=WHATSAPP_LABEL)
        print(f"WhatsApp listener installed ({path}).")
    elif action == "uninstall":
        print("Removed." if uninstall(WHATSAPP_LABEL) else "Not installed.")
    elif action == "status":
        print(f"linked: {whatsapp.is_linked()}; listener: {status(WHATSAPP_LABEL)}")
    else:
        print("Usage: k whatsapp [link --phone N|install|uninstall|status]",
              file=sys.stderr)
        return 2
    return 0


__all__ = ["main"]


if __name__ == "__main__":  # used by the login agent: python -m openjarvis.k.cli
    main()
