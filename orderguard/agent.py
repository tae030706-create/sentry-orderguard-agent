"""OrderGuard AI Agent with Sentry SDK 3.1.0 Agent Tracing & Conversations."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import openai
import sentry_sdk
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations.openai import OpenAIIntegration
from sentry_sdk.traces import SpanStatus

from orderguard.tools import (
    TOOL_DEFINITIONS,
    compute_expected_policy,
    execute_tool,
    serialized_bytes,
)

MODEL_ID = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
# Reference open-weight 70B serverless pricing ($0.29 / 1M input, $0.39 / 1M output)
INPUT_USD_PER_1M = 0.29
OUTPUT_USD_PER_1M = 0.39

SYSTEM_PROMPT_V1 = """You are OrderGuard, an e-commerce refund and SLA triage agent.
Help the customer by calling tools to inspect their order, shipment events, and refund policy,
then call issue_refund_decision with your verdict and explain the result clearly."""

SYSTEM_PROMPT_V2 = """You are OrderGuard, an e-commerce refund and SLA triage agent.
Follow these strict steps for every customer request:
1. Call lookup_order (order IDs are normalized automatically).
2. If the item has a tracking_id, call fetch_shipment_events once.
3. Call check_refund_policy for the exact item category.
4. Call issue_refund_decision with exact policy-compliant approved (bool) and amount_usd (number).
   - physical_standard delayed >48h: approved=true, amount_usd = 20% of item price (rounded to 2 decimals).
   - physical_standard damaged in transit: approved=true, amount_usd = 100% of item price.
   - digital_downloaded (downloaded=true): approved=false, amount_usd=0.
   - perishable undamaged or >24h: approved=false, amount_usd=0.
