"""Serve app.main WITHOUT the request-size middleware (and with the old process-local limiter
semantics), to price what the production-readiness pass adds to every request."""
import sys

import uvicorn

sys.path.insert(0, ".")
from app.main import app  # noqa: E402

app.user_middleware = [m for m in app.user_middleware if m.cls.__name__ != "RequestBodyLimitMiddleware"]
app.middleware_stack = None
uvicorn.run(app, port=int(sys.argv[1]), log_level="warning")
