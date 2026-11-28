"""In-process journal observability counters (SMC-B.1). No secrets."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any


@dataclass
class JournalMetrics:
    counters: Counter[str] = field(default_factory=Counter)
    last_errors: list[dict[str, Any]] = field(default_factory=list)
    _lock: Lock = field(default_factory=Lock)

    def inc(self, category: str, *, opportunity_id: str | None = None, detail: str = "") -> None:
        with self._lock:
            self.counters[category] += 1
            if category.endswith("_error") or category.endswith("_failure"):
                self.last_errors.append(
                    {
                        "category": category,
                        "opportunity_id": opportunity_id,
                        "detail": detail[:200],
                        "at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self.last_errors = self.last_errors[-50:]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(self.counters),
                "last_errors": list(self.last_errors),
            }


_METRICS = JournalMetrics()


def get_journal_metrics() -> JournalMetrics:
    return _METRICS


# Failure categories (stable strings for logs/metrics)
CAT_DB_UNAVAILABLE = "journal_db_unavailable"
CAT_CONSTRAINT = "journal_constraint_failure"
CAT_VALIDATION = "journal_validation_failure"
CAT_EXCHANGE = "journal_exchange_failure"
CAT_UNEXPECTED = "journal_unexpected_error"
CAT_SNAPSHOT_CREATED = "journal_snapshot_created"
CAT_SNAPSHOT_EXISTING = "journal_snapshot_existing"
CAT_PROCESS_OK = "journal_process_ok"
CAT_PROCESS_SKIP_TERMINAL = "journal_process_skip_terminal"
CAT_RETRY_SCHEDULED = "journal_retry_scheduled"
