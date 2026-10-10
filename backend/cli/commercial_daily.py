"""Retention maintenance: reports only unless both --execute and the deletion flag are enabled."""

import argparse
import json

from backend.core.database import make_engine, make_session_factory
from backend.core.settings import Settings
from backend.services.mail import MailQueue
from backend.services.retention import run_daily
from storage import create_storage


def main(argv=None, *, settings=None, sessions=None, storage=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Apply the enabled policy to registered synthetic/new objects",
    )
    args = parser.parse_args(argv)
    settings = settings or Settings()
    sessions = sessions or make_session_factory(
        make_engine(settings.database_url.get_secret_value())
    )
    storage = storage or create_storage(settings)
    result = run_daily(
        sessions,
        settings,
        storage,
        notify=MailQueue(settings) if settings.email_enabled else None,
        dry_run=not args.execute,
    )
    print(json.dumps({"dry_run": not args.execute, **result}, sort_keys=True))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
