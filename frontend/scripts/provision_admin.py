"""Create (or promote) the platform's first super_admin.

There is deliberately no HTTP route for this and no default account: a fresh
deployment has NO administrator until someone with shell access to the server
runs this script.

    python scripts/provision_admin.py --email you@example.org
    python scripts/provision_admin.py --email you@example.org --generate
    python scripts/provision_admin.py --email existing@example.org --promote

The password is taken from, in order: the PROVISION_ADMIN_PASSWORD environment
variable, a hidden interactive prompt, or `--generate` (a random one, printed
once to your terminal). It is never accepted as a command-line argument, because
arguments end up in shell history and process listings.

The new account lives in the default tenant. Change the password at first login
(POST /api/auth/password) if you generated it.
"""
from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth.service import AuthError, AuthService  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.db.sql import init_db, session_scope  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True, help="the administrator's email address")
    parser.add_argument("--name", default="", help="display name (defaults to the email's local part)")
    parser.add_argument("--generate", action="store_true", help="generate a random password and print it once")
    parser.add_argument("--promote", action="store_true",
                        help="make an EXISTING account a super_admin (its password is left unchanged)")
    args = parser.parse_args()

    settings = get_settings()
    init_db()
    service = AuthService(settings)

    password = ""
    generated = False
    if not args.promote:
        if args.generate:
            password = secrets.token_urlsafe(18)
            generated = True
        else:
            password = os.environ.get("PROVISION_ADMIN_PASSWORD", "")
            if not password:
                password = getpass.getpass("New administrator password: ")
                if password != getpass.getpass("Repeat password: "):
                    print("Passwords do not match.", file=sys.stderr)
                    return 1

    db = session_scope()
    try:
        user = service.provision_super_admin(
            db, args.email, password, args.name, promote_existing=args.promote,
        )
    except AuthError as exc:
        print(f"Could not provision administrator: {exc.message}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(f"super_admin ready: {user.email} (user_id {user.user_id}, tenant {user.tenant_id})")
    if generated:
        print(f"Generated password (shown once, change it after first sign-in): {password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
