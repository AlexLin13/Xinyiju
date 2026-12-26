/* 书房：现在是哪个书架、书目、接着上次、等你决定、移位；图书馆：在所有书里搜索、翻译案例。 */
import { $, VIEWS, acts, at, band, button, choose, chooseFolder, draw, el, facts, fail, field, flat, fold, formatWords, go, hint, hooks, lib, list,
  lookAll, memory, p, pretend, readUrl, remember, section, still, sure, tabName, talk, tell, tick, wrong } from "./workbench_base.js";
import { goodWords, hitRow, searchFailed, tally, wordsBox } from "./workbench_book.js";

export const loadShelf = async () => {
  if (!lib.learned()) await lookAll("connections").catch(() => {});  // 拿不到只是型号照账上的叫法显示
  const [first, more] = await Promise.all([talk("/shelf"), lookAll("shelf")]);
  lib.shelf = first;
  lib.rows = more.rows;
  lib.byId = Object.fromEntries(more.rows.map((r) => [r.name, r]));
  $(".where").textContent = first.reselect ? "书架现在打不开，请回书房找回它，或者另选一个。" : `书架在：${first.shelf}`;
};
export const openBook = (name, words, more) => {
  const row = lib.byId[name];
  return row?.problem ? go("row", name) : go("book", name, row?.book_id || null, words, more);
};
const read = (r) => location.assign(readUrl(r.name, r.book_id, r.book.current));

/* --- 一本书现在算哪一堆，一句话，一个主钮。能不能读照后台说的 web_state：文件不见了、有缺项没看过的，不说可读，给去处 --- */
const HELD = "先收着，还没有委托";
const SHEETS = { "等你看开工单": ["试读已完成，等你决定要不要翻译整本", "查看试读"], "等你看正式报价": ["全书已读完，等你确认报价", "查看报价"] };
const DOING = { "识书": "正在识书", "试读": "正在试读", "正式读页": "正在读全书", "重读": "正在重读几页", "定名": "正在定名", "翻译": "正在翻译、校对", "作注和导读": "正在补充所选的注释、导读", "出网页": "正在生成阅读版" };
const WEB = { making: ["正在生成阅读版"], lost: ["阅读版的文件不见了", "去修复"], half: ["上一次生成阅读版停在半路", "查看怎么处理"], gaps: ["正文已完成，有缺项要你看过才能生成阅读版", "查看缺项"] };
const why = (state) => state.split("，原因：")[1] || "";
export const rowState = (r) => {
  const open = () => openBook(r.name), b = r.book;
  if (r.problem?.includes("不支持的书库结构")) return { pile: "等你决定", words: "书档版本不受支持", risk: true, button: ["查看说明", open] };
  if (r.problem) return { pile: "等你决定", words: r.missing ? "找不到书档" : r.problem, risk: true, button: ["重新定位", open] };
  /* 要看单子、缺项、修复的都在“办理”那一页，不管上回停在哪个页签 */
  const work = (more) => { memory.tabs[r.book_id] = "办理"; remember(); return openBook(r.name, "", more); };
  const web = b.web_state || (b.entry_exists ? "ready" : b.current ? "lost" : b.readable ? "make" : "none"), readable = web === "ready" || web === "make";
  const reading = web === "ready" ? [lib.reading?.[r.book_id] ? "接着读" : "阅读正文", () => read(r)] : web === "make" ? ["生成并打开阅读版", () => work({ read: true })] : null;
  const progress = ["查看进度", () => work()], [trouble, fix] = WEB[web] || [];
  const waits = b.to_decide ?? b.uncertain;
  if (b.stage === HELD) return { pile: "停着", words: "已收进书房，还没有发送任何内容", button: ["查看首次报价", () => work()] };
  if (waits && !b.working) return { pile: "等你决定", readable, words: `${waits} 项未收到有效响应，${b.stopped ? "已停止发送" : "等你决定怎么处理"}`, risk: true, also: reading, button: ["查看这几项", () => work()] };
  if (SHEETS[b.stage] && !b.working && !b.stopped) return { pile: "等你决定", words: SHEETS[b.stage][0], button: [SHEETS[b.stage][1], () => work()] };
  if (b.working) return { pile: "办理中", readable, words: `${readable ? "正文可读，" : trouble && fix ? `${trouble}。` : ""}${DOING[b.stage] || `正在${b.stage}`}`, risk: Boolean(fix), also: reading && progress, button: reading || progress };
  if (fix) return { pile: "等你决定", words: `${trouble}${b.stopped ? "，已停止发送" : ""}`, risk: true, button: [fix, () => work()] };
  if (trouble) return { pile: "办理中", words: trouble, button: progress };
  if (b.stage === "办完了" && !b.stopped && readable) return { pile: "可读", readable, words: "可以读", button: reading };
  const mine = b.stopped && !b.by_user, words = b.stopped ? `已停止发送：${why(b.state) || b.state}` : `${b.stage}，当前没有在办理`;
  return { pile: mine ? "等你决定" : "停着", readable, words: readable ? `正文可读。${words}` : words, risk: mine && !readable, also: reading && progress, button: reading || (mine ? ["查看原因", () => work()] : progress) };
};
const PILES = ["等你决定", "办理中", "可读", "停着"];
const inPile = (s, pile) => s.pile === pile || (pile === "可读" && s.readable);

