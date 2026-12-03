import argparse
import sys

from . import __version__

COMMANDS = ["archive", "backup", "restore", "doctor", "setup", "stats"]


def main(argv=None):
    p = argparse.ArgumentParser(prog="mozuk", description="Offline memory layer for Claude Code")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for c in COMMANDS:
        sub.add_parser(c)
    args = p.parse_args(argv)
    print(f"mozuk {args.cmd}: not implemented yet", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
