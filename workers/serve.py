"""Start a Celery worker for one machine role: ``python -m workers.serve cpu``.

The role decides which queues are consumed (including the legacy names kept during the
transition) and which task modules are imported, so images and compose files only name a role.
"""

import os
import sys

from workers.queue import ROLE_QUEUES


def command(role: str) -> list[str]:
    if role not in ROLE_QUEUES:
        raise SystemExit(f"Unknown worker role. Use one of: {', '.join(ROLE_QUEUES)}")
    return [
        sys.executable, "-m", "celery", "-A", "workers.celery_app:app", "worker",
        "-Q", ",".join(ROLE_QUEUES[role]), f"--hostname={role}@%h",
        "--loglevel=WARNING", "--concurrency=1", "--prefetch-multiplier=1",
        "--without-gossip", "--without-mingle",
    ]


def main(argv: list[str]) -> None:
    if len(argv) != 1:
        raise SystemExit("Usage: python -m workers.serve <role>")
    arguments = command(argv[0])
    os.environ["STUDIO_WORKER_ROLE"] = argv[0]
    os.execv(arguments[0], arguments)


if __name__ == "__main__":
    main(sys.argv[1:])
