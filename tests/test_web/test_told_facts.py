"""费用、停止、补发、发送内容、数据留存、批处理这几类话：说在哪里，说的是不是那回事。

话可以改短、合并、换说法，事实不能少，也不能说反。每一条先认得出原话，再把它删掉、说反，都要认得出来。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "src/xinyiju/"
README, GUIDE, FIRST = "README.md", "docs/使用说明.md", "docs/随包/先读说明.txt"
HELP, READER, TRIAL = PACKAGE + "workbench_help.js", PACKAGE + "reader.js", PACKAGE + "workbench_trial.js"
BASE, DEAL, WORK, MONEY, OPEN = (PACKAGE + f"workbench_{x}.js" for x in ("base", "deal", "work", "money", "open"))
BATCHES, TOLD_BATCH, COMMANDS = PACKAGE + "batches.py", PACKAGE + "app_batch.py", PACKAGE + "book_app.py"

# 类 → (在哪几处说，认这句话的写法，说反是把什么换成什么)
FACTS: dict[str, list[tuple[tuple[str, ...], str, tuple[str, str]]]] = {
    "费用": [
        ((README, GUIDE, FIRST, HELP), r"以服务商(的)?账单为准|核对服务商的账单", ("账单", "报价")),
        ((README,), r"不能保证账单不超过该数", ("不能保证", "保证")),
        ((GUIDE, FIRST), r"不是账单的硬上限", ("不是", "是")),
        ((README, GUIDE, FIRST), r"预留[^。\n]*不代表已经扣款", ("不代表", "就是")),
        ((README, GUIDE, FIRST), r"缓存(?s:.){0,260}?(可能更贵|可能比不用更贵)(?s:.){0,40}?真实服务上验过", ("贵", "省")),
        ((READER,), r"发送以后，不论是否采纳都可能计费", ("可能计费", "不计费")),
        ((MONEY,), r"不是服务商账单的上限", ("不是", "是")),
        ((BASE, OPEN), r"不是实际扣费，实际扣费以服务商账单为准", ("不是", "就是")),
    ],
    "停止": [
        ((README, GUIDE, FIRST, HELP), r"不再开始新请求", ("不再开始", "撤回所有")),
        ((README, GUIDE, FIRST, HELP, READER, BASE, WORK), r"不能撤回，可能仍会上传、返回并计费", ("不能撤回", "可以撤回")),
    ],
    "补发": [
        ((README, GUIDE, FIRST, HELP), r"程序不会自动重发", ("不会", "会")),
        ((README, HELP), r"补发可能重复计费", ("可能重复", "不会重复")),
        ((GUIDE, FIRST), r"两次(可能)?都收费", ("都收费", "只收一次")),
        ((README, GUIDE, FIRST, HELP), r"(正在翻译的|批准后)会随即补发", ("会随即", "不会")),
        ((GUIDE, FIRST), r"不等于退款", ("不等于", "等于")),
        ((BASE, WORK), r"原请求可能已经计费，两次可能都收费", ("可能都收费", "只收一次")),
        ((WORK,), r"现在只记录批准，不会发送。确认继续清单以后才发送", ("不会发送", "已经发送")),
    ],
    "发送内容": [
        ((README, FIRST), r"确认发送以前，不发送(任何)?书稿", ("以前，不", "以前，也")),
        ((GUIDE,), r"确认发送以前，书稿不会发出去", ("不会", "也会")),
        ((README, GUIDE, FIRST), r"(页图|页面图像)[^。\n]*发(给|送)|发送原书页面图像", ("图", "数")),
        ((GUIDE,), r"紧挨着范围两头的页，核对接缝和对校时会发送页图", ("会发送", "不发送")),
        ((README, GUIDE, FIRST), r"接收方网址", ("网址", "名称")),
        ((OPEN,), r"原书仍在本机，确认以前不会发送", ("不会", "也会")),
        ((OPEN,), r"原书的页图和文字会发送到那里", ("会发送", "不发送")),
        ((TRIAL,), r"原页只在本机查看，不发送内容，不产生费用", ("不发送内容", "会发送内容")),
    ],
    "数据留存": [
        ((README, FIRST), r"密钥默认只在本次使用，退出后不保留", ("不保留", "仍保留")),
        ((GUIDE,), r"默认仅本次使用，退出后不保留", ("不保留", "仍保留")),
        ((README, GUIDE, FIRST), r"凭据管理器", ("凭据管理器", "书文件夹")),
        ((README, FIRST), r"服务商.{0,8}按(其|自己的)条款处理", ("条款处理", "条款删除")),
        ((FIRST,), r"书稿、费用记录和成品只存在你的电脑上。程序不收集使用数据", ("不收集", "收集")),
    ],
    "批处理": [
        ((DEAL, COMMANDS), r"约半价，以所填的批处理价为准", ("以所填的批处理价为准", "一定便宜")),
        ((DEAL, COMMANDS), r"每一轮提交以后要等待", ("要等待", "随即返回")),
        ((BATCHES,), r"预计等待 [^。]*次，可能多一次或少一次", ("可能多一次或少一次", "不会更多")),
        ((BATCHES, TOLD_BATCH, WORK), r"已经办完的照样收费，也照样取回", ("照样收费", "不再收费")),
        ((BATCHES,), r"个别没有办成的，自动按即时原价补发一次", ("原价", "半价")),
        ((DEAL, BATCHES, COMMANDS), r"书稿和结果会在服务商处留存", ("会在", "不会在")),
    ],
}
# 不管写在哪里，都不能这样说
WRONG = (r"(?<!不)(?<!不会)自动(重发|补发)", r"(?<!不)可以撤回", r"(?<!不能)(?<!不)保证账单", r"(?<!不)(?<!不是)是账单的硬上限", r"不再补发(就是|等于)退款", r"(?<!不)是服务商账单的上限")


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def said(text: str, words: str) -> bool:
    return re.search(words, text) is not None and not any(re.search(w, text) for w in WRONG)


class TestToldFacts(unittest.TestCase):
    def test_every_fact_is_still_told(self) -> None:
        for kind, rows in FACTS.items():
            for places, words, _ in rows:
                for place in places:
                    with self.subTest(kind=kind, place=place, words=words):
                        self.assertTrue(said(read(place), words))

    def test_a_fact_taken_out_or_turned_round_is_noticed(self) -> None:
        for kind, rows in FACTS.items():
            for places, words, (was, now) in rows:
                for place in places:
                    text = read(place)
                    with self.subTest(kind=kind, place=place, words=words):
                        self.assertFalse(said(re.sub(words, "", text), words), "删掉了没有认出来")
                        turned = re.sub(words, lambda m: m[0].replace(was, now), text)
                        self.assertNotEqual(turned, text)
                        self.assertFalse(said(turned, words), "说反了没有认出来")

    def test_no_place_says_the_opposite(self) -> None:
        for path in (README, GUIDE, *(p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "docs" / "随包").glob("*.txt"))),
                     *(p.relative_to(ROOT).as_posix() for p in sorted((ROOT / PACKAGE).glob("*.js"))), BATCHES, TOLD_BATCH):
            text = read(path)
            for words in WRONG:
                with self.subTest(path=path, words=words):
                    self.assertNotRegex(text, words)


if __name__ == "__main__":
    unittest.main()
