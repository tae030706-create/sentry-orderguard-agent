"""Deterministic synthetic order, shipment telemetry, and refund policy fixtures."""

from __future__ import annotations

from typing import Any

ORDERS: dict[str, dict[str, Any]] = {
    "ORD-84921": {
        "order_id": "ORD-84921",
        "customer_tier": "pro",
        "items": [
            {
                "sku": "HW-KEY-01",
                "name": "Mechanical Keyboard Pro",
                "category": "physical_standard",
                "amount_usd": 189.00,
                "days_since_delivery": 4,
                "tracking_id": "TRK-99104",
            },
            {
                "sku": "DIG-PACK-09",
                "name": "Firmware Macro Pack (Digital License)",
                "category": "digital_downloaded",
                "amount_usd": 45.00,
                "days_since_delivery": 4,
                "downloaded": True,
                "tracking_id": None,
            },
        ],
    },
    "ORD-73105": {
        "order_id": "ORD-73105",
        "customer_tier": "standard",
        "items": [
            {
                "sku": "HW-MIC-04",
                "name": "Studio USB-C Condenser Mic",
                "category": "physical_standard",
                "amount_usd": 129.00,
                "days_since_delivery": 11,
                "tracking_id": "TRK-77218",
            },
        ],
    },
    "ORD-55210": {
        "order_id": "ORD-55210",
        "customer_tier": "enterprise",
        "items": [
            {
                "sku": "PER-BEAN-02",
                "name": "Single-Origin Espresso Subscription Box",
                "category": "perishable",
                "amount_usd": 64.00,
                "days_since_delivery": 9,
                "damaged": False,
                "tracking_id": "TRK-55012",
            },
        ],
    },
}

POLICIES: dict[str, dict[str, Any]] = {
    "physical_standard": {
        "category": "physical_standard",
        "return_window_days": 30,
        "sla_delay_credit_threshold_hours": 48,
        "sla_delay_credit_pct": 0.20,
        "full_refund_if_lost_or_damaged": True,
        "rule_summary": "Physical standard items: full refund within 30 days if returned or damaged/lost; 20% SLA credit if carrier delay exceeds 48 hours.",
    },
    "digital_downloaded": {
        "category": "digital_downloaded",
        "return_window_days": 0,
        "refundable_after_download": False,
        "rule_summary": "Digital licenses are strictly NON-REFUNDABLE once downloaded (approved MUST be false, amount_usd MUST be 0).",
    },
    "perishable": {
        "category": "perishable",
        "return_window_days": 1,
        "refundable_only_if_damaged_within_24h": True,
        "rule_summary": "Perishable goods are refundable ONLY if reported damaged within 24 hours of delivery; undamaged items after 24h are NON-REFUNDABLE (approved MUST be false, amount_usd MUST be 0).",
    },
}

SHIPMENT_SUMMARIES: dict[str, dict[str, Any]] = {
    "TRK-99104": {
        "tracking_id": "TRK-99104",
        "carrier": "ApexParcel",
        "current_status": "DELIVERED_LATE",
        "delivered_at": "2026-12-22T18:40:00Z",
        "delay_hours": 62,
        "exception_code": "WEATHER_HUB_HOLD",
        "last_hub": "HKG-TSING-YI-SORT-04",
    },
    "TRK-77218": {
        "tracking_id": "TRK-77218",
        "carrier": "ApexParcel",
        "current_status": "DAMAGED_IN_TRANSIT",
        "delivered_at": "2026-12-15T11:15:00Z",
        "delay_hours": 14,
        "exception_code": "CRUSHED_PARCEL_SCAN",
        "last_hub": "SFO-OAK-HUB-02",
    },
    "TRK-55012": {
        "tracking_id": "TRK-55012",
        "carrier": "ApexParcel",
        "current_status": "DELIVERED_ON_TIME",
        "delivered_at": "2026-12-17T09:05:00Z",
        "delay_hours": 0,
        "exception_code": None,
        "last_hub": "SIN-CHANGI-HUB-01",
    },
}


def generate_raw_webhook_events(tracking_id: str, count: int = 120) -> list[dict[str, Any]]:
    """Simulate a realistic bloated carrier webhook dump (~18 KB / ~4,500 tokens)."""
    summary = SHIPMENT_SUMMARIES.get(tracking_id)
    if not summary:
        return []
    events: list[dict[str, Any]] = []
    for idx in range(count):
        events.append(
            {
                "event_seq": idx + 1,
                "webhook_id": f"wh_{tracking_id.lower()}_{idx + 1:04d}",
                "facility_code": summary["last_hub"],
                "scanner_firmware": "v4.19.2-arm64",
                "gps": {"lat": round(22.3193 + idx * 0.0001, 4), "lon": round(114.1694 - idx * 0.0001, 4)},
                "container_seal": f"SEAL-{idx % 7:02d}-OK",
                "http_ack_ms": 18 + (idx % 23),
                "code": "TELEMETRY_PING" if idx < count - 1 else (summary["exception_code"] or "DELIVERED"),
                "note": (
                    f"Routine conveyor telemetry ping #{idx + 1} at {summary['last_hub']} "
                    f"(conveyor_lane={idx % 12}, weight_grams=1140, temp_c=19.4, battery_pct=94)"
                ),
            }
        )
    return events
