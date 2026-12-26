"""分批、从属、前后文。预期全部手写；底本是手写的最小快照，只含分批要用的字段。

注释里引号中的话，是分批要守的规矩；预期都照它们手推。
"""

from __future__ import annotations

import unittest

import tests.helpers  # noqa: F401  把 src 放进查找路径
from xinyiju.config import FoundationConfig
from xinyiju.e_batch import (
    Batch,
    BatchPlanError,
    check_batches,
    context_for_segment,
    plan_batches,
    segments_without_text,
)


def seg(segment_id: str, role: str, pages: str, text: str = "words", belongs_to: str = "") -> dict:
    """pages、belongs_to 用空格隔开。"""
    return {"segment_id": segment_id, "role": role, "text": text,
            "pages": pages.split(), "belongs_to": belongs_to.split()}


def book(page_count: int, segments: list[dict], pending: str = "") -> dict:
    return {"pages": [{"page_id": f"p{n}"} for n in range(1, page_count + 1)],
            "pending_pages": pending.split(), "segments": segments}


def five_pages() -> dict:
    """五页主例 22 段（段表见 work_order_d/draft_expectation.json）。"""
    return book(5, [
        seg("U0001", "正文", "p1"),
        seg("U0002", "正文", "p1"),
        seg("U0003", "正文", "p1 p2"),
        seg("U0004", "正文", "p2"),
        seg("U0005", "正文", "p2"),
        seg("U0006", "正文", "p2"),
        seg("U0007", "正文", "p3", "a [[注:U0009]]"),
        seg("U0008", "正文", "p3 p4",
            "b [[注:U0010]] c [[注:U0011]] d [[注:U0012]] e [[注:U0013]] f [[注:U0015]] g [[注:U0016]]"),
        seg("U0009", "原注", "p3", "n [[缺:G0001]] [[缺:G0002]]"),
        seg("U0010", "原注", "p3", "n [[注:U0014]]"),
        seg("U0011", "原注", "p3"),
        seg("U0012", "原注", "p3"),
        seg("U0013", "原注", "p3 p4", "n [[注:U0017]]"),
        seg("U0014", "原注", "p3"),
        seg("U0015", "原注", "p4", "n [[注:U0018]]"),
        seg("U0016", "原注", "p4"),
        seg("U0017", "原注", "p4"),
        seg("U0018", "原注", "p4"),
        seg("U0019", "正文", "p5"),
        seg("U0020", "正文", "p5"),
        seg("U0021", "图", "p5", "a figure"),
        seg("U0022", "正文", "p5"),
    ])


def small_book() -> dict:
    """小底本 18 段；第 1、7、8 页挂账，第 5 页空白。"""
    return book(9, [
        seg("U0001", "标题", "p2", "Of the River"),
        seg("U0002", "正文", "p2", "The river runs east."),
        seg("U0003", "正文", "p2", "The bank is high."),
        seg("U0004", "正文", "p2", "Both lines concern the water.", "U0002 U0003"),
        seg("U0005", "正文", "p3", "The prices were these."),
        seg("U0006", "表", "p3", "Corn\t2\nRye\t3", "U0005"),
        seg("U0007", "正文", "p3", "He wrote <b>north</b> & left."),
        seg("U0008", "正文", "p3 p4", "The old road turns south [[注:U0010]] by the mill."),
        seg("U0009", "正文", "p4", "The mill is old [[注:U0010]]."),
        seg("U0010", "原注", "p4", "Built in spring."),
        seg("U0011", "正文", "p6", "The ford is deep [[注:7]]."),
        seg("U0012", "图", "p6", ""),
        seg("U0013", "正文", "p6", "The ferry is slow."),
        seg("U0014", "图", "p6", "A view of the ferry.", "U0013"),
        seg("U0015", "原注", "p6", "Some tell it otherwise."),
        seg("U0016", "正文", "p9", "The inn stands here."),
        seg("U0017", "原注", "p9", "Compare the next note [[注:U0018]]."),
        seg("U0018", "原注", "p9", "Compare the former note [[注:U0017]]."),
    ], pending="p1 p7 p8")


def sheet(kind: str, segments: str, before: str = "", after: str = "") -> Batch:
    """手写的一张单；领头的就是第一个段号，领头不在最前的例子另写。"""
    ids = tuple(segments.split())
    return Batch(ids[0], kind, ids, tuple(before.split()), tuple(after.split()))