/* --- 书目 --- */
/* 取不到封面的记下来，不再每回重画都要一次；书往下办了、有了页图，再试 */
const bare = new Set();
const coverOf = (r) => `${r.name}|${r.book_id}|${r.book.pages}|${r.book.stage}`;
const cover = (r) => el("span", { class: `cover tone-${[...String(r.book_id || r.name)].reduce((n, c) => (n * 31 + c.codePointAt(0)) % 6, 7)}`, "aria-hidden": "true" },
  el("i", {}, (r.title || r.name).slice(0, 8)),
  r.book && r.book_id && !bare.has(coverOf(r)) ? el("img", { src: `/cover?name=${encodeURIComponent(r.name)}&id=${encodeURIComponent(r.book_id)}`, alt: "", loading: "lazy", onerror: (e) => { bare.add(coverOf(r)); e.currentTarget.remove(); } }) : null);
const tailOf = (place) => place.split(/[\\/]/).filter(Boolean).slice(-2).join(" › ");
const bookRow = (r) => {
  const s = rowState(r), b = r.book, title = r.title || r.name, twins = r.same_title.length || r.same_book.length;
  const about = [b?.author, b?.format && formatWords(b.format), b?.pages && `${b.pages} 页`, b?.current && `第 ${Number(b.current.slice(1))} 版`, b?.source_title && b.source_title !== title ? b.source_title : r.name !== title ? r.name : ""].filter(Boolean);
  const name = el("button", { type: "button", class: "name", "data-k": `row-${r.name}`, "aria-label": `《${title}》，${s.words}，打开这本书`, onclick: () => openBook(r.name) }, title);
  /* 整行都能点开，里面自己的按钮和菜单除外 */
  return el("li", { class: `book${s.pile === "等你决定" ? " wait" : ""}`, onclick: (e) => { if (!e.target.closest("button, a, summary, details")) openBook(r.name); } }, cover(r),
    el("div", { class: "names" }, name, el("p", { class: "about" }, about.join(" · ")),
      twins ? el("p", { class: "about twin" }, `${tailOf(r.place)}　书号尾 ${String(r.book_id).slice(-6)}`) : null,
      r.notes.length ? el("p", { class: "about" }, r.notes.join("")) : null,
      el("p", { class: s.risk ? "now-is risk" : "now-is" }, s.words, s.also ? el("button", { type: "button", class: "link", "data-k": `also-${r.name}`, "aria-label": `${s.also[0]}《${title}》`, onclick: s.also[1] }, s.also[0]) : null)),
    button(s.button[0], s.button[1], { class: "do", "data-k": `open-${r.name}`, "aria-label": `${s.button[0]}《${title}》` }),
    el("details", { class: "more", "data-k": `more-${r.name}`, onclick: (e) => { if (e.target === e.currentTarget) getSelection().selectAllChildren($(".path", e.currentTarget)); } }, el("summary", { "aria-label": `《${title}》还可以` }, "⋯"), el("div", { class: "sheet" },
      el("p", { class: "full" }, title), el("p", { class: "path" }, r.place),
      button("移出书架（不删文件）", () => removeRow(r), { class: "small", "data-k": `drop-${r.name}`, "aria-label": `移出《${title}》，不删文件` }))));
};
const byUse = (a, b) => String(b.last_opened || "").localeCompare(String(a.last_opened || "")) || (a.title || a.name).localeCompare(b.title || b.name, "zh-Hans-CN");
const view = { words: "", pile: "" };  // 正在找什么、看哪一堆
const folded = (t) => t.normalize("NFKC").toLowerCase();
const matches = (r) => { const w = folded(view.words.trim()); return !w || [r.title, r.name, r.book?.author, r.book?.source_title, r.book?.opened_as].some((x) => x && folded(x).includes(w)); };
const again = () => { if (at.view === "home" && lib.shelf) drawHome(); };
$(".seek").addEventListener("input", (e) => { view.words = e.target.value; again(); });
$(".seek").addEventListener("keydown", (e) => { if (e.key === "Escape" && e.target.value) { e.target.value = ""; view.words = ""; again(); } });

