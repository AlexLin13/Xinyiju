# “薄线五页”样书与读页测试材料

> 状态：现行。五页样书的原件、标准答案、手写预期，和读页、对校、翻译各步的模拟回件。不含本机路径、接口地址和钥匙。

## 一、五页样书

| 文件 | 说明 |
|---|---|
| `originals/薄线_五页.pdf` | 5 页，501851 字节，SHA-256 `c5e01ba8fa4d1716151ef2409ca7c078e986ba721d4a128a1c90ae518957bfc9` |
| `make_five_pages.py` | 重做这份 PDF 的程序，用法和所用字体写在开头 |

文字出自三部早已进入公有领域的著作，页眉、页码和注号照原书：

| 页 | 出处 |
|---|---|
| 1、2 | Henry David Thoreau, “Resistance to Civil Government”, 载 *Aesthetic Papers*, 1849，第 207、208 页 |
| 3、4 | Edward Gibbon, *The History of the Decline and Fall of the Roman Empire*，带 H. H. Milman 的注（末尾写 M. 的星号注），1854 年版第 5 卷，第 82、83 页 |
| 5 | Alfred Russel Wallace, *The Malay Archipelago*, 1869，第 52 页 |

页面是本项目自己重新排的，第 5 页的插图是自己画的，都不取自任何旧书的扫描。图下的说明 “(From a Photograph.)” 是原书的话，照留，说的不是这幅画。

五页各考几样：第 1、2 页之间有断成两半的词（expec- / tations）；第 3、4 页之间正文和原注都跨页，页底有两层注，中间隔一条短细线，注号有 20–26、*、†；第 5 页的图夹在一句话中间。第 3、4 页有五处印着墨渍，照录写作认不出。页面是图片；下面垫的一层看不见的文字，只供程序在本机推荐试读页，不发给模型。

改了 PDF，它的校验值要同时改这几处：本文件、`expectations/reading_expectations.json`、`../work_order_d/draft_expectation.json`、`../work_order_f/index.json`、`../work_order_huben/五页.json`、`src/xinyiju/repo_checks.py`。

## 二、标准答案与手写预期

| 文件 | 说明 |
|---|---|
| `ground_truth/甲_答案.json` | 第 1、2 页的标准照录（`甲_p02`、`甲_p03`），另带前后各一页的文字 |
| `ground_truth/戊_答案.json` | 第 3、4 页（`戊_p01`、`戊_p02`） |
| `ground_truth/图页_答案.json` | 第 5 页（`图页_p01`） |
| `expectations/reading_expectations.json` | 手写，先于程序写成：各字段、跨页接续、原注跨页与缺口编号、故意抄错的那一处该有的结果 |

标准照录由几个模型分别抄写、比对后定下，没有逐字人工核过。

## 三、好回件

“真实回复”是开发时让真实模型读早先一版五页留下的原文，只取模型写的那一段，不带请求编号、账号和接口信息；文件名里的 `run01_S…` 是当时的流水号，没有别的意思。那一版是旧书的扫描页，所以 `proofread_step1` 里说到的斜体、浅痕，现在的页上没有。

| 文件 | 来历 | 说明 |
|---|---|---|
| `good/seam_observe_p1_p2.json` | 真实回复 | 第 1、2 页接续观察，1 处接续（去掉连字符直接接） |
| `good/seam_observe_p2_p3.json` | 手写 | 第 2、3 页，0 处接续（空列表） |
| `good/seam_observe_p3_p4.json` | 真实回复 | 第 3、4 页，2 处接续；模型把 Calmet 认成 `Calnet`，照留 |
| `good/seam_observe_p4_p5.json` | 手写 | 第 4、5 页，0 处接续（空列表） |
| `good/seam_observe_empty_real_run01_S00002.json` | 真实回复 | 合法的空件 `{"seams":[]}` |
| `good/transcribe_p1.json` | 照标准答案改写 | 第 1 页照录，`b5` 末尾带半章 `S001_前` |
| `good/transcribe_p2.json` | 照标准答案改写 | 第 2 页照录，`b3` 开头带半章 `S001_后` |
| `good/transcribe_p3.json` | 照标准答案改写 | 第 3 页照录，含 `S002_前`、`S003_前` 和 `[[注:20]]` 至 `[[注:24]]`、`[[注:*]]` |
| `good/transcribe_p4.json` | 照标准答案改写 | 第 4 页照录，含 `S002_后`、`S003_后` 和 `[[注:25]]`、`[[注:26]]`、`[[注:*]]`、`[[注:†]]` |
| `good/transcribe_p5.json` | 照标准答案改写 | 第 5 页照录，图块 `b5` 的 `box` 是 `[0.21, 0.32, 0.87, 0.67]` |
| `good/transcribe_p2_planted_typo.json` | 照标准答案改写，故意抄错一处 | 第 2 页 `b3` 把 `fatalist` 抄成 `fatelist`，落在第 1、2 页接成的那一段里 |
| `good/proofread_step1_real_run01_S00124.json` | 真实回复 | 对校第一步的“已看完” |
| `good/proofread_p1_typo_doubt.json` | 手写 | 第 1 页对校第二步：对 `U0003` 的 `fatelist` 提疑 |
| `good/proofread_p2_typo_doubt.json` | 手写 | 第 2 页对校第二步：对同一段的 `fatelist` 提疑 |
| `good/reading_review_fix_typo.json` | 手写 | 读页复看：`["Q1", "Q2"]` 合成一条，把 `fatelist` 改回 `fatalist` |
| `good/translate_sample.json` | 手写 | 翻译小样：`new_names` 有的有、有的空，带 `[[注:…]]`、`[[缺:…]]` 记号 |
| `good/copyedit_sample.json` | 手写 | 校对小样：有疑问；`issue` 里写了改法，仍只当疑问 |
| `good/copyedit_empty_sample.json` | 手写 | 校对没有疑问，空列表 |
| `good/translation_review_sample.json` | 手写 | 译文复看小样：维持、改字、整段重译、仍拿不准，和几条疑问合成一条 |

## 四、坏回件与传输故障

| 文件 | 来历 | 说明 |
|---|---|---|
| `bad/real_invalid_escape_run01_S00320.txt` | 真实回复 | 正文里有不合法的 JSON 转义。抄的是 1820 年的一份俄国军令，公有领域 |
| `bad/real_http_520_run01_S00334.json` | 一次真实故障的记录 | 网关出错 HTTP 520，没有回件。没有接口地址和请求编号 |

## 五、旧库结构

| 文件 | 说明 |
|---|---|
| `legacy_88fecd3_schema.sql` | 很早一版程序的建库语句（9 张业务表、4 个不许改也不许删的触发器、4 个索引），用来验旧库会被拒绝打开，而且一个字节也不动 |