class BatchCase(unittest.TestCase):
    maxDiff = None

    def assert_plan(self, snapshot: dict, expected: list[Batch], **config: int) -> None:
        self.assertEqual(plan_batches(snapshot, FoundationConfig(**config)), expected)


class FivePagesTest(BatchCase):
    def test_four_sheets(self) -> None:
        # 规矩：“初译应当是 4 张：U0001 至 U0006；U0007 至 U0018；U0019、U0020、U0022；图说 U0021”
        # 前后文也是手推的，像“图说 U0021 的前后是 U0020、U0022”
        self.assert_plan(five_pages(), [
            sheet("正文批", "U0001 U0002 U0003 U0004 U0005 U0006", "", "U0007"),
            sheet("正文批", "U0007 U0008 U0009 U0010 U0011 U0012 U0013 U0014 U0015 U0016 U0017 U0018",
                  "U0006", "U0019"),
            sheet("正文批", "U0019 U0020 U0022", "U0008", ""),
            sheet("单独派", "U0021", "U0020", "U0022"),
        ])

    def test_default_config_is_two_pages_one_segment(self) -> None:
        # 规矩：“一批暂定两页”“正文各一段”
        self.assertEqual(plan_batches(five_pages(), FoundationConfig()),
                         plan_batches(five_pages(), FoundationConfig(batch_size=2, context_segments=1)))

    def test_retranslation_context(self) -> None:
        # 以这一段自己为界；图说 U0021 不是正文，跳过
        self.assertEqual(context_for_segment(five_pages(), "U0020", FoundationConfig()), (("U0019",), ("U0022",)))

    def test_every_segment_has_text(self) -> None:
        # 6＋12＋3＋1＝22，没有不派的
        self.assertEqual(segments_without_text(five_pages()), [])


class SmallBookTest(BatchCase):
    def test_two_pages(self) -> None:
        # U0010 两批都引，只随第一批；空白页算窗口里的一页；前后文不越过第 7、8 页
        self.assert_plan(small_book(), [
            sheet("正文批", "U0001 U0002 U0003 U0004 U0005 U0006 U0007 U0008 U0010", "", "U0009"),
            sheet("正文批", "U0009", "U0008", "U0011"),
            sheet("正文批", "U0011 U0013 U0014", "U0009", ""),
            sheet("正文批", "U0016"),
            sheet("单独派", "U0015", "U0013", ""),
            sheet("单独派", "U0017 U0018", "U0016", ""),
        ], batch_size=2)

    def test_four_pages_cut_at_pending(self) -> None:
        # 规矩：“中间隔着挂账页的，在那里断开”。不断开的话 U0016 会并进第二张
        self.assert_plan(small_book(), [
            sheet("正文批", "U0001 U0002 U0003 U0004 U0005 U0006 U0007 U0008 U0009 U0010", "", "U0011"),
            sheet("正文批", "U0011 U0013 U0014", "U0009", ""),
            sheet("正文批", "U0016"),
            sheet("单独派", "U0015", "U0013", ""),
            sheet("单独派", "U0017 U0018", "U0016", ""),
        ], batch_size=4)

    def test_one_page(self) -> None:
        # 段的分法，规矩：“跨页的段算它开头那一页”。前后文手推
        self.assert_plan(small_book(), [
            sheet("正文批", "U0001 U0002 U0003 U0004", "", "U0005"),
            sheet("正文批", "U0005 U0006 U0007 U0008 U0010", "U0004", "U0009"),
            sheet("正文批", "U0009", "U0008", "U0011"),
            sheet("正文批", "U0011 U0013 U0014", "U0009", ""),
            sheet("正文批", "U0016"),
            sheet("单独派", "U0015", "U0013", ""),
            sheet("单独派", "U0017 U0018", "U0016", ""),
        ], batch_size=1)

    def test_figure_without_caption_is_not_sent(self) -> None:
        # 规矩：“图没有说明的，不派，只放图”
        self.assertEqual(segments_without_text(small_book()), ["U0012"])

    def test_retranslation_context(self) -> None:
        cases = {
            "U0011": (("U0009",), ("U0013",)),  # 取得到初译时同批的段
            "U0005": (("U0004",), ("U0007",)),  # 旁注可以当前文；表 U0006 跳过
            "U0002": ((), ("U0003",)),          # 标题不当前后文
            "U0016": ((), ()),                  # 规矩：“不越过挂账页，没有的明写没有”
        }
        for segment_id, expected in cases.items():
            with self.subTest(segment_id):
                self.assertEqual(context_for_segment(small_book(), segment_id, FoundationConfig()), expected)