export const addBook = async (me) => {
  const got = await chooseFolder({ action: "shelf_add" }, undefined, me);
  if (got?.name) { await loadShelf(); await openBook(got.name); tell("已列进书架。书还在原来的位置，没有移动。"); }
};
const removeRow = async (row) => {
  if (!await sure(`把《${row.title || row.name}》移出书架？\n\n只是不再列出，书和文件都不移动，也不删除。以后要用，点“找回已有书档”，再选一次它的文件夹。`, "移出书架")) return;
  await talk("/do", { action: "shelf_remove", row: row.name, book_id: row.book_id });
  await loadShelf();
  tell("已移出书架，文件没有动。");
  await go("home");
};
/* --- 现在是哪个书架：一直摆在书房顶上 --- */
/* 离开以前先让没签字的草稿存完；没存成就不走（beforeLeave 由草稿那一份挂上来，存好了交回真） */
const switchShelf = async (ask, words, me) => {
  if (hooks.beforeLeave && !(await hooks.beforeLeave())) return;
  const got = await chooseFolder({ action: "switch_shelf", ...ask }, words, me);
  if (!got?.shelf) return;
  view.pile = "";
  await loadShelf();
  drawHome();
  tell([ask.keep ? `以后就用这个书架：${got.shelf}` : `换到这个书架了：${got.shelf}`, got.from ? "原来那个一样没动，随时可以换回来。" : "",
    got.left.length ? `那边还有 ${got.left.length} 本没有处理完，写在书房顶上。` : "", got.said].filter(Boolean).join("\n"), Boolean(got.left.length || got.said));
};
const shortPlace = (place) => {
  const bits = place.split(/[\\/]/).filter(Boolean), head = place.startsWith("\\\\") ? `\\\\${bits[0]}` : bits[0];
  return bits.length > 3 ? `${head}\\…\\${bits[bits.length - 2]}` : bits.slice(0, -1).join("\\") || place;
};
const pickShelf = (words = "选另一个文件夹……", props = {}) => button(words, (me) => switchShelf({}, "选书架", me), { "data-k": "switch-pick", ...props });
const goBack = (r, props = {}) => button(`换到“${r.name}”`, (me) => switchShelf({ number: r.number }, undefined, me), { "data-k": `switch-${r.number}`, "aria-label": `换到书架“${r.name}”，在 ${r.place}`, ...props });
const otherShelves = () => (lib.shelf.recent || []).filter((r) => !r.left?.length).map((r) => [acts(goBack(r, { class: "small" }), el("span", { class: "path" }, r.place))]);
/* 离开的书架里还没有处理完的：哪个书架、停在哪里、怎么回去 */
const leftBehind = () => (lib.shelf.recent || []).filter((r) => r.left?.length).map((r) => el("div", { class: "inset" },
  p(`书架“${r.name}”里还有 ${r.left.length} 本没有处理完。这是 ${r.when} 离开时的情况：`), list(r.left.map((b) => `《${b.title}》：${b.words}`)),
  hint("那边已经开始的照常进行、照常记录费用；在这里不会替它续办，也不会补发。要查看结果或者继续，请换回去。"), el("p", { class: "path" }, r.place), acts(goBack(r))));
