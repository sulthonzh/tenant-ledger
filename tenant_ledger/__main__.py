import argparse
import json
import sys

from . import config
from .db import init_db, make_engine, make_sessionmaker
from .service import provision_firm


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tenant_ledger", description="Tenant Ledger management commands")
    sub = parser.add_subparsers(dest="command", required=True)
    provision = sub.add_parser(
        "provision", help="create a firm and print its API keys (shown once)")
    provision.add_argument("name")
    provision.add_argument(
        "--support", action="store_true", help="also issue a support (read-only) key")
    args = parser.parse_args(argv)

    engine = make_engine(config.DATABASE_URL)
    init_db(engine)
    try:
        result = provision_firm(make_sessionmaker(engine), args.name,
                                with_support=args.support)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
