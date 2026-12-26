"""真有一件发出去没有回音的书，换书架、换回来、关了重开：去向写得清，一件也不补发。模拟连接，不联网。约 3 秒。"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from tests.h_books import StagedBook
from xinyiju import front_desk, workbench
from xinyiju.connector import ConnectorQueryResult, ConnectorResponse


class TestLeavingAnUnansweredBook(StagedBook):
    def attempts(self) -> list[tuple]:
        return [tuple(r) for r in self.store.conn.execute("SELECT attempt_id, outcome, accounting_state, reserved_max_cost_micros FROM send_attempts ORDER BY attempt_id")]

    def test_nothing_is_sent_again_and_the_way_back_is_kept(self) -> None:
        self.staged()
        with mock.patch.object(self.fake, "send_guarded", lambda request, gate: ConnectorResponse(request.attempt_id, "no_response")), \
                mock.patch.object(type(self.fake), "query", lambda this, attempt_id, *a, **k: ConnectorQueryResult(attempt_id, "unknown")):
            front_desk.scout(self.store, self.disp)
        before = self.attempts()
        self.assertIn("uncertain", {outcome for _, outcome, _, _ in before})

        other = self.tmp / "另一处" / "书架"
        other.mkdir(parents=True)
        shelf = self.store.book_dir.parent
        with mock.patch.dict(os.environ, {"XINYIJU_HOME": str(self.tmp / "设置")}), mock.patch.object(workbench, "Job") as job:
            desk = workbench.open_desk()
            for place in (shelf, other):
                with mock.patch.object(workbench, "pick", return_value=place):
                    got = desk.do({"action": "switch_shelf"})
            (left,) = got["left"]
            self.assertEqual((left["name"], got["from"]), (Path(self.store.book_dir).name, str(shelf.resolve())))
            self.assertIn("1 件未收到有效响应，结果不明", left["words"])
            (back,) = [r for r in workbench.open_desk().overview()["recent"] if r["left"]]  # 关了重开
            self.assertEqual((back["place"], back["left"]), (str(shelf.resolve()), [left]))
            again = workbench.open_desk()
            again.do({"action": "switch_shelf", "number": back["number"]})
            (row,) = [r for r in again.ask({"what": "shelf"})["rows"] if r["name"] == left["name"]]
            self.assertEqual(row["book"]["uncertain"], 1)
            job.assert_not_called()
        self.assertEqual(self.attempts(), before)


if __name__ == "__main__":
    unittest.main()