const shelfBar = () => {
  const s = lib.shelf, name = s.shelf_name || s.shelf.split(/[\\/]/).pop();
  return el("section", { "data-key": "shelf", "aria-label": "现在的书架" },
    fold("switch", [`书架“${name}”　`, el("span", { class: "path" }, shortPlace(s.shelf)), "　完整位置、切换书架"],
      el("p", { class: "path", "data-k": "shelf-place" }, s.shelf), s.made === false ? hint("这个文件夹还没有建，放进第一本书的时候才建。") : null,
      p("一个书架就是一个文件夹，里面一本书一个子文件夹。切换只改变现在看哪一处，书都不移动，也不会替你继续哪一本。"), otherShelves(), acts(pickShelf())),
    s.apart ? hint(`这是一套独立环境，设置、API 密钥、窗口里的浏览器状态和平时用的分开。程序不会自动删它，用完文件都留在：${s.apart}`) : null,
    s.read_only ? p("这个书架只能看：放在只读的位置，或者没有写入的权限。书能读，新书放不进来，也不能继续翻译。", { class: "bad" }) : null,
    s.first ? el("div", { class: "inset" }, p(`第一次打开，还没有选过书架。书会放在 ${s.shelf}${lib.rows.length ? `，那里已经有 ${lib.rows.length} 本书` : ""}。`),
      hint("可以直接用，也可以换成别的文件夹，以后随时能换。现在不选也不影响翻译。"),
      acts(button("就用这里", (me) => switchShelf({ keep: true }, undefined, me), { "data-k": "shelf-keep" }), pickShelf("换一个文件夹……", { "data-k": "shelf-other" }))) : null,
    leftBehind());
};
/* 上次的书架打不开：说清是哪一个、为什么，引到找回或者另选；绝不摆成一个空书架 */
const lostShelf = () => {
  const s = lib.shelf, usual = s.recent.some((r) => r.place === s.usual?.place) ? null : s.usual;
  return [el("section", { "data-key": "lost" }, el("h2", {}, s.shelf ? `书架“${s.shelf_name}”现在打不开` : "不知道上次的书架在哪里"), p(s.why_shut, { class: "bad" }),
    s.shelf ? el("p", { class: "path" }, s.shelf) : null, p("没有动过里面的书，也没有另建一个空书架。找回来以后，书、费用记录和进度都照旧。"),
    acts(button("再找一次", async (me) => { await loadShelf(); drawHome(); if (lib.shelf.reselect) wrong(me, `刚才又找了一次，还是打不开。${lib.shelf.why_shut}`); }, { class: "go", "data-k": "shelf-again" }), pickShelf("另选一个书架……"),
      usual ? button(`用“${usual.name}”`, (me) => switchShelf({ usual: true }, undefined, me), { "data-k": "shelf-usual", "aria-label": `用平常的位置，${usual.place}` }) : null),
    usual ? hint(`“${usual.name}”是没有选过书架时放书的地方：${usual.place}`) : null, otherShelves(), leftBehind())];
};

