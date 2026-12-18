"""
Minimal authentication.

This platform had no authentication at all. It was added because application
analytics is meaningless without a stable identity to attribute activity to —
DAU/WAU/MAU, per-user drill-down and "top users by requests" all reduce to
"group telemetry by user", which needs a user.

Scope is deliberately the minimum that makes those metrics real:
registration, login, a bearer token, and an admin flag. Everything else an
auth system eventually grows (password reset, email verification, SSO,
organizations, granular roles) is a product decision and is not invented here.

Existing endpoints stay open to anonymous callers. Authentication is additive:
an authenticated request is attributed to its user, an anonymous one is recorded
with no user. Nothing that worked before now requires a login.
"""
