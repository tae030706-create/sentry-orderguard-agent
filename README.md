# OrderGuard — Tracing Silent Refund Bugs & a 63K-Token Webhook Snowball with Sentry Agent Tracing

An open-source e-commerce refund & SLA triage AI agent running on open-weight **Llama 3.3 70B** (`@cf/meta/llama-3.3-70b-instruct-fp8-fast`) and instrumented with **Sentry SDK 3.1.0 Agent Tracing** (`OpenAIIntegration`, `gen_ai.invoke_agent`, `gen_ai.execute_tool`, and `sentry_sdk.ai.set_conversation_id`).

- **Live Interactive Demo & Trace Observatory:** https://orderguard-sentry.wyb-iiqe.workers.dev/
- **License:** Apache-2.0

## What Sentry Agent Tracing Exposed (Zero Exceptions, HTTP 200 OK)

Across 4 real customer support turns (3 tickets, including a 2-turn conversation), `v1-buggy` threw **zero Python exceptions**, yet Sentry traces exposed three silent production failures:

1. **Silent `lookup_order` retry loop:** Passing `"84921"` without the `"ORD-"` prefix returned `{"ok": true, "order": null}` instead of normalizing or raising — forcing an extra LLM round-trip on every unprefixed ticket.
2. **46.8 KB carrier webhook snowball:** `fetch_shipment_events` dumped 120 raw telemetry pings straight into context, blowing Turn 1 up to **63,687 tokens (23.86s)** and Turn 2 to **62,303 tokens (27.06s)** — **125,990 tokens** for one two-turn conversation.
3. **Verdict-vs-text contradiction:** On `v1-buggy`, the model told the customer *"not eligible for a refund"* in text while silently committing `approved: true, amount_usd: 64.0` in `issue_refund_decision`, and hallucinated `$10.99` on a `$129.00` damaged microphone.

## Measured Before vs. After (Real Llama 3.3 70B Runs)

| Metric (4-turn suite) | `v1-buggy` | `v2-fixed` | Delta |
|---|---:|---:|---:|
| Total Tokens | `130,240` | `22,346` | **-82.8% (5.8× fewer)** |
| 2-Turn Conversation Tokens | `125,990` | `10,975` | **-91.3% (11.5× fewer)** |
| Total End-to-End Latency | `66.66s` | `30.90s` | **-53.6% (2.16× faster)** |
| Max Tool Payload | `46,850 B` | `478 B` | **-99.0%** |
| Unauthorized Refunds Committed | `2` (`$64` + `$0` approved) + `$118.01` under-refund | **`0`** | **100% blocked** |

## Reproduce Locally

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run deterministic unit tests
python -m unittest discover -s tests -v

# Stream real v1-buggy and v2-fixed traces into your own Sentry project
export SENTRY_DSN="https://<your-key>@o<org>.ingest.us.sentry.io/<project>"
python run_benchmark.py both
```
