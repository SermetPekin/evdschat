"""`evdschat` command line: app, setup, login, update and saved-indicator refresh."""

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from evdschat import __version__, paths
from evdschat.evds import update

COMMANDS = {"app", "notebook", "setup", "login", "status", "update", "refresh-saved", "prune-runs"}
APP_SCRIPT = Path(__file__).resolve().parent / "app" / "dashboard.py"


def _add_range(parser: argparse.ArgumentParser, default_start: date) -> None:
    parser.add_argument("--start", type=date.fromisoformat, default=default_start, help="YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, default=date.today(), help="YYYY-MM-DD (default: today)")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evdschat", description="Ask about the Turkish economy with CBRT EVDS data.")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")
    app = commands.add_parser("app", help="Open the dashboard in your browser.")
    app.add_argument("--port", type=int, default=None)
    app.add_argument(
        "--host", default="127.0.0.1",
        help="Address to listen on (default: this computer only). Others on your network could use your API keys if exposed.",
    )
    nb = commands.add_parser("notebook", help="Open the Jupyter-style research notebook window in your browser.")
    nb.add_argument("--port", type=int, default=None)
    nb.add_argument(
        "--host", default="127.0.0.1",
        help="Address to listen on (default: this computer only). Others on your network could use your API keys if exposed.",
    )
    commands.add_parser("setup", help="Store API keys and connect TCMB discovery.")
    commands.add_parser("login", help="Sign in to TCMB series discovery (EVDS MCP).")
    commands.add_parser("status", help="Show where settings live and what is configured.")
    update_parser = commands.add_parser("update", help="Export specified EVDS series to CSV.")
    update_parser.add_argument(
        "--series", nargs="+", metavar="CODE",
        help="One or more EVDS series codes to export (1–12).",
    )
    _add_range(update_parser, date(2010, 1, 1))
    update_parser.add_argument("--output", type=Path, default=None, help="Output directory (default: <home>/data)")
    refresh = commands.add_parser("refresh-saved", help="Recalculate every saved indicator (for cron/schedulers).")
    _add_range(refresh, date(2010, 1, 1))
    prune = commands.add_parser("prune-runs", help="Remove old cached run directories under data/indicator_runs/.")
    prune.add_argument("--keep", type=int, default=3, help="Number of newest runs to keep per indicator (default: 3)")
    prune.add_argument("--dry-run", action="store_true", help="Show what would be removed without deleting files")
    return parser


def _update(args) -> int:
    output = args.output or paths.data_dir()
    try:
        summary = update(args.start, args.end, output, codes=args.series)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Update failed: {exc}", file=sys.stderr)
        return 1
    print(summary.to_string(index=False))
    print(f"\nCSV files saved to {output.resolve()}")
    return 0


def _app(args, *, start_page: str = "search") -> int:
    command = [sys.executable, "-m", "streamlit", "run", str(APP_SCRIPT), f"--server.address={args.host}"]
    if args.port:
        command.append(f"--server.port={args.port}")
    # Pin the resolved home so the app reads the same .env, tokens and data as this command.
    env = {**os.environ, "EVDSCHAT_HOME": str(paths.home()), "EVDSCHAT_START_PAGE": start_page}
    try:
        return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 0


def _status() -> int:
    from evdschat.config import status
    from evdschat.providers import PROVIDERS

    current = status()
    mark = {True: "ok", False: "missing"}
    provider_label = (
        f"{PROVIDERS[current.ai_provider].label} ({current.ai_model})"
        if current.ai_provider in PROVIDERS
        else f"{current.ai_provider} (unsupported)"
    )
    print(f"Settings folder : {current.home}")
    print(f"EVDS API key    : {mark[current.evds_key]}")
    print(f"AI provider     : {provider_label}")
    print(f"AI API key      : {mark[bool(current.ai_key)]}")
    print(f"TCMB discovery  : {'connected' if current.tcmb_connected else 'not connected'}")
    print(f"Seasonal adj.   : {'ready (demetrapy + Java)' if current.seasonal is None else 'unavailable — ' + current.seasonal}")
    if not current.ready:
        if current.evds_ready:
            print("\nDirect EVDS mode is ready (Formula playground, evdschat.calc, saved indicators).")
            print("Run `evdschat setup` or `evdschat login` when you also want AI + TCMB MCP search.")
        else:
            print("\nRun `evdschat setup` (or configure keys in `evdschat app`) to finish setup.")
    return 0 if current.ready else 1


def _prune_runs(args) -> int:
    from evdschat.saved import prune_runs

    try:
        summary = prune_runs(keep=args.keep, dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        print(f"Prune failed: {exc}", file=sys.stderr)
        return 1
    verb = "Would remove" if args.dry_run else "Removed"
    size_kb = summary.freed_bytes / 1024
    size_label = f"{size_kb / 1024:.2f} MB" if size_kb >= 1024 else f"{size_kb:.1f} KB"
    extra = f" · skipped {summary.skipped} unreadable" if summary.skipped else ""
    print(f"{verb} {summary.removed} old run(s) ({size_label}); kept {summary.kept}{extra}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Backward compatible: `evdschat --start ...` still runs the CSV update.
    if not argv or (argv[0] not in COMMANDS and argv[0] not in {"-h", "--help", "-V", "--version"}):
        argv = ["update", *argv]
    args = _parser().parse_args(argv)
    paths.load_env()
    if args.command == "app":
        return _app(args, start_page="search")
    if args.command == "notebook":
        return _app(args, start_page="notebook")
    if args.command == "setup":
        from evdschat.config import run_setup
        return run_setup()
    if args.command == "login":
        from evdschat.evds_mcp import login
        return login()
    if args.command == "status":
        return _status()
    if args.command == "refresh-saved":
        from evdschat.saved import refresh_all
        return refresh_all(args.start, args.end)
    if args.command == "prune-runs":
        return _prune_runs(args)
    return _update(args)
