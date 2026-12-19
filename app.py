"""Command-line entry point for the HCM-only GPS demo."""

import argparse
from pathlib import Path

import console
import load_demo


def main():
    console.enable_utf8()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load-test", help="Chạy demo hcm-all")
    load_demo.add_arguments(load)
    history = commands.add_parser("history", help="Mở lịch sử GPS")
    history.add_argument("--db", type=Path, required=True)
    history.add_argument("--port", type=int, default=8082)
    args = parser.parse_args()
    if args.command == "load-test":
        return load_demo.run(args, load)
    return load_demo.serve_history(args.db, args.port, history)


if __name__ == "__main__":
    raise SystemExit(main())