class LeftOutAndBreaksTest(BatchCase):
    """定名时译好的题名、读者定了不译的，不派；一批不跨章。手写预期。"""

    DRAFT = book(3, [seg("T1", "标题", "p1", "One [[注:N1]]"), seg("A", "正文", "p1"), seg("B", "正文", "p1"), seg("T2", "标题", "p1"),
                     seg("C", "正文", "p1"), seg("D", "正文", "p2"), seg("X", "正文", "p2"), seg("E", "正文", "p3"),
                     seg("N1", "原注", "p1")])

    def test_a_chapter_ends_the_batch_even_inside_the_page_window(self) -> None:
        got = plan_batches(self.DRAFT, FoundationConfig(batch_size=3, context_segments=1), leave_out=["T1", "T2", "X"], breaks=["T1", "T2", "X"])
        self.assertEqual([(b.lead_id, b.segment_ids, b.prev_context_ids, b.next_context_ids) for b in got], [
            ("A", ("A", "B"), (), ("C",)), ("C", ("C", "D"), ("B",), ("X",)), ("E", ("E",), ("X",), ()),
            ("N1", ("N1",), ("E",), ())])  # 题名不派，它的注单独派

    def test_unknown_left_out_is_refused(self) -> None:
        with self.assertRaisesRegex(BatchPlanError, "Z"):
            plan_batches(self.DRAFT, FoundationConfig(), leave_out=["Z"])


class WindowTest(BatchCase):
    def test_start_page_steps_back(self) -> None:
        # 规矩：“凡是开头落在这一页和下一页的，都进这一批”；不要求连成一片
        # A 收走 C，B 自成一批；边界取批里最前、最后的主段，所以 B 不是第一批的前后文
        self.assert_plan(book(3, [seg("A", "正文", "p1"), seg("B", "正文", "p3"), seg("C", "正文", "p2")]), [
            sheet("正文批", "A C"),
            sheet("正文批", "B", "A", "C"),
        ])

    def test_window_starts_at_first_waiting_segment(self) -> None:
        # 规矩：“从还没派的第一段起”；不是把全书固定切成 1–2、3–4 页
        self.assert_plan(book(4, [seg("A", "正文", "p2"), seg("B", "正文", "p3"), seg("C", "正文", "p4")]), [
            sheet("正文批", "A B", "", "C"),
            sheet("正文批", "C", "B", ""),
        ])

    def test_blank_page_counts(self) -> None:
        # 空白页也算一页。第 2 页空白，A 的窗口是第 1、2 页，收不到 B；空白页不挡前后文
        self.assert_plan(book(3, [seg("A", "正文", "p1"), seg("B", "正文", "p3")]), [
            sheet("正文批", "A", "", "B"),
            sheet("正文批", "B", "A", ""),
        ])

    def test_page_order_comes_from_the_list(self) -> None:
        # 位置照应办页单，不从页号字样里取数字
        snapshot = {"pages": [{"page_id": "p9"}, {"page_id": "p10"}, {"page_id": "p1"}], "pending_pages": [],
                    "segments": [seg("A", "正文", "p9"), seg("B", "正文", "p10"), seg("C", "正文", "p1")]}
        self.assert_plan(snapshot, [
            sheet("正文批", "A B", "", "C"),
            sheet("正文批", "C", "B", ""),
        ])

    def test_last_page_pending(self) -> None:
        # 末页挂账：窗口截在它前面，后文没有
        self.assert_plan(book(3, [seg("A", "正文", "p1"), seg("B", "正文", "p2")], pending="p3"), [
            sheet("正文批", "A B"),
        ], batch_size=3)


