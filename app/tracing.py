import json
from time import perf_counter

TRACE_HEADER = "X-Wallet-Trace"


class RequestTrace:
    def __init__(self, started_at: float, *, enabled: bool) -> None:
        self.enabled = enabled
        self.started_at = started_at
        self.steps: list[dict[str, float | str]] = []
        self.mark("Request received")

    def mark(self, event: str) -> None:
        if self.enabled:
            self.steps.append(
                {"event": event, "elapsed_ms": round((perf_counter() - self.started_at) * 1000, 2)}
            )

    def as_header(self) -> str:
        return json.dumps(self.steps, separators=(",", ":"))
