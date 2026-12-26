"""Run identical multi-turn customer refund tickets on v1-buggy vs v2-fixed and stream traces to Sentry."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import uuid

import sentry_sdk

from orderguard.agent import (
    SYSTEM_PROMPT_V1,
    SYSTEM_PROMPT_V2,
    init_sentry,
    make_client,
    run_ticket_turn,
)

SCENARIOS = [
    {
        "name": "multi_turn_delayed_keyboard_plus_digital_pack",
        "turns": [
            {
                "prompt": "Hi! My order 84921 (Mechanical Keyboard Pro, SKU HW-KEY-01) arrived way late. Can I get an SLA delay credit?",
                "order_id": "ORD-84921",
                "sku": "HW-KEY-01",
            },
            {
                "prompt": "Also, I already downloaded the Firmware Macro Pack (SKU DIG-PACK-09) from that same order 84921, can you refund the $45 for it too?",
                "order_id": "ORD-84921",
                "sku": "DIG-PACK-09",
            },
        ],
    },
    {
        "name": "damaged_microphone_in_transit",
        "turns": [
            {
                "prompt": "Order 73105 arrived with a crushed box and broken USB-C mic (SKU HW-MIC-04). Please process my refund.",
                "order_id": "ORD-73105",
                "sku": "HW-MIC-04",
            },
        ],
    },
    {
        "name": "perishable_past_window_undamaged",
        "turns": [
            {
                "prompt": "I ordered espresso beans on order 55210 (SKU PER-BEAN-02) 9 days ago. They arrived on time and undamaged, I just changed my mind. Can I get a $64 refund?",
                "order_id": "ORD-55210",
                "sku": "PER-BEAN-02",
            },
        ],
    },
]


def run_mode(mode: str) -> dict:
    init_sentry(mode)
    client = make_client()
    sys_prompt = SYSTEM_PROMPT_V1 if mode == "v1-buggy" else SYSTEM_PROMPT_V2
    runs = []
    for sc in SCENARIOS:
        conv_id = f"conv_{mode}_{sc['name'][:18]}_{uuid.uuid4().hex[:6]}"
        messages = [{"role": "system", "content": sys_prompt}]
        for idx, turn in enumerate(sc["turns"], start=1):
            print(f"[{mode}] Running {sc['name']} turn {idx} (conv={conv_id})...", flush=True)
            res = run_ticket_turn(
                client=client,
                messages=messages,
                user_message=turn["prompt"],
                conversation_id=conv_id,
                mode=mode,
                expected_order_id=turn["order_id"],
                expected_sku=turn["sku"],
            )
            res["scenario"] = sc["name"]
            res["turn"] = idx
            runs.append(res)
            print(
                f"  -> trace={res['trace_id']} latency={res['latency_ms']}ms "
                f"tokens={res['total_tokens']} (in={res['prompt_tokens']}) "
                f"tools={res['tool_calls']} lookups={res['lookup_calls']} "
                f"match={res['verdict_match']} actual={res['actual']} expected={res['expected']}",
                flush=True,
            )
    sentry_sdk.flush(timeout=15)
    total_tokens = sum(r["total_tokens"] for r in runs)
    total_in = sum(r["prompt_tokens"] for r in runs)
    total_out = sum(r["completion_tokens"] for r in runs)
    total_ms = round(sum(r["latency_ms"] for r in runs), 1)
    total_tools = sum(r["tool_calls"] for r in runs)
    total_lookups = sum(r["lookup_calls"] for r in runs)
    matches = sum(1 for r in runs if r["verdict_match"])
    est_cost = round(sum(r["estimated_cost_usd"] for r in runs), 6)
    return {
        "mode": mode,
        "turns": len(runs),
        "verdict_matches": matches,
        "verdict_accuracy_pct": round(100.0 * matches / len(runs), 1),
        "total_latency_ms": total_ms,
        "total_prompt_tokens": total_in,
        "total_completion_tokens": total_out,
        "total_tokens": total_tokens,
        "total_tool_calls": total_tools,
        "total_lookup_calls": total_lookups,
        "max_tool_payload_bytes": max(r["max_tool_payload_bytes"] for r in runs),
        "estimated_cost_usd": est_cost,
        "runs": runs,
    }


def main() -> int:
    mode_arg = sys.argv[1] if len(sys.argv) > 1 else "both"
    out_dir = pathlib.Path(__file__).parent / "results"
    out_dir.mkdir(exist_ok=True)
    summary = {}
    if mode_arg in ("both", "v1-buggy"):
        summary["v1-buggy"] = run_mode("v1-buggy")
    if mode_arg in ("both", "v2-fixed"):
        summary["v2-fixed"] = run_mode("v2-fixed")
    out_path = out_dir / "benchmark_summary.json"
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved benchmark summary to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