const newBook = (which) => go("new", null, null, "", { way: which });
const lastRead = () => {
  const when = (x) => lib.reading?.[x.book_id]?.when || 0, r = lib.rows.filter((x) => when(x) && x.book?.entry_exists).sort((a, b) => when(b) - when(a))[0];
  return r ? el("section", { "data-key": "last", class: "last" }, el("span", { class: "soft" }, "接着上次"), el("b", { class: "title" }, r.title), lib.reading[r.book_id].chapter ? el("span", {}, lib.reading[r.book_id].chapter) : null,
    button("接着读", () => read(r), { class: "go", "data-k": "last-read", "aria-label": `接着读《${r.title}》` })) : null;
};
const drawHome = () => {
  band(pretend(lib.connections?.default_sends));
  const opening = (lib.shelf.opening || []).filter((n) => !lib.byId[n]), empty = !lib.rows.length && !opening.length;
  $(".seekbar").hidden = Boolean(lib.shelf.reselect || empty);  // 没有书可筛
  if (lib.shelf.reselect) { draw(lostShelf()); return; }
  if (empty) { draw(emptyShelf()); return; }
  const states = new Map(lib.rows.map((r) => [r, rowState(r)]));
  const count = (pile) => [...states.values()].filter((s) => inPile(s, pile)).length;
  const shown = lib.rows.filter((r) => matches(r) && (!view.pile || inPile(states.get(r), view.pile)))
    .sort((a, b) => (states.get(b).pile === "等你决定") - (states.get(a).pile === "等你决定") || byUse(a, b));
  const pick = (pile) => { view.pile = view.pile === pile ? "" : pile; drawHome(); };
  draw(shelfBar(), lastRead(), el("section", { "data-key": "counts", class: "counts" }, el("h2", { class: "quiet-title" }, "书目"),
    el("div", { class: "piles", role: "group", "aria-label": "只看哪一堆" }, PILES.filter((x) => count(x)).map((x) => el("button", { type: "button", class: x === "等你决定" ? "pile risk" : "pile", "data-k": `pile-${x}`, "aria-pressed": String(view.pile === x), onclick: () => pick(x) }, `${x} ${count(x)}`))),
    choose([["", "全部"], ...PILES.map((x) => [x, x, { selected: view.pile === x }])], { "aria-label": "只看哪一堆", "data-k": "pile-pick", onchange: (e) => { view.pile = e.target.value; drawHome(); } })),
  el("section", { "data-key": "books", "aria-label": "书目" },
    opening.length || shown.length ? el("ul", { class: "books" }, view.words || view.pile ? [] : opening.map((n) => el("li", { class: "book" }, el("span", { class: "cover tone-0", "aria-hidden": "true" }, el("i", {}, n.slice(0, 8))),
      el("div", { class: "names" }, el("b", { class: "name" }, n), el("p", { class: "now-is" }, "正在建立书籍……")), button("查看进度", () => openBook(n), { class: "do", "data-k": `open-${n}` }))), shown.map(bookRow))
      : [p(view.words ? `没有书名、作者或文件带“${view.words}”。要搜索书里的内容，请去图书馆。` : "这一类现在没有书。"), acts(button("显示全部", () => { view.words = view.pile = ""; $(".seek").value = ""; drawHome(); }, { "data-k": "show-all" }), view.words ? button("到图书馆搜索这几个字", () => go("library", null, null, view.words), { "data-k": "to-library" }) : null)]),
  el("section", { "data-key": "shelf-foot", class: "foot" }, acts(button("找回已有书档", addBook, { class: "quiet", "data-k": "add" }), button("打开示例书", () => newBook("示例"), { class: "quiet", "data-k": "sample" }))));
};
const emptyShelf = () => [shelfBar(), el("section", { "data-key": "books", class: "empty" }, el("h2", {}, "书架上还没有书"),
  el("div", { class: "starts" },
    el("div", {}, el("h3", {}, "翻译新书"), p("选一份 PDF、图片、TXT、DOCX 或 EPUB。先在这台电脑上核对页序和费用估算，确认以前，不会把书交出去。"), acts(button("翻译新书", () => newBook("自己的书"), { class: "go", "data-k": "own" }))),
    el("div", {}, el("h3", {}, "找回已有书档"), p("以前翻译过的书、从别的电脑移来的书，选它的文件夹，沿用原来的费用记录和进度。"), acts(button("找回已有书档", addBook, { "data-k": "add" }))),
    el("div", {}, el("h3", {}, "打开示例书"), p("自带的小书，译文和费用都是模拟的，不向任何模型服务发送内容，不产生费用。只用来了解怎么使用。"), acts(button("打开示例书", () => newBook("示例"), { "data-k": "sample" })))))];
