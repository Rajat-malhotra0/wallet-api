import json
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from traceback import extract_tb
from uuid import uuid4

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from psycopg import OperationalError

from app.tracing import TRACE_HEADER, RequestTrace

logger = logging.getLogger("wallet")
logger.setLevel(logging.INFO)
logger.propagate = False
logger.addHandler(logging.StreamHandler(sys.stdout))


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)


async def log_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = str(uuid4())
    start = perf_counter()
    trace = RequestTrace(start, enabled=request.headers.get(TRACE_HEADER) == "1")
    request.state.trace = trace
    failure = {}
    try:
        response = await call_next(request)
    except OperationalError as error:
        request.state.error_code = "database_unavailable"
        failure = {"error_type": type(error).__name__, "sqlstate": error.sqlstate}
        response = error_response(503, "database_unavailable", "Database temporarily unavailable.")
        response.headers["Retry-After"] = "1"
    except Exception as error:  # noqa: BLE001
        request.state.error_code = "internal_error"
        # Keep stack locations without exception text, source lines, or request data.
        failure = {
            "error_type": type(error).__name__,
            "stack": [
                f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                for frame in extract_tb(error.__traceback__)[-8:]
            ],
        }
        response = error_response(500, "internal_error", "Unexpected server error.")

    # Use the route template so the log never includes account IDs from the URL.
    route = getattr(request.scope.get("route"), "path", None)
    response.headers["X-Request-ID"] = request_id
    if trace.enabled:
        trace.mark("Response ready")
        response.headers[TRACE_HEADER] = trace.as_header()
    if request.url.path.startswith(("/accounts", "/transfers")):
        response.headers["Cache-Control"] = "no-store"
    level = logging.ERROR if response.status_code >= 500 else logging.INFO
    logger.log(
        level,
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "level": logging.getLevelName(level),
                "event": "http_request",
                "request_id": request_id,
                "method": request.method,
                "route": route,
                "status": response.status_code,
                "duration_ms": round((perf_counter() - start) * 1000, 2),
                "error_code": getattr(request.state, "error_code", None),
                "idempotency_replayed": getattr(request.state, "idempotency_replayed", None),
                **failure,
            }
        ),
    )
    return response
