"""Command line: ``flagsmith-doctor selftest``."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import __version__
from .api import DoctorAPIError, FlagsmithAdmin
from .selftest import Step, run_selftest

GREEN, RED, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="flagsmith-doctor",
        description="Check a self-hosted Flagsmith, explain problems in plain English, and fix what's safe.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--url",
        default=os.environ.get("FLAGSMITH_URL", "http://localhost:8000"),
        help="Your Flagsmith server (default: $FLAGSMITH_URL or http://localhost:8000)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    st = sub.add_parser("selftest", help="Run a live round trip: flip a test switch and send a test A/B result.")
    st.add_argument(
        "--environment",
        "-e",
        default=os.environ.get("FLAGSMITH_ENVIRONMENT"),
        help="Environment name or key to test in (default: the first one found)",
    )
    args = parser.parse_args(argv)

    # The SDK logs dropped A/B results only as a warning; Doctor explains it instead.
    logging.getLogger("flagsmith").setLevel(logging.ERROR)

    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    paint = (lambda code, text: f"{code}{text}{RESET}") if color else (lambda code, text: text)

    try:
        admin = FlagsmithAdmin(
            args.url,
            api_key=os.environ.get("FLAGSMITH_API_KEY"),
            email=os.environ.get("FLAGSMITH_EMAIL"),
            password=os.environ.get("FLAGSMITH_PASSWORD"),
        )
        env = admin.find_environment(args.environment)
    except DoctorAPIError as e:
        print(paint(RED, f"✗ {e}"))
        return 2

    print(paint(BOLD, "Flagsmith Doctor · live self-test"))
    print(paint(DIM, f"checking {args.url} · environment “{env.name}”\n"))

    def show(step: Step) -> None:
        mark = paint(GREEN, "✓") if step.ok else paint(RED, "✗")
        print(f"{mark} {step.title:<30} {paint(DIM, f'+{step.seconds:.1f}s')}")
        print(f"  {paint(DIM, step.detail)}")

    result = run_selftest(admin, env, on_step=show)
    print()
    print(paint(GREEN if result.ok else RED, ("Round trip works. " if result.ok else "Not yet. ") + result.summary))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