VIEWS.home = async () => {
  const turn = at.turn;
  if (lib.shelf) drawHome(); else draw(section("books", "", p("正在取书目……", { class: "soft" })));
  await loadShelf();
  lib.reading = (await lookAll("last_read", { ids: lib.rows.filter((r) => r.book?.entry_exists).map((r) => r.book_id) })).books;
  if (still(turn)) drawHome();
};

/* --- 移位的、旧结构的：这一屏只办这一件 --- */
VIEWS.row = async () => {
  const row = lib.byId[at.name], turn = at.turn;
  if (!row) { await go("home"); return; }
  if (row.problem?.includes("不支持的书库结构")) {
    draw(el("section", { "data-key": "row" }, el("h2", { "data-k": "unsupported" }, "书档版本不受支持"),
      p(row.problem), hint("原文件没有动。请重新导入原书，另建一份。"), button("回书房", () => go("home"), { "data-k": "row-home" })));
    return;
  }
  if (!row.problem) { await openBook(row.name); return; }
  draw(el("section", { "data-key": "row" }, el("h2", {}, `《${row.title || row.name}》找不到书档`), p(row.problem), row.notes.map((n) => p(n)),
    el("p", { class: "path" }, row.place), hint("重新定位先验身份：书号对得上才沿用原来的费用记录和进度，选错了什么都不动。"),
    acts(button("重新定位", async (me) => {
      const got = await chooseFolder({ action: "shelf_relocate", row: row.name, book_id: row.book_id }, undefined, me);
      if (got?.name) { await loadShelf(); await openBook(got.name); tell("已找到，沿用原来的费用记录和进度。"); }
    }, { class: "go", "data-k": "row-find" }), button("再看一次", async () => { await loadShelf(); await openBook(row.name); }, { "data-k": "row-again" }), button("移出书架（不删文件）", () => removeRow(row), { class: "quiet", "data-k": "row-drop" }))));
};
/* --- 翻译案例 --- */
const FIELDS = [["problem", "问题", "遇到了什么难处"], ["practice", "做法", "当时怎么处理的"], ["lesson", "教训", "以后要记住什么"], ["conditions", "适用条件", "什么样的书、什么情形才适用"]];
export const noteForm = (was, words, save) => {
  const quote = "quote" in was ? el("input", { type: "text", value: was.quote, maxlength: 120 }) : null;
  const boxes = FIELDS.map(([k, name, ask]) => [k, name, el("textarea", { maxlength: 1000, placeholder: ask }, was[k] || "")]);
  return el("div", { class: "inset" }, quote ? field("依据原话：照书里的字摘一句，最多 120 个字", quote) : null, boxes.map(([, name, x]) => field(name, x)),
    hint("要给别的书的模型参考的，不要写书名、书号、文件位置，也不要抄原书的整句，否则不能准许。"),
    acts(button(words, () => save(Object.fromEntries(boxes.map(([k, , x]) => [k, x.value])), quote?.value), { class: "go" })));
};
const caseRow = (c, refreshCases) => {
  if (!c.source) return el("li", {}, el("h4", {}, c.case_id), p(`这个案例的文件读不懂：${c.why_not}`, { class: "bad" }));
  const from = lib.rows.find((r) => r.book && r.book_id === c.source.book_id);
  const reason = () => el("input", { type: "text", maxlength: 1000 });
  const why_ = reason(), gone = reason(), check = from ? tick(`照来源那本书（${from.name}）重新核对依据`, { checked: !c.usable }) : null;
  const correct = noteForm(c, "保存更正", async (given) => {
    const changed = Object.fromEntries(FIELDS.map(([k]) => k).filter((k) => given[k].trim() !== c[k].trim()).map((k) => [k, given[k]]));
    const got = await talk("/do", { action: "case_correct", case_id: c.case_id, reason: why_.value, ...changed,
      ...(check?.box.checked ? { book: from.name, book_id: from.book_id, version: c.source.web_version || null } : {}) });
    tell(`${got.case_id} 已更正，现在是第 ${got.revision} 版。先前准许过的书，要重新准许。`);
    await refreshCases();
  });
  correct.prepend(field("为什么更正（必填）", why_), check ? check.row : "");
  return el("li", {}, el("h4", {}, `${c.case_id}　${c.problem.split("\n")[0]}`),
    el("p", { class: c.usable ? "hint" : "bad" }, `${c.status}，第 ${c.revision} 版，${c.added} 保存${c.usable ? "" : `。不推荐：${c.why_not}`}`),
    facts(...FIELDS.map(([k, name]) => [name, c[k]]), ["依据", `《${c.source.title}》${c.source.web_version || "当前书稿"}，${c.source.place}：“${c.quote}”`]),
    c.same_source.length ? hint(`和 ${c.same_source.join("、")} 依据的是同一处，只算一个来源。`) : null,
    c.changes ? fold(`changes-${c.case_id}`, "更正记录", el("pre", { class: "said" }, c.changes)) : null,
    c.status === "已撤回" ? null : [fold(`fix-${c.case_id}`, "更正这个案例", correct),
      fold(`drop-${c.case_id}`, "撤回这个案例", hint("撤回以后只留着备查，不再推荐，也不再带给任何一本书的模型；文件不删除。"), field("为什么撤回（必填）", gone),
        button("撤回", async () => { await talk("/do", { action: "case_withdraw", case_id: c.case_id, reason: gone.value }); tell(`${c.case_id} 已撤回。`); await refreshCases(); }))]);
};
/* --- 跨书搜索 --- */
/* 整块留在内存里，词和结果都在上面，不落盘：换一屏再回来还在；刷新、关掉、去了阅读页，页面重开，就没有了 */
const newHunt = (value) => {
  const out = el("div", { "aria-live": "polite" }), self = { shelf: lib.shelf.shelf, waiting: false, from: "" };
  let no = 0, asked = "";  // 第几次搜。晚到的旧结果凭它作废，换屏也作废
  const wipe = () => { no += 1; self.waiting = false; self.from = ""; out.replaceChildren(); };
  const enter = (b, words) => (me) => {
    if (lib.byId[b.name]?.book_id !== b.book_id) throw new Error("书架变过了，这本书不在原来的位置。请重新搜索。");
    self.from = me.dataset.k;
    memory.tabs[b.book_id] = "找一找";
    remember();
    return openBook(b.name, words);
  };
  const found = (got) => [p(got.books.length || got.cases.length ? `“${got.words}”：${got.books.length} 本书里有，${got.cases.length} 个翻译案例提到。` : `没有找到“${got.words}”。`),
    got.books.length ? hint("进单书再返回，词和结果都还在。打开阅读版、刷新或者关掉这个页面以后，要重新搜索。") : null,
    got.books.map((b) => el("div", {}, el("h4", {}, `《${b.title}》　${b.name}`), hint(`共 ${b.total} 处（${tally(b)}）`),
      el("ul", { class: "hits" }, b.hits.map((h) => hitRow(h, { name: b.name, id: b.book_id, pages: null }, false))),
      acts(button(b.next ? "到这本书里查看全部" : "打开这本书", enter(b, got.words), { class: "small", "data-k": `into-${b.name}` })))),
    got.cases.length ? [el("h4", {}, "翻译案例"), list(got.cases.map((c) => `${c.case_id}　${c.problem}`))] : null,
    got.not_searched.length ? [el("h4", {}, "没有搜索到的书"), list(got.not_searched.map((m) => `《${m.title || m.name}》：${m.why}`))] : null];
  const find = async () => {
    if (!goodWords(self.box) || (self.waiting && asked === self.box.value.trim())) return;  // 连点两下只搜一次
    wipe();
    const mine = no, turn = at.turn;
    asked = self.box.value.trim();
    self.waiting = true;
    out.replaceChildren(p("正在逐本搜索……"));
    let kids = null, bad = null;
    try { kids = found(await lookAll("find_everywhere", { words: asked })); } catch (e) { bad = e; }
    if (mine !== no || !still(turn)) return;
    self.waiting = false;
    out.replaceChildren(...flat(bad ? searchFailed(bad, "everywhere-again", find) : kids));
  };
  self.again = () => { wipe(); return find(); };
  self.box = wordsBox("everywhere", value, find, wipe);
  self.node = section("everywhere", "跨书搜索", el("div", { class: "form" }, field("在书架上所有的书和翻译案例里搜索", self.box), acts(button("搜索", () => { find(); }, { class: "go", "data-k": "everywhere-go" }))),
    hint("只在这台电脑上搜索，不发送，不产生费用。"), out);
  return self;
};
let hunt = null;
VIEWS.library = async () => {
  const turn = at.turn, given = at.words, holder = el("section", { "data-key": "cases" });
  if (!lib.shelf) await loadShelf();
  if (!still(turn)) return;
  if (hunt?.shelf !== lib.shelf.shelf) hunt = newHunt(given || hunt?.box.value || "");  // 换了书架，旧结果不作数
  else if (given) hunt.box.value = given;
  const loadCases = async () => {
    try {
      const got = await lookAll("cases");
      if (!still(turn)) return;
      holder.replaceChildren(el("h3", {}, `翻译案例（${got.cases.length} 个）`),
        p(`从翻译过的书里保存的经验。要新增：在一本书的“${tabName("找一找")}”里找到那一处，点“存为翻译案例”。`),
        hint(`默认只给你自己看。要让哪本书的模型参考，到那本书的“${tabName("书情和历史")}”里准许；连着外部服务的书一律不带。`),
        got.cases.length ? el("ul", { class: "hits" }, got.cases.map((c) => caseRow(c, loadCases))) : p("还没有保存过。"),
        el("p", { class: "path" }, `存储位置：${got.library}`));
    } catch (e) {
      if (!still(turn)) return;
      if (e.closed) fail(e);
      holder.replaceChildren(el("h3", {}, "翻译案例"), p(`没有取到案例：${e.message}`, { class: "bad" }), acts(button("重试", loadCases, { "data-k": "cases-again" })));
    }
  };
  draw(section("title", "", el("h2", {}, "图书馆")), hunt.node, holder);
  if (given || hunt.waiting) hunt.again();  // 离开的时候还没有搜完的，回来重新搜
  else if (hunt.from && document.activeElement === document.body) Array.from(hunt.node.querySelectorAll("[data-k]")).find((n) => n.dataset.k === hunt.from)?.focus();
  await loadCases();
};

