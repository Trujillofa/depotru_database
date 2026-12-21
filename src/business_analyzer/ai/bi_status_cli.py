"""Print BI health and prepared alerts. Does not send notifications."""

from __future__ import annotations

import json

from business_analyzer.ai.bi_alerts import evaluate_alerts
from business_analyzer.ai.bi_health import collect_health


def main() -> None:
    health = collect_health()
    alerts = evaluate_alerts(health.get("telemetry"))
    print(
        json.dumps(
            {"health": health, "alerts": alerts, "notifications_sent": False},
            indent=2,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
