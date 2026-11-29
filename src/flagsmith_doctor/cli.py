"""Command line: ``flagsmith-doctor check``, ``report`` and ``selftest``."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import asdict

from . import __version__
from .api import DoctorAPIError, FlagsmithAdmin
from .checks import AMBER, GREEN, RED, build_context, run_checks, verdict
from .selftest import Step, run_selftest

COLORS = {RED: "\033[31m", AMBER: "\033[33m", GREEN: "\033[32m", "unknown": "\033[90m"}
DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"
DOT = {RED: "●", AMBER: "●", GREEN: "●", "unknown": "○"}
WORD = {RED: "Needs fixing", AMBER: "Worth a look", GREEN: "Healthy", "unknown": "Couldn't check"}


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
    ck = sub.add_parser("check", help="Run every check and print the report card.")
    ck.add_argument("--json", action="store_true", help="Print the results as JSON.")
    ck.add_argument("--evidence", "-v", action="store_true", help="Also show how Doctor knows each result.")
    rp = sub.add_parser("report", help="Open the report card page in your browser.")
    rp.add_argument("--port", type=int, default=8765, help="Port on this computer (default 8765)")
    rp.add_argument("--no-open", action="store_true", help="Don't open the browser.")
    fx = sub.add_parser("fix", help="Show what a fix will do, and apply it once you approve.")
    fx.add_argument("fix_id", choices=["login", "storage", "network", "database"])
    fx.add_argument("--yes", "-y", action="store_true", help="Approve without asking.")
    un = sub.add_parser("undo", help="Undo a fix Doctor applied.")
    un.add_argument("fix_id", choices=["login", "storage", "network", "database"])
    un.add_argument("--yes", "-y", action="store_true", help="Undo without asking.")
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

    api_key = os.environ.get("FLAGSMITH_API_KEY")
    email = os.environ.get("FLAGSMITH_EMAIL")
    password = os.environ.get("FLAGSMITH_PASSWORD")
    if not api_key and not (email and password) and sys.stdin.isatty():
        # First run without settings: ask, like the Flagsmith sign-in page would.
        import getpass

        print(paint(DIM, f"Sign in to your Flagsmith at {args.url} (or set FLAGSMITH_API_KEY)."))
        email = email or input("Email: ").strip()
        password = password or getpass.getpass("Password: ")
    try:
        admin = FlagsmithAdmin(args.url, api_key=api_key, email=email, password=password)
        if args.command == "check":
            return _check(admin, args, paint)
        if args.command in ("fix", "undo"):
            return _fix(admin, args, paint)
        if args.command == "report":
            from .web import serve

            serve(admin, port=args.port, open_browser=not args.no_open)
            return 0
        env = admin.find_environment(args.environment)
    except DoctorAPIError as e:
        print(paint(COLORS[RED], f"✗ {e}"))
        return 2
    return _selftest(admin, env, args, paint)


def _check(admin: FlagsmithAdmin, args, paint) -> int:
    results = run_checks(build_context(admin))
    head, sub = verdict(results)
    if args.json:
        print(json.dumps({"verdict": head, "summary": sub, "checks": [asdict(r) for r in results]}, indent=2))
        return 1 if any(r.status == RED for r in results) else 0

    print(paint(BOLD, "Flagsmith Doctor") + paint(DIM, f" · checked {args.url}\n"))
    worst = RED if any(r.status == RED for r in results) else AMBER if any(r.status == AMBER for r in results) else GREEN
    dots = " ".join(paint(COLORS[r.status], DOT[r.status]) for r in results)
    print(f"Ready to go live?  {paint(BOLD + COLORS[worst], head)}   {dots}")
    print(paint(DIM, sub) + "\n")
    for r in results:
        print(f"{paint(COLORS[r.status], DOT[r.status])} {paint(BOLD, r.shown_title)}  {paint(COLORS[r.status], WORD[r.status])}")
        print(f"  {r.line}")
        if r.status in (RED, AMBER):
            if r.fix:
                print(paint(DIM, f"  Doctor can fix this once you approve: flagsmith-doctor fix {r.fix}"))
            for i, s in enumerate(r.steps, 1):
                print(paint(DIM, f"  {i}. {s}"))
        if args.evidence:
            for e in r.evidence:
                print(paint(DIM, f"  · {e}"))
        print()
    print(paint(DIM, "Run `flagsmith-doctor selftest` to test a real switch flip and A/B result end to end."))
    return 1 if any(r.status == RED for r in results) else 0


def _fix(admin: FlagsmithAdmin, args, paint) -> int:
    from .fixes import FixError, apply_fix, plan_fix, undo_fix, undo_warning

    try:
        ctx = build_context(admin)
        if args.command == "undo":
            print(paint(COLORS[AMBER], "  ! " + undo_warning(args.fix_id, ctx)))
            if not args.yes and input("Undo it? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return 0
            print(paint(COLORS[GREEN], "✓ " + undo_fix(args.fix_id, ctx)))
            return 0
        plan = plan_fix(args.fix_id, ctx)
        print(paint(BOLD, plan.title) + paint(DIM, "  · nothing changes until you say so\n"))
        print(plan.summary + "\n")
        for ch in plan.changes:
            print(f"  {ch.label}: {paint(DIM, ch.before)} → {paint(COLORS[GREEN], ch.after)}")
        if plan.preview:
            print("\n  " + plan.preview_label)
            for line in plan.preview:
                print("    " + paint(COLORS[GREEN] if line.startswith("+") else COLORS[RED] if line.startswith("-") else DIM, line))
        print("\n  Stays the same: " + "; ".join(plan.same))
        print("  " + plan.time)
        if plan.downtime:
            print(paint(COLORS[AMBER], "  ! " + plan.downtime))
        print(paint(DIM, "\n" + "\n".join("  " + line for line in plan.tech.splitlines()) + "\n"))
        if not args.yes:
            answer = input("Approve this fix? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("Nothing changed.")
                return 1
        print(paint(DIM, "Fixing…"))
        print(paint(COLORS[GREEN], "✓ " + apply_fix(plan, ctx)))
        print(paint(DIM, f"Undo any time with: flagsmith-doctor undo {plan.id}"))
        return 0
    except FixError as e:
        print(paint(COLORS[RED], f"✗ {e}"))
        return 1


def _selftest(admin: FlagsmithAdmin, env, args, paint) -> int:
    print(paint(BOLD, "Flagsmith Doctor · live self-test"))
    print(paint(DIM, f"checking {args.url} · environment “{env.name}”\n"))

    def show(step: Step) -> None:
        mark = paint(COLORS[GREEN], "✓") if step.ok else paint(COLORS[AMBER], "!") if step.warn else paint(COLORS[RED], "✗")
        print(f"{mark} {step.title:<30} {paint(DIM, f'+{step.seconds:.1f}s')}")
        print(f"  {paint(DIM, step.detail)}")
        for e in step.evidence:
            print(paint(DIM, f"  · {e}"))

    result = run_selftest(admin, env, on_step=show)
    print()
    color = {"ok": GREEN, "almost": AMBER, "broken": RED}[result.level]
    print(paint(COLORS[color], f"{result.headline} {result.summary}"))
    return 1 if result.level == "broken" else 0


if __name__ == "__main__":
    sys.exit(main())
