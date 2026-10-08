"""Create an account for cloud mode (docs/CLOUD_MODE.md), for example the first administrator.

The password is typed twice in the terminal; it is never read from arguments or the environment
and never printed. Run it where the API runs, with the same configuration.
"""

from __future__ import annotations

import argparse
import getpass
import json

from backend.core.errors import DomainError
from backend.services.accounts import create_account


def main(argv=None, *, sessions=None, settings=None, read_password=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--role", choices=("user", "admin"), default="user")
    parser.add_argument("--plan", help="Plan id (default: STUDIO_DEFAULT_PLAN).")
    arguments = parser.parse_args(argv)
    if sessions is None:
        from backend.core.database import make_engine, make_session_factory
        from backend.core.settings import Settings

        settings = settings or Settings()
        sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()), settings=settings)
    password = read_password("Senha: ")
    if read_password("Repita a senha: ") != password:
        print(json.dumps({"created": False, "error": "PASSWORD_MISMATCH"}))
        return 2
    try:
        with sessions.begin() as session:
            # The operator vouches for the address: accounts created here need no confirmation link.
            user = create_account(session, arguments.email, password, role=arguments.role,
                                  plan=arguments.plan or (settings.default_plan if settings else "free"),
                                  verified=True)
            result = {"created": True, "id": str(user.id), "email": user.email, "role": user.role}
    except DomainError as error:
        print(json.dumps({"created": False, "error": error.code}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
