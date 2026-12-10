"""CLI: `ingest <drop>...` then `report --out <dir>`."""
from __future__ import annotations

import argparse
from pathlib import Path

from .db import connect
from .ingest import ingest_drop, load_schemas
from .report import load_dispositions, write_reports

DEFAULT_SCHEMAS = Path(__file__).resolve().parent.parent / "assignment-a-data" / "schemas"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m solution", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default="ledger.db", help="SQLite database file (default: ledger.db)")
    parser.add_argument("--schemas", type=Path, default=DEFAULT_SCHEMAS,
                        help="folder with <workflow>.json schemas and dispositions.csv")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="ingest one or more drop folders, in order")
    ingest.add_argument("drops", nargs="+", type=Path)
    report = commands.add_parser("report", help="write the five report files")
    report.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    conn = connect(args.db)
    if args.command == "ingest":
        schemas = load_schemas(args.schemas)
        for drop in args.drops:
            if not drop.is_dir():
                parser.error(f"not a folder: {drop}")
            for line in ingest_drop(conn, drop, schemas):
                print(line)
    else:
        write_reports(conn, args.out, load_dispositions(args.schemas / "dispositions.csv"))
        print(f"wrote 5 report files to {args.out}/")
    conn.close()


if __name__ == "__main__":
    main()
