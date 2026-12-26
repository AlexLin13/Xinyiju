# 自拟样书清单

> 状态：现行。两本为测试写的英文样书，版面、答案都在 JSON 里，没有版权材料，仓库里不放 PDF。

| 文件 | 用处 |
|---|---|
| `四页小书.json` | 走完整流程、将来给真模型读：跨页断词、跨页长原注、一处旁注、一张表、一幅图；故事末尾揭开前面埋下的悬念，考注释和导读说没说破 |
| `读页难例.json` | 六页读页死角：连跨三页的注、断在两行之间的跨页表、隔着整页插图接下去的段、两处旁注、墨渍、旧拼写、印重的字、横放页 |

要 PDF：在仓库根目录，把 `src` 放进 `PYTHONPATH`，敲 `python -m xinyiju.sample_pdf <这份 JSON> <存到哪里.pdf>`。造好以后和册里的 `PDF校验值` 核过才写出去，每次逐字节相同。

各项：`页` 是每页照录的标准答案，也是排版用的版面；`骑缝` 是每道页界该看出的接续；`底本` 是装订、对校、复看以后该成的样子，“第几段”从 1 数起，`[[缺:1]]` 是认不出的那一处；`考点` 给评阅的人看，不发给模型。`tests/h_sample_books.py` 供测试取用，`tests/test_dispatch/test_sample_books.py` 核答案和产品的装订对得上。

## 真回件（`real/`）

2026-12-24 拿四页小书第一次真发 DeepSeek（deepseek-flash，识书加试读第 1、2 页）收到的回件原文，一字未改，只取模型交的那一段，不带请求、账目和连接信息。`tests/test_dispatch/test_real_first_read.py` 用它们守住当时查出的几处。

| 文件 | 原单号 | 好坏 | 为什么留 |
|---|---|---|---|
| `seam_observe_p1_p2.json`、`seam_observe_p2_p3.json` | `seam_p1_p2`、`seam_p2_p3` | 好 | 三道接续全对，半章上要写的字就从这里来 |
| `transcribe_p1_stamps_not_placed.json` | `tr_p1` | 坏 | 文字全对；把半章号当成印在书上的记号去找，两枚都没落；注的文字里重复了注号 |
| `transcribe_p2_stamp_on_side_note.json` | `tr_p2` | 坏 | 文字全对；注的半章落到了旁注上，续来的注自己补了注号 |
| `reading_review_p1_points_at_open_seams.json` | `rv1a_p1` | 好 | 两道接续判得对，指的是还没接上的骑缝号；当时一处也没落上 |
| `proofread_p1_misquotes_the_draft.json` | `pf_p1` 第 2 步首发 | 坏 | 引了一句底本里没有的话（minuts），说第 2 页页眉漏了 |
| `reading_review_p2_fixes_what_is_not_wrong.json` | `rv2a_p2` | 坏 | 照上面那句错引去改字 |
| `naming_scope_knows_the_ending.json` | `nm1_book` | 坏 | 同一本书后来办到底时留的（以下三件都是）：定名看过全书，备注里写着托拜厄斯是“赫丝特的兄弟”，这是第 4 页才揭开的事 |
| `guide_tells_a_kinship_kept_for_the_end.json` | `gd_book` | 坏 | 照备注把兄妹关系写进了卷首导读；当时没有给全书译文，它也没有要求查 |
| `note_audit_lets_it_through.json` | `na_1` | 坏 | 复审同样没看过正文，判“未说破后文” |
| `fix_review_keeps_but_fills_more.json`、`fix_review_keeps_but_fills_the_sheet_no.json` | `fx_C0001` 首发、带毛病再派 | 好 | 成书后读者问第 4 页一处，两次都答“维持”并讲清理由，只是多填了段号、引的话、单子号；当时按坏件收，花了两次钱没办成（`tests/test_registry/test_r_formats.py` 守住） |

同日第一次真译这本小书（翻译到通读，28 次）收到的，`tests/test_translate/test_real_late_rounds.py` 用：

| 文件 | 原单号 | 好坏 | 为什么留 |
|---|---|---|---|
| `name_merge_puts_the_short_name_under_the_full_one.json` | `mg_11` | 坏 | 只叫名的 Tobias 归到全名那一行；scope 里写起了理由 |
| `rename_review_lengthens_the_short_name.json` | `nr_N0001_U0013` | 坏 | 照上面那条把对白里的“托拜厄斯”改成全名，读着不对 |
| `rename_review_order_as_first_asked.json` | `nr_N0001_U0013` 的问话 | 旧 | 不是回件，是当时程序的问法；守住以后改了措辞，旧单照样认得（`test_old_orders`） |
| `translation_review_answers_the_example.json` | `tv1_U0012` 首发 | 坏 | 抄了示例里的疑问号 TQ1 |
| `retranslate_u0004_invents_a_gap.json` | `rt_U0004` 首发 | 坏 | 自造 `[[缺:…]]` 来说明原文断词 |
| `read_through_two_doubts_no_candidates.json` | `rd_T01` | 好 | 格式都对；书里有 Lady Day、校准钟，一条注释候选也没提 |

下面三份是同一天第二次真读（换过说明以后）留下的，旁注被标成略过、最后丢了：

| 文件 | 原单号 | 好坏 | 为什么留 |
|---|---|---|---|
| `transcribe_p2_side_note_skipped.json` | `tr_p2` | 坏 | 把旁注标成略过，却又写着它管着 b3 |
| `proofread_p2_finds_the_side_note.json` | `pf_p2` 第 2 步再派 | 好 | 明确说旁注属正文内容，应保留 |
| `reading_review_p2_leaves_the_side_note_out.json` | `rv2a_p2` | 坏 | 引当时说明里“没有丢”那句，判维持 |