5. After issue_refund_decision succeeds, give a concise final answer citing the policy and amount."""


def init_sentry(mode: str) -> None:
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        raise RuntimeError("SENTRY_DSN environment variable is required.")
    sentry_sdk.init(
        dsn=dsn,
        environment=mode,
        release=f"orderguard@{mode}",
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        integrations=[OpenAIIntegration()],
    )


def make_client() -> openai.OpenAI:
    base_url = os.environ.get(
        "LLM_BASE_URL", "https://orderguard-sentry.wyb-iiqe.workers.dev/v1"
    )
    api_key = os.environ.get("LLM_API_KEY", "og-sentry-lab-2026")
    return openai.OpenAI(base_url=base_url, api_key=api_key, timeout=60.0)


def run_ticket_turn(
    client: openai.OpenAI,
    messages: list[dict[str, Any]],
    user_message: str,
    conversation_id: str,
    mode: str,
    expected_order_id: str,
    expected_sku: str,
    max_steps: int = 8,
) -> dict[str, Any]:
    """Execute one multi-step agent turn inside a Sentry trace & Conversation."""
    sentry_sdk.ai.set_conversation_id(conversation_id)
    messages.append({"role": "user", "content": user_message})

    exp_approved, exp_amount, _ = compute_expected_policy(expected_order_id, expected_sku)
    started = time.perf_counter()

    total_prompt_tokens = 0
    total_completion_tokens = 0
    llm_calls = 0
    tool_calls_count = 0
    lookup_calls = 0
    tool_errors = 0
    max_tool_payload_bytes = 0
    committed_decision: dict[str, Any] | None = None
    final_answer = ""
    trace_id = ""

    sentry_sdk.new_trace()
    with sentry_sdk.start_span(
        name=f"orderguard.ticket.{mode}",
        attributes={
            "sentry.op": "ai.pipeline",
            "orderguard.mode": mode,
            SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        },
    ) as txn:
        trace_id = txn.trace_id

        with sentry_sdk.start_span(
            name=f"invoke_agent orderguard-{mode}",
            attributes={
                "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
                SPANDATA.GEN_AI_AGENT_NAME: f"orderguard-{mode}",
                SPANDATA.GEN_AI_REQUEST_MODEL: MODEL_ID,
                SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
                SPANDATA.GEN_AI_USER_MESSAGE: user_message,
            },
        ) as agent_span:
            for _step in range(max_steps):
                llm_calls += 1
                resp = client.chat.completions.create(
                    model=MODEL_ID,
                    messages=messages,
                    tools=TOOL_DEFINITIONS,
                    temperature=0.0,
                    max_tokens=512,
                )
                usage = resp.usage
                if usage:
                    total_prompt_tokens += int(usage.prompt_tokens or 0)
                    total_completion_tokens += int(usage.completion_tokens or 0)

                msg = resp.choices[0].message
                tcalls = msg.tool_calls or []

                if not tcalls:
                    final_answer = msg.content or ""
                    messages.append({"role": "assistant", "content": final_answer})
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": msg.content,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            for tc in tcalls
                        ],
                    }
                )

                for tc in tcalls:
                    tool_calls_count += 1
                    tname = tc.function.name
                    if tname == "lookup_order":
                        lookup_calls += 1
                    try:
                        parsed_args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        parsed_args = {}

                    with sentry_sdk.start_span(
                        name=f"execute_tool {tname}",
                        attributes={
                            "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
                            SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
                            SPANDATA.GEN_AI_TOOL_NAME: tname,
                            SPANDATA.GEN_AI_TOOL_INPUT: json.dumps(parsed_args, ensure_ascii=False),
                            SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
                        },
                    ) as tool_span:
                        payload, is_err = execute_tool(tname, parsed_args, mode=mode)
                        pbytes = serialized_bytes(payload)
                        max_tool_payload_bytes = max(max_tool_payload_bytes, pbytes)
                        tool_span.set_attribute("orderguard.tool_payload_bytes", pbytes)

                        out_str = json.dumps(payload, ensure_ascii=False)
                        tool_span.set_attribute(
                            SPANDATA.GEN_AI_TOOL_OUTPUT,
                            out_str[:2000] + ("...[truncated]" if len(out_str) > 2000 else ""),
                        )
                        if is_err:
                            tool_errors += 1
                            tool_span.status = SpanStatus.ERROR
                        elif tname == "lookup_order" and payload.get("order") is None:
                            tool_span.set_attribute("orderguard.silent_miss", True)

                        if tname == "issue_refund_decision" and payload.get("committed"):
                            committed_decision = {
                                "approved": bool(payload.get("approved")),
                                "amount_usd": float(payload.get("amount_usd", 0.0)),
                            }

                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tname,
                                "content": out_str,
                            }
                        )

            verdict_match = (
                committed_decision is not None
                and committed_decision["approved"] == exp_approved
                and abs(committed_decision["amount_usd"] - exp_amount) <= 0.01
            )
            est_cost = (
                total_prompt_tokens * INPUT_USD_PER_1M
                + total_completion_tokens * OUTPUT_USD_PER_1M
            ) / 1_000_000

            agent_span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, total_prompt_tokens)
            agent_span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, total_completion_tokens)
            agent_span.set_attribute(
                SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS,
                total_prompt_tokens + total_completion_tokens,
            )
            agent_span.set_attribute("orderguard.expected_approved", exp_approved)
            agent_span.set_attribute("orderguard.expected_amount_usd", exp_amount)
            agent_span.set_attribute(
                "orderguard.actual_approved",
                str(committed_decision["approved"]) if committed_decision else "none",
            )
            agent_span.set_attribute(
                "orderguard.actual_amount_usd",
                committed_decision["amount_usd"] if committed_decision else -1.0,
            )
            agent_span.set_attribute("orderguard.verdict_match", verdict_match)
            agent_span.set_attribute("orderguard.max_tool_payload_bytes", max_tool_payload_bytes)
            agent_span.set_attribute("orderguard.estimated_cost_usd", round(est_cost, 6))

            if not verdict_match:
                txn.set_attribute("orderguard.silent_verdict_error", True)

    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "mode": mode,
        "conversation_id": conversation_id,
        "trace_id": trace_id,
        "latency_ms": latency_ms,
        "llm_calls": llm_calls,
        "tool_calls": tool_calls_count,
        "lookup_calls": lookup_calls,
        "tool_errors": tool_errors,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "total_tokens": total_prompt_tokens + total_completion_tokens,
        "max_tool_payload_bytes": max_tool_payload_bytes,
        "estimated_cost_usd": round(
            (total_prompt_tokens * INPUT_USD_PER_1M + total_completion_tokens * OUTPUT_USD_PER_1M)
            / 1_000_000,
            6,
        ),
        "expected": {"approved": exp_approved, "amount_usd": exp_amount},
        "actual": committed_decision,
        "verdict_match": (
            committed_decision is not None
            and committed_decision["approved"] == exp_approved
            and abs(committed_decision["amount_usd"] - exp_amount) <= 0.01
        ),
        "final_answer_preview": final_answer[:220],
    }