class FollowerTest(BatchCase):
    def test_indirect_reference_goes_to_first_batch(self) -> None:
        # 规矩：“注里、表里又引的注，接着收进来”“几批都用到的，放进全书最先的那一批”；间接用到也算
        self.assert_plan(book(2, [
            seg("A", "正文", "p1", "x [[注:M]]"),
            seg("B", "正文", "p2", "y [[注:N]]"),
            seg("M", "原注", "p2", "z [[注:N]]"),
            seg("N", "原注", "p2"),
        ]), [
            sheet("正文批", "A M N", "", "B"),
            sheet("正文批", "B", "A", ""),
        ], batch_size=1)

    def test_table_belonging_to_two_batches(self) -> None:
        # 规矩：“跟着……归属写明的段”“同一段只收一次”，放进最先的那一批
        self.assert_plan(book(2, [
            seg("A", "正文", "p1"),
            seg("B", "正文", "p2"),
            seg("T", "表", "p2", belongs_to="B A"),
        ]), [
            sheet("正文批", "A T", "", "B"),
            sheet("正文批", "B", "A", ""),
        ], batch_size=1)

    def test_followers_of_followers_by_belongs_to(self) -> None:
        # 收进来的从属段，注号和归属两种来路都再查
        self.assert_plan(book(1, [
            seg("A", "正文", "p1", "x [[注:M]]"),
            seg("M", "原注", "p1"),
            seg("T", "表", "p1", "y [[注:N]]", belongs_to="M"),
            seg("N", "原注", "p1"),
        ]), [sheet("正文批", "A M T N")])

    def test_sheet_keeps_book_order(self) -> None:
        # 单内照全书次序，不分主从。注排在引用它的段前面，领头的仍是最前的主段
        self.assert_plan(book(1, [
            seg("N", "原注", "p1"),
            seg("A", "正文", "p1", "x [[注:N]]"),
            seg("B", "正文", "p1"),
        ]), [Batch("A", "正文批", ("N", "A", "B"), (), ())])

    def test_side_note_stays_on_its_own_page(self) -> None:
        # 规矩：“旁注的身份是正文，照它自己的位置分”；它归属里写的注不跟着它走
        self.assert_plan(book(2, [
            seg("A", "正文", "p1"),
            seg("S", "正文", "p2", belongs_to="A N"),
            seg("N", "原注", "p2"),
        ]), [
            sheet("正文批", "A", "", "S"),
            sheet("正文批", "S", "A", ""),
            sheet("单独派", "N", "S", ""),
        ], batch_size=1)

    def test_belongs_to_figure_without_text(self) -> None:
        # 归属只指向没有文字的图的段，单独派
        self.assert_plan(book(1, [
            seg("A", "正文", "p1"), seg("F", "图", "p1", ""), seg("T", "表", "p1", belongs_to="F"),
        ]), [
            sheet("正文批", "A"),
            sheet("单独派", "T", "A", ""),
        ])


class SingleTest(BatchCase):
    def test_mutual_notes(self) -> None:
        # 例子：“两条注互相引用，正文却都没引，前一条派出去时带上后一条”
        self.assert_plan(book(1, [
            seg("A", "正文", "p1"),
            seg("M", "原注", "p1", "x [[注:N]]"),
            seg("N", "原注", "p1", "y [[注:M]]"),
            seg("B", "正文", "p1"),
        ]), [
            sheet("正文批", "A B"),
            sheet("单独派", "M N", "A", "B"),
        ])

    def test_lone_notes_keep_book_order(self) -> None:
        # 次序是硬规定：后面的孤注引了前面的，也是前面的先单独成单，不倒过来带
        self.assert_plan(book(1, [
            seg("A", "正文", "p1"),
            seg("M", "原注", "p1"),
            seg("N", "原注", "p1", "y [[注:M]]"),
        ]), [
            sheet("正文批", "A"),
            sheet("单独派", "M", "A", ""),
            sheet("单独派", "N", "A", ""),
        ])


class ContextTest(BatchCase):
    def test_two_each_side_stops_at_pending(self) -> None:
        # 规矩：“不越过挂账页”；给 2 段时半路遇挂账页：D 往前只取得到 C，B 隔着第 2 页
        snapshot = book(4, [seg("A", "正文", "p1"), seg("B", "正文", "p1"), seg("C", "正文", "p3"),
                            seg("D", "正文", "p4")], pending="p2")
        self.assert_plan(snapshot, [
            sheet("正文批", "A B"),
            sheet("正文批", "C", "", "D"),
            sheet("正文批", "D", "C", ""),
        ], batch_size=1, context_segments=2)

    def test_two_each_side_in_book_order(self) -> None:
        # 交出时照全书次序，不按由近到远
        snapshot = book(1, [seg(x, "正文", "p1") for x in "ABCDEFG"])
        self.assertEqual(context_for_segment(snapshot, "D", FoundationConfig(context_segments=2)),
                         (("B", "C"), ("E", "F")))

    def test_pending_blocks_when_pages_step_back(self) -> None:
        # 规矩：“不越过挂账页”。B 排在 A 后面却印在前头，中间仍隔着第 2 页，两边都不取
        self.assert_plan(book(3, [seg("A", "正文", "p3"), seg("B", "正文", "p1")], pending="p2"), [
            sheet("正文批", "A"),
            sheet("正文批", "B"),
        ])

    def test_zero_context(self) -> None:
        # 配置给 0 段，两侧都是空
        self.assert_plan(book(2, [seg("A", "正文", "p1"), seg("B", "正文", "p2")]), [
            sheet("正文批", "A"),
            sheet("正文批", "B"),
        ], batch_size=1, context_segments=0)


