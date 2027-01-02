"""Bounded Wi-Fi failure codes shared by radio workers and saved diagnostics."""

SCAN_OUTCOMES = ("completed", "aborted", "deadline", "polled", "unverified", "cancelled")

SCAN_FAILURE_PHASES = frozenset({"scan", "scan-trigger", "scan-completion", "scan-results"})
FAILURE_PHASES = SCAN_FAILURE_PHASES | frozenset({"preflight", "ownership", "reserve", "recovery", "restore",
                                                "transport", "request"})
FAILURE_CATEGORIES = frozenset({"timeout", "busy", "capacity", "buffers", "aborted", "identity", "connection", "guard",
                                "helper", "network-manager", "permission", "io", "invalid", "unknown"})


def checked_failure(value):
    if (isinstance(value, dict) and isinstance(value.get("phase"), str) and
            isinstance(value.get("category"), str) and value["phase"] in FAILURE_PHASES and
            value["category"] in FAILURE_CATEGORIES):
        return {"phase": value["phase"], "category": value["category"]}
    return {}
