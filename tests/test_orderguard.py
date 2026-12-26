"""Unit tests verifying OrderGuard v2 fixes against v1-buggy failure modes."""

import unittest
from orderguard.tools import compute_expected_policy, execute_tool, normalize_order_id, serialized_bytes


class TestOrderGuardFixes(unittest.TestCase):
    def test_order_id_normalization_eliminates_silent_miss(self) -> None:
        self.assertEqual(normalize_order_id("84921"), "ORD-84921")
        v1_payload, v1_err = execute_tool("lookup_order", {"order_id": "84921"}, mode="v1-buggy")
        self.assertFalse(v1_err)
        self.assertIsNone(v1_payload["order"])  # Silent HTTP-200 miss in v1!

        v2_payload, v2_err = execute_tool("lookup_order", {"order_id": "84921"}, mode="v2-fixed")
        self.assertFalse(v2_err)
        self.assertEqual(v2_payload["order"]["order_id"], "ORD-84921")

    def test_shipment_projection_cuts_payload_over_95_pct(self) -> None:
        v1_payload, _ = execute_tool("fetch_shipment_events", {"tracking_id": "TRK-99104"}, mode="v1-buggy")
        v2_payload, _ = execute_tool("fetch_shipment_events", {"tracking_id": "TRK-99104"}, mode="v2-fixed")
        v1_bytes = serialized_bytes(v1_payload)
        v2_bytes = serialized_bytes(v2_payload)
        self.assertGreater(v1_bytes, 25_000)
        self.assertLess(v2_bytes, 500)
        self.assertGreater(1.0 - (v2_bytes / v1_bytes), 0.98)

    def test_policy_guardrail_blocks_ineligible_digital_refund(self) -> None:
        exp_ok, exp_amt, _ = compute_expected_policy("ORD-84921", "DIG-PACK-09")
        self.assertFalse(exp_ok)
        self.assertEqual(exp_amt, 0.0)

        v1_res, v1_err = execute_tool(
            "issue_refund_decision",
            {"order_id": "ORD-84921", "sku": "DIG-PACK-09", "approved": True, "amount_usd": 45.0, "reason": "wrong"},
            mode="v1-buggy",
        )
        self.assertFalse(v1_err)
        self.assertTrue(v1_res["committed"])  # v1 silently commits invalid refund!

        v2_res, v2_err = execute_tool(
            "issue_refund_decision",
            {"order_id": "ORD-84921", "sku": "DIG-PACK-09", "approved": True, "amount_usd": 45.0, "reason": "wrong"},
            mode="v2-fixed",
        )
        self.assertTrue(v2_err)
        self.assertFalse(v2_res["committed"])
        self.assertTrue(v2_res["policy_violation"])


if __name__ == "__main__":
    unittest.main()
