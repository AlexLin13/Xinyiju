"""统一连接口子与假连接模块测试。"""

from __future__ import annotations

import os
import unittest

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju.connector import (
    ConnectorNotSelectedError,
    ConnectorRegistry,
    ConnectorRequest,
    ConnectorResponse,
    FakeConnector,
    FakeScriptStep,
    HandwrittenSamples,
)
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit


class TestFakeConnector(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = make_temp_dir("connector_")

    def tearDown(self) -> None:
        rmtree_safe(self.tmp_root)

    def test_independent_ledger_and_no_env_keys_leaked(self) -> None:
        """假连接独立存请求回件与收费，不带任何环境变量假钥匙。"""
        ledger_path = self.tmp_root / "fake_ledger.sqlite3"
        conn = FakeConnector("fake_primary", ledger_db_path=ledger_path)
        env_var_name = "FAKE_TEST_API_KEY_DO_NOT_READ"
        fake_secret = "dummy-env-secret-value-987654"
        old_val = os.environ.get(env_var_name)
        os.environ[env_var_name] = fake_secret
        try:
            conn.enqueue(
                FakeScriptStep(
                    status="ok",
                    raw_text=HandwrittenSamples.itemized_good([("u1", "甲段")]),
                    usage={"prompt_tokens": 120, "completion_tokens": 30},
                    actual_cost_micros=250_000,
                    label="handwritten_good_u1",
                )
            )
            req = ConnectorRequest(
                attempt_id="att-1",
                order_id="ord-1",
                connector_name="fake_primary",
                model_name="fake-model-a",
                process_name="itemized",
                attempt_reason="initial",
                units=[WorkUnit("u1")],
                format_instructions=PROCESS_REGISTRY.build_format_instructions("itemized"),
            )
            resp = conn.send(req)
            self.assertEqual(resp.status, "ok")
            self.assertEqual(resp.actual_cost_micros, 250_000)

            # 从独立账本重新打开核对，不依赖内存
            conn.close()
            reader = FakeConnector("fake_primary", ledger_db_path=ledger_path)
            try:
                received = reader.get_received_requests()
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0]["billed_cost_micros"], 250_000)
                self.assertEqual(received[0]["script_label"], "handwritten_good_u1")
                self.assertNotIn(fake_secret, str(received[0]["request_payload"]))
            finally:
                reader.close()
        finally:
            if old_val is None:
                os.environ.pop(env_var_name, None)
            else:
                os.environ[env_var_name] = old_val

    def test_connector_registry_strict_selected_only(self) -> None:
        """两条假连接，只返回点名的那条，绝不切到另一条。"""
        c1 = FakeConnector("fake_a")
        c2 = FakeConnector("fake_b")
        try:
            reg = ConnectorRegistry({"fake_a": c1, "fake_b": c2})
            self.assertIs(reg.get_selected("fake_a", "fake_a"), c1)
            with self.assertRaises(ConnectorNotSelectedError):
                reg.get_selected("fake_a", "fake_b")
            self.assertEqual(c2.count_received_requests(), 0)
        finally:
            c1.close()
            c2.close()

    def test_query_and_late_response_queues(self) -> None:
        """支持结果不明查询及迟件投递队列。"""
        conn = FakeConnector("fake_q")
        try:
            conn.enqueue(
                FakeScriptStep(
                    status="no_response",
                    query_state="completed",
                    query_raw_text=HandwrittenSamples.whole_good("p1", "查明后的整件"),
                    query_cost_micros=180_000,
                    label="no_resp_then_queried_ok",
                )
            )
            req = ConnectorRequest(
                attempt_id="att-q1",
                order_id="ord-q1",
                connector_name="fake_q",
                model_name="fake-model",
                process_name="whole",
                attempt_reason="initial",
                units=[WorkUnit("p1")],
                format_instructions=PROCESS_REGISTRY.build_format_instructions("whole"),
            )
            resp = conn.send(req)
            self.assertEqual(resp.status, "no_response")
            qres = conn.query("att-q1", resp.provider_request_id)
            self.assertEqual(qres.state, "completed")
            assert qres.response is not None
            self.assertEqual(qres.response.actual_cost_micros, 180_000)

            late = ConnectorResponse(
                attempt_id="att-old",
                status="ok",
                raw_text=HandwrittenSamples.whole_good("p1", "迟来的旧件"),
                actual_cost_micros=120_000,
            )
            conn.enqueue_late_response(late)
            polled = conn.poll_late_responses()
            self.assertEqual(len(polled), 1)
            self.assertEqual(polled[0].attempt_id, "att-old")
            self.assertEqual(conn.poll_late_responses(), [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