/* 翻译案例准不准给这本书的通书参考：默认一个也不准 */
export const fillGrant = ([use, all]) => {
  const usable = all.cases.filter((c) => c.usable && c.source.book_id !== at.id);
  const ticks = usable.map((c) => [c, tick(`${c.case_id}　${c.problem.split("\n")[0]}`, { checked: use.granted.includes(c.case_id), "data-k": `grant-${c.case_id}` })]);
  const used = use.used.flatMap((u) => [...u.used.map((x) => `带过 ${x.case_id} 第 ${x.revision} 版`), ...u.withheld.map((x) => `${x.case_id} 没有带：${x.why}`)]);
  return flat([el("h3", {}, "准许这本书的模型参考翻译案例"), p(use.notes.join("")),
    use.outside ? null : ticks.length ? [hint("默认一个也不准许。准许以后，只在通书那一步给模型看问题、做法、教训、适用条件这四项，不带别的书的书名和原文。"), ticks.map(([, t]) => t.row),
      acts(button("保存准许", async () => {
        const got = await talk("/do", { action: "case_grant", book: at.name, book_id: at.id, cases: ticks.filter(([, t]) => t.box.checked).map(([c]) => c.case_id) });
        tell(got.granted.length ? `已准许：${got.granted.join("、")}。` : "已保存，一个也不准许。");
      }, { "data-k": "grant-save" }))] : hint("图书馆里还没有能给这本书参考的案例。"),
    used.length ? [el("h4", {}, "实际带过的"), list(used)] : null]);
};
export { removeRow };
hooks.loadShelf = loadShelf;
hooks.openBook = openBook;
hooks.drawHome = drawHome;
hooks.reopen = (name) => { delete lib.byId[name]; loadShelf().then(() => openBook(name)).catch(() => go("home")); };
