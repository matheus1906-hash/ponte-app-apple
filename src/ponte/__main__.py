"""Ponto de entrada.

`python -m ponte` abre a interface; `python -m ponte [--demo] <comando>` usa a CLI.
"""

import sys

CLI_COMMANDS = {"devices", "apps", "ls", "pull", "push", "--version", "-h", "--help"}


def main() -> int:
    args = sys.argv[1:]
    if any(a in CLI_COMMANDS for a in args):
        from ponte.cli import main as cli_main

        return cli_main(args)
    from ponte.gui.app import run

    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