class NoTextTest(BatchCase):
    def test_empty_body_segment(self) -> None:
        # 没有文字的正文同没有说明的图，不派，也不当前后文；只有空白的也算没有文字
        snapshot = book(2, [seg("A", "正文", "p1"), seg("B", "正文", "p1", " \n"), seg("C", "正文", "p2")])
        self.assert_plan(snapshot, [
            sheet("正文批", "A", "", "C"),
            sheet("正文批", "C", "A", ""),
        ], batch_size=1)
        self.assertEqual(segments_without_text(snapshot), ["B"])

    def test_nothing_to_send(self) -> None:
        # 规矩：只派“有文字的段”；一段也没有就是空清单
        self.assert_plan(book(1, [seg("F", "图", "p1", "")]), [])
        self.assert_plan(book(2, [], pending="p1 p2"), [])


class BadSnapshotTest(BatchCase):
    def test_refused_with_the_segment_named(self) -> None:
        # 快照本身不对劲：报错点名。每个段号都要在底本里，归属指空的也算不对劲
        cases = {
            "没有页": (book(1, [seg("U0001", "正文", "")]), "U0001"),
            "页不在应办页单": (book(1, [seg("U0001", "正文", "p2")]), "U0001"),
            "页没照页单排": (book(2, [seg("U0001", "正文", "p2 p1")]), "U0001"),
            "段在挂账页上": (book(2, [seg("U0001", "正文", "p2")], pending="p2"), "U0001"),
            "归属指空": (book(1, [seg("U0001", "表", "p1", belongs_to="U0009")]), "U0001.*U0009"),
            "身份不认得": (book(1, [seg("U0001", "略过", "p1")]), "U0001"),
            "段号重了": (book(1, [seg("U0001", "正文", "p1"), seg("U0001", "正文", "p1")]), "U0001"),
            "挂账页不在应办页单": (book(1, [seg("U0001", "正文", "p1")], pending="p7"), "p7"),
        }
        for name, (snapshot, named) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(BatchPlanError, named):
                plan_batches(snapshot, FoundationConfig())

    def test_unknown_note_number_is_left_alone(self) -> None:
        # 注号指向的段不在底本里，按“没配上”处理
        self.assert_plan(book(1, [seg("U0001", "正文", "p1", "x [[注:U0099]] [[注:7]]")]),
                         [sheet("正文批", "U0001")])

    def test_retranslation_needs_a_segment_with_text(self) -> None:
        for segment_id in ("U0012", "U0099"):  # 没有文字的图；底本里没有的段
            with self.subTest(segment_id), self.assertRaisesRegex(BatchPlanError, segment_id):
                context_for_segment(small_book(), segment_id, FoundationConfig())


class CheckBatchesTest(BatchCase):
    def test_bad_plans_are_caught(self) -> None:
        # 规矩：“分完先核一遍，每个有文字的段正好在一张单里，再发”
        snapshot = book(1, [seg("A", "正文", "p1"), seg("B", "正文", "p1"), seg("F", "图", "p1", "")])
        cases = {
            "漏一段": ([sheet("正文批", "A")], "B"),
            "两张单都有": ([sheet("正文批", "A B"), sheet("单独派", "B")], "B"),
            "一张单里重了": ([sheet("正文批", "A B B")], "B"),
            "派了没有文字的": ([sheet("正文批", "A B F")], "F"),
            "派了底本里没有的": ([sheet("正文批", "A B X")], "X"),
            "前后文是本单的": ([sheet("正文批", "A B", "", "B")], "B"),
            "两侧重复": ([sheet("正文批", "A", "B", "B"), sheet("正文批", "B")], "B"),
            "领头不在单里": ([Batch("F", "正文批", ("A", "B"), (), ())], "F"),
        }
        for name, (batches, named) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(BatchPlanError, named):
                check_batches(snapshot, batches)
        check_batches(snapshot, [sheet("正文批", "A B")])


if __name__ == "__main__":
    unittest.main()
