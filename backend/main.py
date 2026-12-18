"""Entry-point shim so `uvicorn main:app` works from `backend/` the same way
`uvicorn app.main:app` does. The real application lives in `app/main.py`;
this just re-exports it under the shorter, conventional root-level path."""
from app.main import app  # noqa: F401
