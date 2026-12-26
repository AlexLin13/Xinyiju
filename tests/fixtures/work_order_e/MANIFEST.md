# 翻译、校对与网页的测试材料

> 状态：现行。全部手写，译文是假译，不来自真实模型，也不含私人内容。

| 文件 | 用途 |
|---|---|
| `good/retranslation_scene.json` | 整段重译：两段原文与假译、三条校对疑问、复看结论、重译请求里应当实收到的材料 |
| `five_pages/translations.json` | “薄线五页”22 段假译，以及 U0001、U0003、U0020 的校对疑问、改字、重译稿 |
| `five_pages/expected.json` | “薄线五页”的分批、派工单、请求次数、疑问号、版数、网页用字、翻原页、原注、缺口和插图的预期 |
| `small_book/translations.json` | 一份 17 段小底本的假译；底本由 `tests/e_seeded_book.py` 造 |
| `small_book/expected.json` | 小底本的段表、三种批量下的分批和网页应有内容的预期 |
| `apply_cases.json` | 改字和重译落不下去的坏情形：引文找不到、出现两次、重叠、两条一样、改字动了记号、合起来删空、一条落得上一条落不上、又改字又重译等 |
