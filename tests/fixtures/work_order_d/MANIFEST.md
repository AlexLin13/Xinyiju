# 读页复看与底本预期的测试材料

> 状态：现行。全部手写，不含本机路径和钥匙。

| 文件 | 说明 |
|---|---|
| `good/reading_review_insert_and_notes.json` | 读页复看合规样本：改字保留原 `[[注:U0009]]` 并新添印刷注号 `[[注:3]]`、插入必填 `insert_page` 并带新印刷注号 `[[注:*]]` |
| `good/review_gap_p3_unsure.json`、`good/review_gap_p4_unsure.json` | 第 3 页四处缺口一件、第 4 页一处一件，两轮复看都用它：仍拿不准 |
| `bad/reading_review_bad_insert_page_and_notes.json` | 读页复看坏件样本：末页填 `insert_page="后一页"`、自造引文没有的段号 `[[注:U9999]]`、全角冒号 `[[注：3]]` 与空注号 `[[注:]]` |
| `draft_expectation.json` | “薄线五页”的底本预期，先于程序写成：22 段次序、身份、来源块与三处接缝、10 条注配对、5 处缺口、10 块略过；文字取自 `work_order_c/ground_truth/` 的 `甲_答案.json`（`甲_p02`、`甲_p03`）、`戊_答案.json`（`戊_p01`、`戊_p02`）、`图页_答案.json`（`图页_p01`） |
