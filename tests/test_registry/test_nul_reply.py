"""回件里的零字节：进得了库、进不了网页。收件时就按坏件办，带毛病重办，不让整本书卡在最后一步。"""

from __future__ import annotations

import json
import unittest

from tests.helpers import SRC_DIR  # noqa: F401 - 先把 src 放进路径
from xinyiju.registry import PROCESS_REGISTRY, WorkUnit


class NulReplyTest(unittest.TestCase):
    def test_a_nul_character_makes_the_reply_bad(self) -> None:
        units = [WorkUnit("U0001", {"source_text": "Line."})]
        for text, fine in (("译文", True), ("译\\u0000文", False)):
            raw = '{"segments":[{"segment_id":"U0001","translation":"%s","new_names":[]}]}' % text
            got = PROCESS_REGISTRY.validate_response("translate", raw, units)
            self.assertEqual((got.is_complete_format, bool(got.valid_items)), (fine, fine), text)

    def test_a_note_mark_may_not_be_written_as_a_segment_number(self) -> None:
        """照录里写成段号的注号会指到正文段上，收下以后整本书卡在后面；印成什么样的都照收。"""
        units = [WorkUnit("p1", {})]
        for mark, fine in (("1", True), ("*", True), ("U", True), ("U0001", False)):
            raw = json.dumps({"blocks": [{"label": "b1", "role": "正文", "text": f"Line.[[注:{mark}]]", "pos": "中部", "belongs_to": [], "note_no": "",
                                          "box": None, "head_stamp": "", "tail_stamp": ""}], "blank": False, "zoom_request": None, "seam_doubts": []}, ensure_ascii=False)
            self.assertEqual(PROCESS_REGISTRY.validate_response("transcribe", raw, units).is_complete_format, fine, mark)
