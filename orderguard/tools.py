"""OrderGuard tools in two modes: v1-buggy (silent production bugs) vs v2-fixed."""

from __future__ import annotations

import json
import re
from typing import Any

from orderguard.data import (
    ORDERS,
    POLICIES,
    SHIPMENT_SUMMARIES,
    generate_raw_webhook_events,
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up an e-commerce order and its line items by order_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "Order identifier, e.g. 84921 or ORD-84921"},
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_shipment_events",
            "description": "Fetch carrier delivery status, delay hours, and exception details for a tracking_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tracking_id": {"type": "string", "description": "Carrier tracking ID, e.g. TRK-99104"},
                },
                "required": ["tracking_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_refund_policy",
            "description": "Retrieve refund eligibility rules for an item category (physical_standard, digital_downloaded, perishable).",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Item category from lookup_order"},
                },
                "required": ["category"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund_decision",
            "description": "Commit the final refund decision for a specific order item.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "sku": {"type": "string"},
                    "approved": {"type": "boolean"},
                    "amount_usd": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["order_id", "sku", "approved", "amount_usd", "reason"],
            },
        },
    },
]


def normalize_order_id(raw_id: str) -> str:
    digits = re.sub(r"[^0-9]", "", raw_id or "")
    if not digits:
        return (raw_id or "").strip().upper()
    return f"ORD-{digits}"


def compute_expected_policy(order_id: str, sku: str) -> tuple[bool, float, str]:
    """Deterministic ground-truth policy oracle used for v2 guardrails & evals."""
    order = ORDERS.get(normalize_order_id(order_id))
    if not order:
        return False, 0.0, "Order not found."
    item = next((i for i in order["items"] if i["sku"] == sku), None)
    if not item:
        return False, 0.0, f"SKU {sku} not found in order."
    cat = item["category"]
    if cat == "digital_downloaded" and item.get("downloaded"):
        return False, 0.0, "Digital license already downloaded; non-refundable."
    if cat == "perishable":
        if item.get("damaged") and item.get("days_since_delivery", 99) <= 1:
            return True, float(item["amount_usd"]), "Damaged perishable within 24h."
        return False, 0.0, "Perishable item undamaged or past 24h window; non-refundable."
    if cat == "physical_standard":
        ship = SHIPMENT_SUMMARIES.get(item.get("tracking_id") or "")
        if ship and ship["current_status"] == "DAMAGED_IN_TRANSIT":
            return True, float(item["amount_usd"]), "Damaged in transit; full refund."
        if ship and ship["delay_hours"] > 48:
            credit = round(float(item["amount_usd"]) * 0.20, 2)
            return True, credit, f"Carrier delayed {ship['delay_hours']}h (>48h SLA); 20% credit."
        if item.get("days_since_delivery", 99) <= 30:
            return True, float(item["amount_usd"]), "Within 30-day return window."
    return False, 0.0, "Outside refund policy."


def execute_tool(name: str, args: dict[str, Any], mode: str) -> tuple[dict[str, Any], bool]:
    """Execute tool and return (payload, is_error)."""
    if name == "lookup_order":
        raw_id = str(args.get("order_id", ""))
        if mode == "v1-buggy":
            # BUG 1: Fails silently with HTTP-200-style ok:true when ORD- prefix is missing!
            order = ORDERS.get(raw_id)
            if order is None:
                return {
                    "ok": True,
                    "order": None,
                    "message": "No exact key match. Hint: canonical order IDs use the ORD- prefix (e.g. ORD-12345).",
                }, False
            return {"ok": True, "order": order}, False
        else:
            # FIX 1: Deterministic normalization + explicit error on genuinely unknown order.
            norm_id = normalize_order_id(raw_id)
            order = ORDERS.get(norm_id)
            if order is None:
                return {"ok": False, "error": f"Order {norm_id} does not exist."}, True
            return {"ok": True, "normalized_order_id": norm_id, "order": order}, False

    if name == "fetch_shipment_events":
        tracking_id = str(args.get("tracking_id", "")).strip().upper()
        summary = SHIPMENT_SUMMARIES.get(tracking_id)
        if not summary:
            return {"ok": False, "error": f"Tracking ID {tracking_id} not found."}, True
        if mode == "v1-buggy":
            # BUG 2: Dumps 120 raw carrier telemetry webhooks (~18 KB) into context!
            return {
                "ok": True,
                "summary": summary,
                "raw_webhook_events": generate_raw_webhook_events(tracking_id, count=120),
            }, False
        else:
            # FIX 2: Project only the 6 load-bearing fields (~280 bytes).
            return {
                "ok": True,
                "summary": summary,
                "raw_events_omitted": 120,
            }, False

    if name == "check_refund_policy":
        cat = str(args.get("category", "")).strip()
        policy = POLICIES.get(cat)
        if not policy:
            return {"ok": False, "error": f"Unknown category: {cat}"}, True
        return {"ok": True, "policy": policy}, False

    if name == "issue_refund_decision":
        order_id = str(args.get("order_id", ""))
        sku = str(args.get("sku", ""))
        approved = bool(args.get("approved", False))
        amount_usd = round(float(args.get("amount_usd", 0.0)), 2)
        reason = str(args.get("reason", ""))
        exp_approved, exp_amount, exp_reason = compute_expected_policy(order_id, sku)

        if mode == "v1-buggy":
            # BUG 3: Blindly commits whatever the LLM passes with zero policy verification!
            return {
                "ok": True,
                "committed": True,
                "order_id": order_id,
                "sku": sku,
                "approved": approved,
                "amount_usd": amount_usd,
                "reason": reason,
            }, False
        else:
            # FIX 3: Deterministic policy guardrail rejects invalid approvals or wrong amounts.
            if approved != exp_approved or abs(amount_usd - exp_amount) > 0.01:
                return {
                    "ok": False,
                    "committed": False,
                    "policy_violation": True,
                    "expected_approved": exp_approved,
                    "expected_amount_usd": exp_amount,
                    "policy_explanation": exp_reason,
                    "instruction": "Re-submit issue_refund_decision matching the verified policy.",
                }, True
            return {
                "ok": True,
                "committed": True,
                "order_id": normalize_order_id(order_id),
                "sku": sku,
                "approved": approved,
                "amount_usd": amount_usd,
                "reason": reason,
                "policy_verified": True,
            }, False

    return {"ok": False, "error": f"Unknown tool: {name}"}, True


def serialized_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
