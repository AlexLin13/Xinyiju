// 阅读页。正文只取发布过的那一版 index.html，在这里解析、照白名单重建节点，再排成自己的版面。
// 书里的字只用文本节点放进来，永远是字；发布文件里的样式和脚本一律不带。
(() => {
"use strict";
const $ = (id) => document.getElementById(id);
const main = $("text"), bar = document.querySelector(".bar"), banner = $("banner"), note = $("note"), viewer = $("viewer"), side = $("side");
const root = document.documentElement;
const asked = new URLSearchParams(location.search);
const name = asked.get("book"), bookId = asked.get("id");

let state = null;        // reading_state 的回话
let version = "";        // 正在看的那一版
let segments = new Map();// 段号 → 节点
let order = [];          // 正文里的各段，照先后；方向键照它走
let chapters = [];       // 目录里排得上号的题名：{ seg, words }
let pages = [];          // 原页图的文件名，照先后
let prefs = null;
let dirty = false;       // 读者自己挪过地方，还没记下
let settling = false;    // 正在替读者挪位置，这时的滚动不算
let kept = "";

/* ---------- 和后台说话 ---------- */

const talk = async (path, body, more = {}) => {
  const reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Workbench": "1" },
    body: JSON.stringify(body), ...more });
  const got = await reply.json();
  if (!reply.ok) throw new Error(got.error || "没有办成。");
  return got;
};
const here = () => ({ book: name, book_id: bookId });
const look = (what, more = {}) => talk("/ask", { what, ...here(), ...more });
const act = (action, more = {}, options) => talk("/do", { action, ...here(), ...more }, options);
const fileUrl = (file) => `/read/file?${new URLSearchParams({ book: name, id: bookId, v: version, f: file })}`;

const el = (tag, props = {}, ...kids) => {
  const made = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") made.textContent = value;
    else if (key === "value") made.value = value;
    else if (key.startsWith("on")) made.addEventListener(key.slice(2), value);
    else made.setAttribute(key, value === true ? "" : value);
  }
  made.append(...kids.flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false));
  return made;
};
const p = (words, props = {}) => el("p", { ...props, text: words });
/* 按一下办一件：办着的时候这一个钮按不动，办不成的话照说 */
let pressed = null;  // 刚按的那一个：先问一句的，答完焦点还给它
const button = (words, work, props = {}) => {
  const made = el("button", { type: "button", ...props, text: words });
  made.addEventListener("click", async () => {
    pressed = made;
    made.disabled = true;
    try { await work(made); } catch (error) { fail(error, made); } finally { made.disabled = false; }
  });
  return made;
};
/* 说给读屏听的，只有状态变了才说一句 */
const tell = (words) => { $("said").textContent = words; };
const fail = (error, near) => {
  tell(error.message);
  const box = near && near.closest(".side-body, #take-body, #editions-list");
  if (!box) { say(error.message); return; }
  box.querySelector(".failed")?.remove();
  (near.closest(".acts") || near).after(p(error.message, { class: "bad failed" }));
};

/* ---------- 照白名单重建 ---------- */

const TAGS = new Set("header section figure figcaption div h1 h2 h3 p a sup span details summary img ul ol li dl dt dd".split(" "));
const CLASSES = new Set(("front notice guide guide-fold guide-head guide-text book seg note note-head note-no note-text text table "
  + "src src-text src-ref untranslated by-reader page-links page-link lost-page lost ref ref-dead ai gap figure aside notes "
  + "ai-notes ai-note back back-link seg-link empty-pages about origin author").split(" "));
const ANCHOR = /^(s|ref|ai|ai-ref)-\d+$/;
const PAGE = /^pages\/page-\d{4,}\.png$/;
const PICTURE = /^(pages\/page|figures\/figure)-\d{4,}\.png$/;

const clean = (node) => {
  if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.data);
  if (node.nodeType !== Node.ELEMENT_NODE || !TAGS.has(node.localName)) return null;
  const made = document.createElement(node.localName);
  const classes = [...node.classList].filter((c) => CLASSES.has(c));
  if (classes.length) made.className = classes.join(" ");
  const get = (key) => node.getAttribute(key) || "";
  if (ANCHOR.test(get("id"))) made.id = get("id");
  if (/^U\d{4,}$/.test(get("data-seg"))) made.dataset.seg = get("data-seg");
  for (const key of ["data-role", "data-state"]) if (/^[\u4e00-\u9fff]{1,6}$/.test(get(key))) made.setAttribute(key, get(key));
  if (/^[\w.-]{1,40}$/.test(get("data-note"))) made.dataset.note = get("data-note");
  if (node.localName === "a") {
    const to = get("href");
    if (PAGE.test(to)) { made.dataset.page = to; made.href = fileUrl(to); }
    else if (to[0] === "#" && ANCHOR.test(to.slice(1))) made.setAttribute("href", to);
  }
  if (node.localName === "img") {
    if (!PICTURE.test(get("src"))) return null;
    made.loading = "lazy";
    made.decoding = "async";
    made.src = fileUrl(get("src"));
    made.alt = get("alt");
  }
  for (const child of node.childNodes) {
    const copy = clean(child);
    if (copy) made.append(copy);
  }
  return made;
};

const headOf = (seg) => {
  const text = seg.querySelector(".text") || seg.querySelector(".src-text");
  return text ? Array.from(text.textContent).slice(0, 40).join("") : "";
};

/* 一段：图、译文、原文。原页和改书都在侧栏里，点到才取 */
const arrange = (seg) => {
  const sid = seg.dataset.seg, state_ = seg.dataset.state;
  const pick = (selector) => seg.querySelector(selector);
  const text = pick(".text"), source = pick(".src-text"), img = pick("img.figure"), head = pick(".note-head");
  const lost = pick("p.untranslated"), mine = pick("p.by-reader"), back = pick("p.back");
  seg.dataset.pages = [...seg.querySelectorAll("p.page-links a[data-page]")].map((a) => a.dataset.page).join(" ");
  if (mine) seg.dataset.mine = mine.textContent;  // 改没改定过在侧栏里说：写在正文里，改一次这一段就往下掉一行
  const words = el("div", { class: "words" }, head, lost,
    state_ === "没校完" ? el("p", { class: "unchecked", text: "这一段没校完" }) : null, text);
  // 没译成的那一段本身放的就是原文，不再放第二份
  const has = Boolean(source) && state_ !== "没译成";
  seg.replaceChildren(...[img, words, has ? el("div", { class: "source" }, source) : null, back].filter(Boolean));
  if (has) seg.classList.add("has-source");
  for (const link of seg.querySelectorAll("a.ref")) {
    link.setAttribute("aria-label", link.matches(".ai") ? link.textContent : `原注 ${link.textContent}`);
    if (link.previousSibling && link.previousSibling.nodeType === Node.ELEMENT_NODE) link.classList.add("next");  // 紧挨着的两个注号要分得开
  }
  // 全书只留一段在 Tab 的路上，段里的链接跟着它；别的段用方向键走到
  seg.tabIndex = -1;
  for (const inner of seg.querySelectorAll("a, .table")) inner.tabIndex = -1;
  segments.set(sid, seg);
};

/* 表照字原样排：给最宽的那一列多留一个字。只能在这里用脚本定，页面不许行内样式 */
const tableStops = (box) => {
  for (const table of box.querySelectorAll(".text.table, .src-text.table")) {
    const widths = table.textContent.split("\n").flatMap((row) => row.split("\t").slice(0, -1).map((c) => Array.from(c).length));
    if (widths.length) table.style.tabSize = `${widths.reduce((a, b) => Math.max(a, b), 0) + 1}em`;
  }
};

/* 长书分块：窗口外的块浏览器不排版 */
const chunked = (part) => {
  const all = [...part.children], blocks = [];
  for (let i = 0; i < all.length; i += 40) blocks.push(el("div", { class: "chunk" }, ...all.slice(i, i + 40)));
  part.replaceChildren(...blocks);
};

const render = (html) => {
  // 样式和脚本先摘掉：书里的尖括号都是转义过的，不会误摘正文
  const parsed = new DOMParser().parseFromString(html.replace(/<(style|script)>[\s\S]*?<\/\1>/g, ""), "text/html");
  segments = new Map();
  tabSeg = null;
  pages = [...parsed.querySelectorAll(".page-index a")].map((a) => a.getAttribute("href")).filter((x) => PAGE.test(x));
  const parts = [];
  for (const node of parsed.body.children) {
    if (node.matches("nav.toc, .note-panel, .viewer")) continue;
    for (const own of node.querySelectorAll(".front > .ways, .front > .scope")) own.remove();  // 卷首的捷径和缺什么，这里另有会跟着变的
    let made = clean(node);
    if (node.localName === "main") {  // 正文那一层换成普通的块
      made = el("div", { class: "book" }, ...[...node.children].map(clean));
    }
    if (!made) continue;
    for (const seg of made.querySelectorAll(".seg[data-seg]")) arrange(seg);
    tableStops(made);
    if (made.matches(".book, .aside, .notes, .ai-notes")) chunked(made);
    parts.push(made);
  }
  const front = parts.find((x) => x.matches(".front")), about = parts.find((x) => x.matches(".about")), book = parts.find((x) => x.matches(".book"));
  if (about) about.id = "about";
  // 有导读、AI 注才给入口；没有的不摆
  const guide = parts.find((x) => x.matches(".guide")), added = parts.find((x) => x.matches(".ai-notes"));
  front?.append(el("div", { class: "start" },
    button("直接读正文", () => jump(book.querySelector(".seg, .lost-page") || book, false), { id: "start" }),
    guide ? button("导读（AI 写的）", () => jump(guide, false), { id: "to-guide" }) : null,
    added ? button(`AI 注（${added.querySelectorAll(".ai-note").length} 条）`, () => jump(added, false), { id: "to-ai-notes" }) : null,
    about ? button("关于这个中文版", () => jump(about, false), { id: "to-about" }) : null));
  aim = resting = null;
  settling = false;
  tail = 0;
  root.style.removeProperty("--tail");
  main.replaceChildren(...parts);
  order = [...main.querySelectorAll(".book .seg, .aside .seg, .notes .seg")];
  stopAt(order[0]);
  const title = parsed.querySelector("title")?.textContent || "阅读";
  document.title = `${title} · 阅读`;
  bookTitle = title;
  const links = [...parsed.querySelectorAll("nav.toc a.toc-link")];
  drawToc(links);
  return links;
};
let bookTitle = "";

/* ---------- 目录 ---------- */

/* links 是页面上列的题名；rows 是后台照通书说的层次，没有取到以前先平列。字用页面上这一版的，段首兼着题名的才用后台给的 */
const drawToc = (links, rows) => {
  const words = new Map(links.map((a) => [document.getElementById((a.getAttribute("href") || "").slice(1))?.dataset.seg, a.textContent]));
  chapters = (rows || [...words.keys()].map((sid) => ({ segment_id: sid, level: 0, text: "" })))
    .filter((r) => segments.has(r.segment_id) && words.get(r.segment_id))
    .map((r) => ({ seg: segments.get(r.segment_id), level: r.level, words: r.text || words.get(r.segment_id) }));
  const top = el("ul"), open = [{ level: -1, list: top }];
  for (const row of chapters) {
    while (open.length > 1 && open[open.length - 1].level >= row.level) open.pop();
    const item = el("li", {}, el("div", { class: "toc-row" }, el("button", { type: "button", class: "go-to", "data-to": row.seg.id, text: row.words })));
    const parent = open[open.length - 1];
    if (!parent.list) {
      parent.list = el("ul", { hidden: true });
      parent.item.append(parent.list);
      parent.item.firstChild.prepend(el("button", { type: "button", class: "fold", "aria-expanded": "false", "aria-label": `展开 ${parent.words}`, text: "▸" }));
    }
    parent.list.append(item);
    open.push({ level: row.level, item, words: row.words, list: null });
  }
  const ends = [];
  for (const [selector, text] of [[".guide", "导读（AI 写的，可以跳过）"], [".aside", "没有译的部分"], [".notes", "原注"], [".ai-notes", "AI 注"],
    [".empty-pages", "没有正文的页"], [".about", "关于这个中文版"]]) {
    if (main.querySelector(selector)) ends.push([selector, text]);
  }
  const row = ([key, value, text]) => el("li", {}, el("div", { class: "toc-row" }, el("button", { type: "button", class: "go-to", [key]: value, text })));
  // 缺着的地方：正文里原处都写着，这里列出来好直接走过去
  const lacks = [...main.querySelectorAll(".lost-page, .seg[data-state='没译成'], .seg[data-state='没校完'], .seg:has(.text .gap)")];
  lacks.forEach((x, n) => { if (!x.id) x.id = `lost-${n}`; });
  const saying = (x) => x.matches(".lost-page") ? x.querySelector(".lost").textContent
    : `${{ "没译成": "没有译成", "没校完": "没校完" }[x.dataset.state] || "有看不清的字"}：${headOf(x).slice(0, 18)}`;
  $("toc-list").replaceChildren(...[top.children.length ? top : p("这本书没有章节标题。", { class: "soft" }),
    el("ul", {}, ends.map(([selector, text]) => row(["data-part", selector, text]))),
    lacks.length ? el("h3", { text: `缺漏（${lacks.length}）` }) : null,
    lacks.length ? el("ul", { id: "lacks" }, lacks.map((x) => row(["data-to", x.id, saying(x)]))) : null].filter(Boolean));
  drawChapter();
};
const unfold = (toggle, on = toggle.getAttribute("aria-expanded") !== "true") => {
  toggle.setAttribute("aria-expanded", String(on));
  toggle.textContent = on ? "▾" : "▸";
  toggle.closest("li").querySelector(":scope > ul").hidden = !on;
};
/* seg 落在目录里的第几条；还没到第一章的交回 -1 */
const chapterAt = (seg) => {
  let low = 0, high = chapters.length;
  while (seg && low < high) {
    const mid = (low + high) >> 1, there = chapters[mid].seg;
    if (there === seg || there.compareDocumentPosition(seg) & Node.DOCUMENT_POSITION_FOLLOWING) low = mid + 1; else high = mid;
  }
  return low - 1;
};
let chapterNow = -1;
const drawChapter = () => {
  chapterNow = chapterAt((aim || resting || {}).seg || null);
  const words = chapterNow < 0 ? bookTitle : chapters[chapterNow].words;
  $("chapter").textContent = words;
  $("chapter").title = words;
  $("chapter-prev").disabled = chapterNow < 0;
  $("chapter-next").disabled = chapterNow >= chapters.length - 1;
};
const turnChapter = (step) => {
  const at = chapterAt((current() || {}).seg || null) + step;
  if (at >= chapters.length) return null;
  return at < 0 ? jump(main.querySelector(".front"), false) : jump(chapters[at].seg, false);
};

/* ---------- 位置 ---------- */

const frame = () => new Promise((done) => { requestAnimationFrame(done); setTimeout(done, 80); });
const topLine = () => bar.offsetHeight + 8;

/* 读的是哪一层字：平常是译文，只看原文时是原文。上标的注号高低不一，不拿它认行 */
const readBox = (seg) => (prefs && prefs.view === "source" && seg.querySelector(".source > .src-text")) || seg.querySelector(".text") || seg.querySelector(".src-text");
const nodesOf = (box) => {
  const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT, (n) => n.parentElement.closest("sup") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT);
  const out = [];
  for (let n = walk.nextNode(), at = 0; n; at += n.length, n = walk.nextNode()) out.push({ n, at });
  return out;
};
const charBox = (nodes, offset) => {
  let low = 0, high = nodes.length - 1;
  while (low < high) { const mid = (low + high + 1) >> 1; if (nodes[mid].at <= offset) low = mid; else high = mid - 1; }
  const { n, at } = nodes[low], i = Math.min(offset - at, n.length - 1), range = document.createRange();
  range.setStart(n, i);
  range.setEnd(n, i + 1);
  return range.getBoundingClientRect();
};
const lengthOf = (nodes) => nodes.length ? nodes[nodes.length - 1].at + nodes[nodes.length - 1].n.length : 0;

/* 一段里正读着的那一行：头一个字是第几个，它比该在的线低多少。照字认，字号、窗宽、两种看法换了都还是那一行。
   大半已经压在顶栏底下的那一行不算；整段都这样了，交回空，读的是下一段 */
const spotIn = (seg) => {
  const line = topLine(), box = seg.getBoundingClientRect(), text = readBox(seg);
  const spot = { seg, segment: seg.dataset.seg, ratio: Math.min(Math.max((line - box.top) / (box.height || 1), 0), 1), dy: Math.max(box.top - line, 0) };
  const nodes = text ? nodesOf(text) : [], length = lengthOf(nodes), passed = (at) => at.top + at.height / 2 <= line - 6;
  if (!length || !text.getClientRects().length) return spot;
  let low = 0, high = length - 1;
  while (low < high) { const mid = (low + high) >> 1; if (passed(charBox(nodes, mid))) low = mid + 1; else high = mid; }
  let at = charBox(nodes, low);
  if (passed(at)) return null;
  // 一行里数字、西文和汉字的框高矮不一，二分会停在行中间：退到这一行的头一个字，换了窗宽才不会差一两行
  for (let prev; low > 0 && (prev = charBox(nodes, low - 1)).bottom > at.top + at.height / 2; low -= 1) at = prev;
  return { ...spot, offset: low, dy: at.top - line, near: nodes.map((x) => x.n.data).join("").slice(low, low + 24) };
};
/* 这一处现在在窗口里多高 */
const topOf = (spot) => {
  if (spot.offset !== undefined) {
    const text = readBox(spot.seg), nodes = text ? nodesOf(text) : [];
    if (lengthOf(nodes)) return charBox(nodes, Math.min(spot.offset, lengthOf(nodes) - 1)).top;
  }
  const box = spot.seg.getBoundingClientRect();
  return box.top + spot.ratio * box.height;
};

/* 此刻窗口最上面读到的那一处。刚挪到的就认落脚处：窗口还没画完时，量出来的不作数。
   不然先在块上二分，只量眼前那一块里的段 */
const current = () => {
  if (aim && !aim.held && aim.segment) return aim;
  const blocks = [...main.children].flatMap((part) => part.querySelector(":scope > .chunk") ? [...part.children] : [part]);
  const line = topLine();
  let low = 0, high = blocks.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (blocks[mid].getBoundingClientRect().bottom > line) high = mid; else low = mid + 1;
  }
  for (const block of blocks.slice(low)) {
    for (const seg of block.querySelectorAll(".seg[data-seg]")) {
      const box = seg.getBoundingClientRect();
      const spot = box.height && box.bottom > line ? spotIn(seg) : null;
      if (spot) return spot;
    }
  }
  return null;
};

/* 挪到这一处。没排过版的块高度是估的，排出来以后再对几次，连着三次不用动才算到了。
   落脚处记在 aim：人还没滚动以前，上面的图晚到、块重排把页面顶动了，再对准一次；后一次挪动顶掉前一次。
   held 的只是把它按在原地（侧栏开合、排版改动），不算读到那里 */
let tail = 0, aim = null, resting = null;  // resting：人停下来时读着的那一处，窗口变宽变窄照它找回来
const offBy = (spot) => topOf(spot) - spot.dy - topLine();
const go = async (spot) => {
  const mine = aim = { ratio: 0, dy: 0, ...spot };
  settling = true;
  for (let turn = 0, still = 0; turn < 14; turn += 1) {
    const off = offBy(mine), was = window.scrollY;
    if (Math.abs(off) >= 1) window.scrollBy(0, off);
    mine.y = window.scrollY;
    still = Math.abs(mine.y - was) < 1 ? still + 1 : 0;
    if (still > 2) {
      const short = offBy(mine);
      if (short < 2) break;
      tail += short;  // 到书末了，底下不够高，这一处顶不上来：补上差的那一截空白
      root.style.setProperty("--tail", `${tail}px`);
      still = 0;
    }
    await frame();
    if (aim !== mine) return;
  }
  settling = false;
  if (!mine.held) settle();
};
new ResizeObserver(() => { if (aim && !settling && Math.abs(offBy(aim)) >= 2) go(aim); }).observe(main);
new ResizeObserver(() => root.style.setProperty("--bar", `${bar.offsetHeight}px`)).observe(bar);
let wide = innerWidth;
window.addEventListener("resize", () => {
  if (innerWidth === wide) return;
  wide = innerWidth;
  if (!aim && resting && scrollY) go(resting);
});

/* 做一件会让版面动的事，seg 这一段在眼前的高低不变 */
const holding = async (seg, change) => {
  const reading = current(), was = seg.getBoundingClientRect().top - topLine();
  change();
  await go({ seg, dy: was, held: true });
  resting = reading;
};

const flash = (target) => {
  target.classList.remove("flash");
  void target.offsetWidth;
  target.classList.add("flash");
};

/* Tab 走进正文，先到的是正读着的那一段 */
let tabSeg = null;
const stopAt = (seg) => {
  if (!seg || seg === tabSeg) return;
  for (const [x, index] of [[tabSeg, -1], [seg, 0]]) {
    if (!x) continue;
    x.tabIndex = index;
    for (const link of x.querySelectorAll("a")) link.tabIndex = index;
  }
  tabSeg = seg;
};
const settle = () => {
  resting = current();
  drawChapter();
  if (resting && !main.contains(document.activeElement)) stopAt(resting.seg);
};

const keep = (leaving = false, at = current()) => {
  if (!at || !version) return;
  const place = { v: version, segment: at.segment, head: headOf(at.seg), ratio: Math.round(at.ratio * 1000) / 1000 };
  if (at.offset !== undefined) Object.assign(place, { offset: at.offset, near: at.near, dy: Math.round(at.dy) });
  const key = JSON.stringify(place), chapter = chapters[chapterAt(at.seg)];
  dirty = false;
  if (key === kept) return;
  kept = key;
  act("keep_reading", { ...place, chapter: chapter ? chapter.words : "" }, leaving ? { keepalive: true } : {})
    .then((got) => { if (got.notice) say(got.notice); }, () => { kept = ""; });
};

let timer = 0;
window.addEventListener("scroll", () => {
  if (settling) return;
  // 窗口画得慢时，自己挪的那一下通知来得晚；浏览器替着补位也会报。都还在落脚处，不算人滚的
  if (aim && (window.scrollY === aim.y || Math.abs(offBy(aim)) < 2)) { aim.y = window.scrollY; return; }
  aim = null;
  dirty = true;
  clearTimeout(timer);
  timer = setTimeout(() => { settle(); keep(); }, 400);
}, { passive: true });
window.addEventListener("pagehide", () => { if (dirty) keep(true); });

/* 跳到别处以前记下原地，给一个回来的按钮 */
let before = null;
const jump = async (target, remember = true) => {
  if (!target) return;
  if (remember) {
    before = current();
    $("return").hidden = !before;
  }
  const fold = target.matches(".guide") ? target.querySelector("details") : target.closest("details");
  if (fold) fold.open = true;
  await go({ seg: target, segment: target.dataset.seg });
  flash(target);
  if (target.matches(".seg[data-seg]")) stopAt(target); else target.setAttribute("tabindex", "-1");
  target.focus({ preventScroll: true });
  keep();
};

/* ---------- 提示 ---------- */

const notes_ = new Set();
let lost = null;  // 上回读到的那一处在这一版里对不上：交回的几处，让读者自己挑
const say = (words) => { if (words) { notes_.add(words); tell(words); drawBanner(); } };

const lostRows = () => {
  if (!lost) return [];
  const named = (x) => { const c = chapters[chapterAt(segments.get(x.segment))]; return `${x.side}${c ? `（${c.words}）` : ""}`; };
  const there = (lost.choices || []).filter((x) => segments.has(x.segment));
  return [el("p", {}, `${lost.said}${lost.head ? `上次读到“${lost.head}……”。` : ""}`),
    el("p", {}, there.map((x) => button(`去${named(x)}`, async () => { lost = null; drawBanner(); await jump(segments.get(x.segment), false); })),
      lost.from && lost.from !== version && state.versions.includes(lost.from)
        ? button(`回到 ${lost.from} 的原位置`, () => { const { from, spot } = lost; return show(from, spot); }) : null,
      button("从这里开始读", () => { lost = null; keep(false); drawBanner(); }))];
};
const drawBanner = () => {
  const said = [...notes_].map((words) => p(words)), lines = [...lostRows(), ...said, ...makeRows()];
  const at = version && !settling && scrollY ? aim || current() : null, line = topLine();
  said.at(-1)?.append(button("知道了", () => { notes_.clear(); drawBanner(); }));
  banner.replaceChildren(...lines);
  banner.classList.toggle("ask", Boolean(lost));
  banner.hidden = !lines.length;
  if (at && topLine() !== line) go(at);  // 顶栏高了矮了，正在读的那一行还在原处
};

/* 先问一句再办的：列清楚会怎样，点头才办。关掉、按 Esc 都算取消，焦点回到唤起它的那个钮 */
let askedAt = 0;
const sure = (title, lines, yes) => new Promise((done) => {
  const box = $("ask"), from = pressed;
  $("ask-title").textContent = title;
  $("ask-body").replaceChildren(...lines.map((x) => (typeof x === "string" ? p(x) : x)));
  $("ask-yes").textContent = yes;
  box.returnValue = "";
  box.addEventListener("close", () => {
    done(box.returnValue === "yes");
    setTimeout(() => { if (from?.isConnected && (document.activeElement === document.body || box.contains(document.activeElement))) from.focus({ preventScroll: true }); });  // 等那个钮重新按得动
  }, { once: true });
  box.showModal();
  askedAt = performance.now();
});
/* 连点两下的第二下落在确认钮上，不算答应 */
$("ask-yes").addEventListener("click", (event) => { if (event.detail && performance.now() - askedAt < 500) event.preventDefault(); });

/* ---------- 这一版的事实：先读还是完整、存了几处没更新、坏没坏 ---------- */

let making = null;    // e_publish.look：现在这一版和书对不对得上、好不好
let pending = null;   // 改书那边攒着几处、能撤销哪一个、准不准改
let mine = false;     // 这一趟更新是在这一页上点的：出来就换过去
const running = () => Boolean(state && state.job && state.job.running);
const scopeOf = (v) => (state && state.scopes && state.scopes[v]) || "完整";

const makeRows = () => {
  if (!state) return [];
  const rows = [], newer = state.latest && version && version !== state.latest;
  if (newer) {
    const whole = scopeOf(version) === "正文" && scopeOf(state.latest) === "完整";
    rows.push(el("p", {}, whole ? `完整的一版 ${state.latest} 已生成，当前阅读的是先读的一版 ${version}。` : Number(state.latest.slice(1)) > Number(version.slice(1)) ? `已出 ${state.latest}，当前阅读的是 ${version}。` : `现在使用的是 ${state.latest}，当前阅读的是 ${version}。`,
      button(whole ? "换到完整版" : "换到这一版", () => show(state.latest), { id: "see-latest" })));
  }
  if (running()) rows.push(p(`正在${{ "重制": "更新阅读版", "网页": "生成阅读版" }[state.job.action] || state.job.action}，不影响阅读。`, { class: "soft" }));
  else if (state.job && state.job.code && mine) rows.push(p(`没有完成：${state.job.said}`, { class: "bad" }));
  if (running() || !making) return rows;
  const can = (words) => making.can.includes(words) || Boolean(making.half && making.half.can.includes(words));
  const kids = [];
  if (can("继续制作")) kids.push(button("继续制作", () => remake(), { id: "go-on", class: "go" }));
  if (can("隔离这半份")) {
    kids.push(button("隔离未完成的文件", async () => {
      if (await sure("隔离未完成的文件", ["没有做完的文件移到一边，不删除；已有各版不变。隔离以后可以重新制作。"], "隔离")) await started("drop_half_web", { version: making.half.version });
    }, { id: "set-aside" }));
  }
  if (can("修复阅读版")) kids.push(button("修复阅读版", () => started("revise_remake", {}), { id: "repair", class: "go" }));
  if (can("更新阅读版")) {
    const count = pending && pending.saved ? pending.saved : making.changes.length;
    kids.push(button(count ? `更新阅读版（${count} 处）` : "更新阅读版", () => remake(), { id: "update", class: "go" }));
  }
  if (kids.length) rows.push(el("p", {}, pending && pending.saved && making.state === "有改动" ? `已存 ${pending.saved} 处，阅读版还未更新。` : making.words, kids));
  return rows;
};

/* 更新阅读版。书里有没办成的地方、还没点过头的，先列给他看 */
const remake = async (modes) => {
  const got = await look("revise_figures", modes ? { modes } : {});
  if (got.confirm && !await sure("有缺项，请先看过再生成阅读版", [...got.missing, "照这样生成，阅读版里会写明缺在哪里。"], "已看过缺项，生成阅读版")) return;
  // 改过的、断在半路的走重制；书没有改，是附项办到了，照现在这份书另要一版。附项还没齐的先不抄整页原图
  const again = !modes && (pending && pending.saved || making && making.half);
  await started(again ? "revise_remake" : "new_web", { ...(modes ? { modes } : {}), ...(got.confirm ? { confirm: got.confirm } : {}),
    ...(!again && making && making.lacking.length ? { scope: "正文" } : {}) });
};
const started = async (action, more) => {
  await act(action, more);
  mine = true;
  await follow();
};
/* 有命令在跑就隔一会儿看一眼，办完把这一页带到新的一版，还停在原处；正写着字的不替他换 */
let following = false;
const follow = async () => {
  if (following) return;
  following = true;
  try {
    do {
      await refresh(false);
      if (!running()) break;
      drawBanner();
      await new Promise((done) => setTimeout(done, 700));
    } while (true);
    await refresh(true);
    if (mine && state.job && !state.job.code && state.latest && state.latest !== version && !typing()) {
      await show(state.latest);
      tell(`阅读版已更新到 ${state.latest}，阅读位置不变。`);
    }
  } finally { following = false; }
  mine = false;
  drawBanner();
};
const refresh = async (whole = true) => {
  state = { ...await look("reading_state"), prefs };
  $("sham").hidden = !state.sham;
  if (!whole || !state.versions.length) return;
  making = await look("reading_make").catch(() => null);
  pending = making && making.pending;
};

/* 卷首写明这是先读的一版、还缺什么。缺的随办随变，所以现问，不写死在成品里 */
const drawOwed = () => {
  main.querySelector(".owed")?.remove();
  if (scopeOf(version) !== "正文") return;
  const lacks = (making && making.lacking) || [];
  main.querySelector(".start")?.after(el("div", { class: "owed" }, p("这是先读的一版，正文已完成。"),
    lacks.length ? [p("还没有："), el("ul", {}, lacks.map((x) => el("li", { text: x.words || `${x.what}：${x.state}` }))), p("补齐以后顶部会有提示，换版后阅读位置不变。")]
      : p("所选的附项都已处理完，可以换到完整的一版。")));
};

/* ---------- 打开一版 ---------- */

const load = async (wanted) => {
  const reply = await fetch(`/read/text?${new URLSearchParams({ book: name, id: bookId, v: wanted })}`);
  if (!reply.ok) throw new Error((await reply.json()).error);
  const html = await reply.text();
  version = wanted;
  const links = render(html);
  apply();
  const select = $("version");
  select.replaceChildren(...state.versions.map((v) => el("option", { value: v,
    text: `${v}${v === state.latest ? "（最新）" : ""}${scopeOf(v) === "正文" ? "（先读，只有正文）" : ""}` })));
  select.value = wanted;
  history.replaceState(null, "", `/read?${new URLSearchParams({ book: name, id: bookId, v: wanted })}`);
  drawOwed();
  const edition = select.firstChild;
  // 层级回件可能晚于读者打开目录。此时替换按钮会丢掉键盘焦点和展开位置。
  look("reading_outline", { v: wanted }).then((got) => {
    if (!got.rows.length) return;
    const update = () => {
      if (version !== wanted || !select.firstChild || select.firstChild !== edition) return;
      if ($("toc").open) $("toc").addEventListener("close", update, { once: true });
      else drawToc(links, got.rows);
    };
    update();
  }, () => {});
};

/* 上回读到的那几个字在这一段里只有一处，就照字认；没有的停在段首 */
const byWords = (seg, spot) => {
  const text = spot.near && readBox(seg), words = text ? nodesOf(text).map((x) => x.n.data).join("") : "";
  const at = words.indexOf(spot.near);
  return at >= 0 && words.indexOf(spot.near, at + 1) < 0 ? { seg, segment: seg.dataset.seg, offset: at, dy: spot.dy || 0 } : { seg, segment: seg.dataset.seg };
};

/* 到“from 版的 spot 那一处”在这一版里的地方，交回到了没有。spot.head 是记着的那一段开头，用来认是不是同一处 */
const arrive = async (spot, from, marked) => {
  const head = spot.head ?? null;
  let seg = segments.get(spot.segment), at = null;
  if (from === version) {
    if (seg && (head === null || headOf(seg) === head)) at = { ...spot, seg };
    else { say("上次读到的位置和这一版对不上，没有跳转。"); return false; }
  } else if (from || !seg) {
    const got = await look("find_place", { v: version, segment: spot.segment, from_v: from, near: spot.near });
    seg = got.segment ? segments.get(got.segment) : null;
    if (!seg || got.kind === "same" && head !== null && headOf(seg) !== head) {
      lost = { said: got.segment ? "上次读到的位置和这一版对不上，没有跳转。" : got.said, choices: got.choices, head: (spot.near || head || "").slice(0, 16), from, spot };
      tell(lost.said);
      return false;
    }
    say(got.said);
    at = got.kind === "same" ? { ...spot, seg } : byWords(seg, spot);
  } else at = { seg, segment: spot.segment };
  drawBanner();  // 提示占的高先定下来，再跳
  await go(at);
  if (marked) flash(at.seg);
  return true;
};

/* 读着换版次。spot 不给就是眼前这一处；侧栏开着的，换过去还开着那一段 */
const show = async (wanted, spot = null) => {
  const at = spot || current(), from = version, open = side.hidden ? null : sideSid;
  const going = at && { ...at, head: at.head ?? (at.seg ? headOf(at.seg) : null) };
  closeNote();
  notes_.clear();
  lost = before = null;
  $("return").hidden = true;
  try {
    await load(wanted);
    if (open) { if (segments.has(open)) openSide(segments.get(open), sideTab, false); else closeSide(false); }
    if (!going || await arrive(going, spot ? wanted : from, !open)) keep();
    if (open && segments.has(open)) flash(segments.get(open));  // 开着侧栏的，要看的是刚改过的那一段
  } catch (error) { say(error.message); }
  drawBanner();
};

const open_ = async () => {
  if (!name || !bookId) throw new Error("请从书房打开一本书。");
  $("shelf").href = `/#/book/${encodeURIComponent(name)}`;
  $("shelf").textContent = "回到这本书";
  state = await look("reading_state");
  $("sham").hidden = !state.sham;  // 先占好顶栏的高，再定位；晚一步出来会把读着的那一行压到栏底
  prefs = state.prefs;
  apply();
  say(state.notice);
  if (!state.versions.length) throw new Error("这本书还没有阅读版。");
  const spot = state.position;
  const linked = /^#U\d{4,}$/.test(location.hash) ? location.hash.slice(1) : "";
  let wanted = asked.get("v") || (spot && spot.v) || state.latest;
  if (!state.versions.includes(wanted)) {
    // 当前这一版的文件不见了：不拿别的旧版顶，让他自己选
    if (!state.latest) throw new Error("当前这一版的文件找不到了。请回到这本书，在“导出与版本”里修复阅读版，或者打开旧版。");
    if (wanted) say(`${wanted} 打不开，已换成最新的 ${state.latest}。`);
    wanted = state.latest;
  }
  await load(wanted);
  drawBanner();  // 提示占的高先定下来，再跳
  if (linked) {
    // 链接点名的段。记着的正是它，就连段首的字一起认；这一版没有的，由后台从有它的那一版去找
    const known = spot && spot.segment === linked ? spot : null;
    if (await arrive({ segment: linked, ...(known ? { head: known.head } : {}) }, known ? known.v : segments.has(linked) ? version : "", true)) keep();
  } else if (spot) {
    if (await arrive(spot, spot.v, false) && spot.v !== version) keep();
  }
  if (!aim) settle();
  drawBanner();
  await refresh(true);
  drawOwed();
  drawBanner();
  if (running()) follow();
};

document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState === "hidden") { if (dirty) keep(true); return; }
  if (!state) return;
  try {
    await refresh(true);
    drawOwed();
    drawBanner();
    if (running()) follow();
  } catch { /* 工作台关了；照旧读手上这一版 */ }
});

/* ---------- 排版 ---------- */

const CHOICES = {
  size: [16, 18, 20, 22, 24, 28].map((v) => [v, `${v}`]),
  line: [[1.6, "紧凑"], [1.85, "适中"], [2.2, "宽松"]],
  paper: [["auto", "跟随系统"], ["cream", "米黄"], ["white", "纸白"], ["night", "深色"]],
  width: [[28, "窄，约 28 字"], [34, "中，约 34 字"], [40, "宽，约 40 字"]],
  columns: [[true, "左右两栏"], [false, "上下排列"]],
};
const apply = () => {
  root.dataset.paper = prefs.paper;
  if (prefs.paper === "auto") delete root.dataset.look; else root.dataset.look = prefs.paper === "night" ? "dark" : "light";
  root.style.setProperty("--size", `${prefs.size}px`);
  root.style.setProperty("--lead", `${prefs.line}`);
  root.style.setProperty("--width", `${prefs.width}`);
  main.classList.toggle("both", prefs.view === "both");
  main.classList.toggle("source-view", prefs.view === "source");
  main.classList.toggle("columns", prefs.columns);
  for (const x of document.querySelectorAll("[data-view]")) x.setAttribute("aria-pressed", String(x.dataset.view === prefs.view));
  for (const select of document.querySelectorAll("[data-pref]")) select.value = String(prefs[select.dataset.pref]);
};
const change = async (key, value) => {
  let at = current();
  if (at && key === "view" && [prefs.view, value].includes("source")) at = { seg: at.seg, segment: at.segment, ratio: at.ratio, dy: at.dy > 0 ? at.dy : 0 };  // 换了一种字，字数对不上，照高矮的比例
  prefs = { ...prefs, [key]: value };
  apply();
  if (at && window.scrollY > 0) await go(at);
  try {
    const got = await act("set_reading", { prefs });
    say(got.notice);
  } catch (error) { say(error.message); }
};
for (const select of document.querySelectorAll("[data-pref]")) {
  const key = select.dataset.pref;
  select.append(...CHOICES[key].map(([value, words]) => el("option", { value: String(value), text: words })));
  select.addEventListener("change", () => change(key, CHOICES[key].find(([v]) => String(v) === select.value)[0]));
}
$("version").addEventListener("change", (event) => { $("toc").close(); show(event.target.value); });

/* 历次各版：在的可以只读地看，文件丢了、依据还在的可以补制 */
$("editions").addEventListener("toggle", async () => {
  if (!$("editions").open) return;
  const box = $("editions-list");
  box.replaceChildren(p("正在读取……", { class: "soft" }));
  try {
    const { versions } = await look("revise_versions");
    box.replaceChildren(el("ul", {}, versions.toReversed().map((v) => el("li", {}, `${v.version}${v.version === version ? "（正在看）" : ""}`,
      v.changes.length ? `：${v.changes.join("；")}` : "",
      v.exists ? v.version === version ? null : button("只读打开这一版", () => { $("toc").close(); return show(v.version); }, { "aria-label": `看 ${v.version}` })
        : v.restored_as.length ? `（文件丢失，已补制成 ${v.restored_as.join("、")}）`
          : v.can_restore ? button("补制当时的版本", () => { $("toc").close(); return started("revise_remake", { version: v.version }); }, { "aria-label": `补制 ${v.version}` })
            : "（文件丢失，依据不全，不能补制）"))));
  } catch (error) { box.replaceChildren(p(error.message, { class: "bad" })); }
});

/* ---------- 原页：侧栏里的和满窗的是同一套 ---------- */

const pageNo = (file) => Number(file.match(/\d+/)[0]);
/* open(file, spots)：spots 是 {页号: [标在页上的几处]}。键只在这一层里头管用 */
const leafView = (box, extra) => {
  let page = 0, zoom = 1, spots = {}, drag = null;
  const title = el("span", { class: "leaf-title", role: "status" }), hint = p("", { class: "leaf-note" });
  const image = el("img", { alt: "", draggable: "false" }), leaf = el("div", { class: "leaf" }, image);
  const sheet = el("div", { class: "sheet", tabindex: "0", "aria-label": "页图。左右键翻页，加减键放大缩小，0 复位" }, leaf);
  const key = (id, words, work, props = {}) => el("button", { type: "button", "data-leaf": id, text: words, onclick: work, ...props });
  const back = key("prev", "上一页", () => turn(page - 1)), next = key("next", "下一页", () => turn(page + 1));
  const out = key("out", "缩小", () => size(zoom / 1.4)), in_ = key("in", "放大", () => size(zoom * 1.4)), reset = key("reset", "复位", () => size(1));
  box.append(el("div", { class: "leaf-bar" }, title, back, next, out, in_, reset, extra(() => pages[page], () => spots)), sheet, hint);
  const size = (wanted) => {
    const x = (sheet.scrollLeft + sheet.clientWidth / 2) / (sheet.scrollWidth || 1), y = (sheet.scrollTop + sheet.clientHeight / 2) / (sheet.scrollHeight || 1);
    zoom = Math.min(Math.max(wanted, 0.5), 5);
    leaf.style.width = `${zoom * 100}%`;
    sheet.scrollLeft = x * sheet.scrollWidth - sheet.clientWidth / 2;
    sheet.scrollTop = y * sheet.scrollHeight - sheet.clientHeight / 2;
    out.disabled = zoom <= 0.5;
    in_.disabled = zoom >= 5;
  };
  const toMark = () => {
    const first = leaf.querySelector(".mark");
    if (first) sheet.scrollTop = first.offsetTop - sheet.clientHeight / 4;
  };
  const turn = (n) => {
    if (n < 0 || n >= pages.length) return;
    page = n;
    const no = pageNo(pages[n]), words = `原书第 ${no} 页`, marks = spots[no] || [];
    title.textContent = `${words}，共 ${pages.length} 页`;
    image.alt = words;
    image.src = fileUrl(pages[n]);
    for (const old of leaf.querySelectorAll(".mark")) old.remove();
    for (const m of marks) {
      if (!m.box && !m.band) continue;
      const mark = el("div", { class: m.box ? "mark" : "mark about" });
      const [left, top, right, bottom] = m.box || [0, m.band[0], 1, m.band[1]];
      Object.assign(mark.style, { left: `${left * 100}%`, top: `${top * 100}%`, width: `${(right - left) * 100}%`, height: `${(bottom - top) * 100}%` });
      leaf.append(mark);
    }
    const about = marks.filter((m) => !m.box);
    hint.textContent = about.length ? `约在此处，位于这一页的${[...new Set(about.map((m) => m.pos))].join("、")}。标出的是大致范围，照录时没有记录坐标。`
      : marks.length ? "框出来的就是这一处。" : Object.keys(spots).length ? "这一段不在这一页上。" : "";
    const span = Object.keys(spots).sort((a, b) => Number(a) - Number(b));
    if (span.length > 1) hint.textContent += ` 本段按原书第 ${span.join("、")} 页顺读，翻页后恢复原大小，双击可放大。`;
    size(1);
    sheet.scrollTo(0, 0);
    if (image.complete) toMark(); else image.addEventListener("load", toMark, { once: true });
    back.disabled = n === 0;
    next.disabled = n === pages.length - 1;
  };
  image.addEventListener("dblclick", () => size(zoom > 1 ? 1 : 2));
  box.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.altKey || event.metaKey || event.target.matches("input, textarea, select")) return;
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (event.key === "+" || event.key === "=") size(zoom * 1.4);
    else if (event.key === "-") size(zoom / 1.4);
    else if (event.key === "0") size(1);
    else if (step && !(zoom > 1 && event.target === sheet)) turn(page + step);  // 放大以后，方向键先用来挪图
    else return;
    event.preventDefault();
  });
  sheet.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "mouse" || event.button) return;
    drag = [event.clientX, event.clientY];
    sheet.setPointerCapture(event.pointerId);
    sheet.classList.add("dragging");
  });
  sheet.addEventListener("pointermove", (event) => {
    if (!drag) return;
    sheet.scrollBy(drag[0] - event.clientX, drag[1] - event.clientY);
    drag = [event.clientX, event.clientY];
  });
  for (const kind of ["pointerup", "pointercancel"]) sheet.addEventListener(kind, () => { drag = null; sheet.classList.remove("dragging"); });
  return { open: (file, marked = {}) => { spots = marked; turn(Math.max(pages.indexOf(file), 0)); } };
};
const bigLeaf = leafView(viewer, () => el("button", { type: "button", id: "viewer-close", text: "关闭", onclick: () => viewer.close() }));
const openPage = (file, marks) => {
  if (!pages.includes(file)) return;
  viewer.showModal();  // 关掉时浏览器把焦点还给点开它的那一处
  bigLeaf.open(file, marks);
};

/* ---------- 侧栏：原文、原页、改这一段。点到哪一段才取哪一段的 ---------- */

let sideSid = "", sideTab = "source", sideTurn = 0;
const written = new Map();   // 段号 → 写了还没存的字；换段、换页签、关侧栏都留着
const sourcesOf = new Map(); // “版 段号” → 来处
const TABS = ["source", "page", "edit"];
const typing = () => [...written.values()].some((x) => Object.keys(x).length) || Boolean(document.activeElement?.matches(".side textarea"));

const openSide = async (seg, tab = sideTab, focus = true) => {
  const first = side.hidden;
  sideSid = seg.dataset.seg;
  sideTab = tab;
  const change = () => {
    main.querySelector(".seg.here")?.classList.remove("here");
    seg.classList.add("here");
    side.hidden = false;
    document.body.classList.add("with-side");
  };
  stopAt(seg);
  drawSide();
  if (first || innerWidth < 760) {
    await holding(seg, change);
    // 底张盖住了点的那一段，就把它挪到上面露出来
    if (innerWidth < 760 && seg.getBoundingClientRect().bottom > side.getBoundingClientRect().top) await go({ seg, dy: 0, held: true });
  } else change();
  if (focus) $(`tab-${sideTab}`).focus({ preventScroll: true });
};
const closeSide = async (focus = true) => {
  if (side.hidden) return;
  const seg = segments.get(sideSid), change = () => {
    main.querySelector(".seg.here")?.classList.remove("here");
    side.hidden = true;
    document.body.classList.remove("with-side");
  };
  sideTurn += 1;
  sideSid = "";
  if (seg) await holding(seg, change); else change();
  if (focus && seg) seg.focus({ preventScroll: true });
};
$("side-close").addEventListener("click", () => closeSide());

const placeWords = (seg) => {
  const nos = seg.dataset.pages.split(" ").filter(Boolean).map(pageNo), number = seg.querySelector(".note-no")?.textContent || "";
  return `${seg.dataset.role}${number ? ` ${number}` : ""}，原书第 ${nos.join("、")} 页`;
};
const drawSide = () => {
  const seg = segments.get(sideSid), body = $("side-body"), turn = sideTurn += 1;
  $("side-title").textContent = placeWords(seg);
  $("tab-edit").textContent = seg.dataset.role === "图" ? "改这张图" : "改这一段";
  for (const tab of TABS) {
    const x = $(`tab-${tab}`), on = tab === sideTab;
    x.setAttribute("aria-selected", String(on));
    x.tabIndex = on ? 0 : -1;
  }
  body.setAttribute("aria-labelledby", `tab-${sideTab}`);
  body.scrollTop = 0;
  const late = () => turn !== sideTurn;
  const put = (...kids) => { if (!late()) body.replaceChildren(...kids.flat(Infinity).filter(Boolean)); };
  ({ source: drawSource, page: drawPage, edit: drawEdit })[sideTab](seg, put, late).catch((error) => {
    put(p(error.message, { class: "bad" }), button("重试", () => drawSide()));
  });
};
const pickTab = (tab) => { sideTab = tab; drawSide(); $(`tab-${tab}`).focus({ preventScroll: true }); };
document.querySelector(".tabs").addEventListener("click", (event) => { const x = event.target.closest("[role=tab]"); if (x) pickTab(x.id.slice(4)); });
document.querySelector(".tabs").addEventListener("keydown", (event) => {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!step) return;
  event.preventDefault();
  pickTab(TABS[(TABS.indexOf(sideTab) + step + TABS.length) % TABS.length]);
});

const fetchSources = async (sid) => {
  const key = `${version} ${sid}`;
  if (!sourcesOf.has(key)) sourcesOf.set(key, (await look("reading_sources", { v: version, segment: sid })).parts);
  return sourcesOf.get(key);
};
const spotsOf = (parts) => {
  const spots = {};
  for (const part of parts) spots[part.page] = [...(spots[part.page] || []), ...part.marks];
  return spots;
};

/* 原文：先放页面上现有的字，来处取到了再一页一截分开 */
const drawSource = async (seg, put) => {
  const own = seg.querySelector(".src-text") || (["没译成", "不译"].includes(seg.dataset.state) && seg.querySelector(".text")) || null;
  const words = own ? own.textContent : "";
  const mine = seg.dataset.mine ? p(`${seg.dataset.mine}。`, { class: "by-reader" }) : null;
  put(mine, el("div", { class: "part" }, p(words || "这一段没有字。", { lang: "und" })));
  const parts = await fetchSources(seg.dataset.seg);
  put(mine, parts.length > 1 ? p(`这一段跨 ${new Set(parts.map((x) => x.page)).size} 页，分 ${parts.length} 部分。`, { class: "soft" }) : null, parts.map((part) => el("div", { class: "part" },
    button(`看原书第 ${part.page} 页${part.marks.length ? `，${[...new Set(part.marks.map((m) => m.pos))].join("、")}` : ""}`, () => { pageWanted = part.page; pickTab("page"); }),
    p(part.text || "（没有字）", { lang: "und" }))));
};

let pageWanted = 0;
const drawPage = async (seg, put, late) => {
  const box = el("div"), parts = await fetchSources(seg.dataset.seg), spots = spotsOf(parts);
  const nos = [...new Set(parts.map((x) => x.page))], wanted = nos.includes(pageWanted) ? pageWanted : nos[0];
  pageWanted = 0;
  if (late()) return;
  const file = (no) => pages.find((f) => pageNo(f) === no);
  const leaf = leafView(box, (now, marked) => el("button", { type: "button", "data-leaf": "full", text: "全窗查看", onclick: () => openPage(now(), marked()) }));
  put(nos.length > 1 ? el("div", { class: "acts" }, nos.map((no) => button(`第 ${no} 页的部分`, () => leaf.open(file(no), spots)))) : null, box);
  leaf.open(file(wanted), spots);
};

/* ---------- 改这一段 ---------- */

/* 前后两种写法，只标不一样的那一截 */
const differ = (a, b) => {
  const x = Array.from(a), y = Array.from(b), least = Math.min(x.length, y.length);
  let i = 0, j = 0;
  while (i < least && x[i] === y[i]) i += 1;
  while (j < least - i && x[x.length - 1 - j] === y[y.length - 1 - j]) j += 1;
  const cut = (t, from, to) => t.slice(from, to).join("");
  return el("p", { class: "diff" }, cut(x, 0, i), x.length - j > i ? el("del", { text: cut(x, i, x.length - j) }) : null,
    y.length - j > i ? el("ins", { text: cut(y, i, y.length - j) }) : null, cut(x, x.length - j));
};
const list = (rows) => rows && rows.length ? el("ul", {}, rows.map((x) => el("li", {}, x))) : null;
const field = (words, control) => { control.id = `f-${fieldNo += 1}`; return [el("label", { for: control.id, text: words }), control]; };
let fieldNo = 0;
const amount = (offer, n) => (offer.currency === "Token" ? `${short(n)} Token` : `${(n / offer.per).toLocaleString("zh-CN", { maximumFractionDigits: 4 })} ${offer.currency}`);

/* ---------- 数字：和工作台同一套规则，那边的脚本这一页引不进来 ---------- */

const natural = (n) => (Number.isSafeInteger(n) && n >= 0 ? BigInt(n) : null);
const whole = (n) => (natural(n) === null ? "未知" : String(n).replace(/\B(?=(\d{3})+$)/g, ","));
/* 最多两位小数，不是整整好的加“约”；舍入会跨到下一档的写 <1M，不写成 1M */
const short = (n) => {
  const v = natural(n);
  if (v === null) return "未知";
  if (v < 1000n) return String(v);
  const [unit, sign] = v >= 1000000n ? [1000000n, "M"] : [1000n, "K"], cents = (v * 100n + unit / 2n) / unit;
  if (sign === "K" && cents >= 100000n) return "<1M";
  const tail = String(cents % 100n).padStart(2, "0").replace(/0+$/, "");
  return `${cents * unit === v * 100n ? "" : "约"}${whole(Number(cents / 100n))}${tail && `.${tail}`}${sign}`;
};
/* 读者填的上限 → 交给后台的字。不四舍五入，不猜逗号；写错了说哪里不对 */
const capRead = (text, unit) => {
  const t = text.replace(/，/g, ",").trim().replace(/\s*Token$/i, "").trim();
  if (!t) throw new Error("请填写上限");
  if (unit !== "Token") {
    if (!/^\d{1,13}(\.\d{1,6})?$/.test(t) || !Number(t)) throw new Error("请填写大于 0 的数，不带逗号");
    return t;
  }
  const m = t.match(/^(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([KkMm万]?)$/);
  if (!m) throw new Error("格式不对，可填 1000000、1,000,000、800K、1.5M 或 80万");
  const part = m[2] || "", base = 10n ** BigInt(part.length);
  const all = BigInt(m[1].replace(/,/g, "") + part) * { "": 1n, k: 1000n, m: 1000000n, "万": 10000n }[m[3].toLowerCase()];
  if (all % base) throw new Error("换算后不是整数 Token，请直接填写完整数字");
  if (!all) throw new Error("上限必须大于 0");
  if (all / base > 10n ** 12n) throw new Error("数值超出可用范围，最多 1,000,000,000,000");
  return String(all / base);
};

/* ---------- 发送以前 ---------- */

/* 精确数值：逐项抄不带分隔的整数。浏览器不让写剪贴板的，替他选中 */
const exactFold = (rows) => el("details", {}, el("summary", { text: "精确数值" }), el("div", { class: "exact" }, rows.map(([words, n]) => {
  const out = el("span", { text: whole(n) });
  return [el("span", { text: words }), out, natural(n) === null ? el("span") : button("复制", async () => {
    try { await navigator.clipboard.writeText(String(n)); tell(`已复制：${n}`); }
    catch { out.textContent = String(n); getSelection().selectAllChildren(out); tell("浏览器不允许直接复制，已选中，请按 Ctrl+C。"); }
  }, { "aria-label": `复制${words}的整数` })];
})));
/* 花钱的只从这里点出去：件数在最前，哪一样不知道就写“未知” */
const sureSend = (offer, where) => sure("将发送 1 项", [el("dl", { class: "says" }, [
  ["发哪一项", `复看 · ${where}`], ["接收方", `${offer.connector}，模型 ${offer.model}`], ["内容", (offer.sends || offer.scope || []).join("；") || "未知"],
  ["新增预留", `最多 ${amount(offer, offer.estimate["最高"])}，出错重试也算在内`],
  ["费用", !offer.real ? "模拟服务，不产生费用" : offer.money?.next ? `按所填费率估算，每次请求最多 ${offer.money.next} ${offer.money.currency}，以服务商的账单为准` : "未知，没有可以用来估算的费率"],
  ["授权范围", `只限这一次复看，累计上限 ${amount(offer, offer.cap_micros)}`],
  ["停止后", "不再开始新的请求。已经开始的请求不能撤回，可能仍会上传、返回并计费。"],
].map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]))], "确认发送这 1 项");

const drawEdit = async (seg, put, late) => {
  const sid = seg.dataset.seg;
  put(p("正在读取……", { class: "soft" }));
  let v;
  [v, pending] = await Promise.all([look("revise_segment", { id: sid }), look("revise_pending")]);
  if (late()) return;
  const mineText = written.get(sid) || {}, gate = pending.gate, result = el("div", { class: "result" }), paid = el("div");
  const redraw = (said) => { drawSide(); if (said) { tell(said); lastSaid = said; } };
  /* 一格字：写了没存的留着，存成草稿的也认 */
  const box = (key, was, do_, id, props) => {
    const draft = pending.drafts.find((x) => x.do === do_ && x.id === id);
    const area = el("textarea", { ...props, value: mineText[key] ?? (draft ? draft.text : was) });
    const note_ = () => {
      const now = { ...(written.get(sid) || {}) };
      if (area.value === was) delete now[key]; else now[key] = area.value;
      if (Object.keys(now).length) written.set(sid, now); else written.delete(sid);
      result.replaceChildren();
    };
    area.addEventListener("input", note_);
    if (area.value !== was) written.set(sid, { ...(written.get(sid) || {}), [key]: area.value });
    return { key, area, was, do_, id, draft };
  };
  const words = box("words", v.words, "改译文", sid, {}), source = box("source", v.source, "改原文", sid, { lang: "und" });
  const notes = v.ai_notes.map((n) => ({ ...box(n.id, n.text, "改注", n.id, { class: "short" }), n }));
  const boxes = [words, source, ...notes], changed = () => boxes.filter((x) => x.area.value !== x.was);
  const seen = (x) => (x.n ? x.n.seen : v.seen);
  const items = () => changed().map((x) => ({ do: x.do_, id: x.id, seen: seen(x), text: x.area.value }));

  /* 落笔。三种不能直接写的各有各的话：要先点头的、看过以后又变了的、碰到你先前改定过的 */
  const settle = async (action, ask, saved) => {
    const got = await act(action, ask);
    if (got.asks) return await sure("还没有保存，请先确认", got.asks, "确认修改") ? settle(action, { ...ask, confirm: got.confirm }, saved) : null;
    if (got.outdated || got.guarded) { redraw(got.said); return null; }
    for (const x of saved || []) { const left = written.get(sid) || {}; delete left[x.key]; if (!Object.keys(left).length) written.delete(sid); }
    pending = await look("revise_pending");
    redraw(got.same ? "和现在的内容相同，没有改动。" : [...got.done.said, ...got.done.hints, got.making ? "正在更新阅读版，完成后自动换到新版，阅读位置不变。" : pending.saved ? `已存 ${pending.saved} 处，阅读版还未更新。` : "",
      got.ripple ? `有 ${got.ripple} 段可能需要跟着改。` : ""].filter(Boolean).join("\n"));
    if (got.making) { mine = true; follow(); } else { refresh(true).then(drawBanner); }
    return got;
  };
  /* 先做给他看：差在哪里、会销掉什么、牵连到谁。点了头才写 */
  const preview = async (rows, saved) => {
    const got = await look("revise_preview", { items: rows });
    if (late()) return;
    if (got.outdated) { redraw(got.said); return; }
    const one = got.changes.find((x) => x.id === sid), sides = one && one.before && one.after ? ["words", "source"].filter((k) => one.before[k] !== one.after[k]) : [];
    const batch = el("input", { type: "checkbox" });
    batch.checked = pending.batch;
    const impact = got.impact || [];
    result.replaceChildren(...[el("div", { class: "box", tabindex: "-1" }, el("h3", { text: "修改后的样子，还没有保存" }),
      sides.map((k) => [p(k === "words" ? "译文" : "原文", { class: "soft" }), differ(one.before[k], one.after[k])]),
      rows.filter((x) => x.do === "改注").map((x) => [p("AI 注", { class: "soft" }), differ(notes.find((n) => n.id === x.id).was, x.text)]),
      sides.length ? null : list(got.said),
      got.asks.length ? el("div", { class: "box risk" }, el("b", { text: "请先确认：" }), list(got.asks)) : null,
      list(got.hints),
      impact.length ? el("details", {}, el("summary", { text: `可能需要跟着改的有 ${impact.length} 处` }),
        list(impact.map((x) => `${label(x.id)}${x.locked ? "（你改定过，模型不会改动）" : ""}：${[x.why].flat().join("；")}`)), p(got.may_miss || "", { class: "soft" }))
        : p("没有找到需要跟着改的地方。", { class: "soft" }),
      el("label", { class: "tick" }, batch, "暂不更新，改完几处再一起更新阅读版"),
      el("div", { class: "acts" },
        button("保存修改", () => settle("revise", { items: rows, make: !batch.checked, ...(got.token ? { confirm: got.token } : {}),
          ...(saved && saved.length === 1 && saved[0].draft ? { draft: saved[0].draft.draft } : {}) }, saved), { class: "go", id: "commit" }),
        button("取消", () => { result.replaceChildren(); words.area.focus(); })),
      p("只在本机保存，不发送，不产生费用。保存以后，模型不会改动这些字。", { class: "soft" }))].filter(Boolean));
    batch.addEventListener("change", () => act("revise_batch", { on: batch.checked }).catch((e) => fail(e, batch)));
    result.firstChild.focus({ preventScroll: true });
    result.scrollIntoView({ block: "nearest" });
  };
  const drafts = async () => {
    for (const x of changed()) await act("revise_draft", { do: x.do_, id: x.id, text: x.area.value, seen: seen(x) });
    for (const x of changed()) delete (written.get(sid) || {})[x.key];
    redraw("草稿已保存，只存在本机，译文和正在进行的任务都没有变。");
  };

  const said = lastSaid;
  lastSaid = "";
  put(
    said ? el("div", { class: "box", id: "edit-said" }, said.split("\n").map((x) => p(x))) : null,
    v.figure_mode ? figureBox(v, sid) : null,
    version !== state.latest ? p(`当前阅读的是 ${version}。这里修改的是当前译文，旧版不变。`, { class: "soft" }) : null,
    gate.can ? null : el("div", { class: "box risk" }, p(gate.why)),
    Object.entries(v.protected).map(([k, w]) => p(`${k}是${w}，已锁定，模型不会改动。`, { class: "soft" })),
    v.reasons.length ? p(v.reasons.join("；"), { class: "bad" }) : null,
    v.ripple.length ? el("div", { class: "box" }, p(`可能需要跟着改：${v.ripple.join("；")}。`), el("div", { class: "acts" },
      button("已看过，不用改", () => settle("revise", { items: [{ do: "不用动", id: sid, seen: v.seen }] })))) : null,
    v.advice.length ? [el("h3", { text: "待处理的建议" }), v.advice.map((a) => adviceBox(a, settle))] : null,
    boxes.some((x) => x.draft) ? p("下面是已保存的草稿，还没有写进书稿。", { class: "soft" }) : null,
    field("译文", words.area),
    el("details", source.area.value !== source.was ? { open: true } : {}, el("summary", { text: "原文照录有误，修改原文" }), field("原文", source.area)),
    notes.map((x) => {
      const loose = pending.loose_notes.find((n) => n.id === x.n.id), hang = el("input", { type: "text", maxlength: "60" });
      return [field(`AI 注${x.n.by === "读者" ? "（你改定的）" : ""}${x.n.quote ? `，注在“${x.n.quote}”` : ""}`, x.area),
        loose ? el("div", { class: "box risk" }, p(`待定位：${loose.why}。`), field("改挂到译文哪几个字后面", hang), el("div", { class: "acts" },
          button("预览", () => preview([{ do: "挂注", id: x.n.id, seen: x.n.seen, quote: hang.value }])))) : null,
        el("div", { class: "acts" }, button("删除这条注", () => preview([{ do: "删注", id: x.n.id, seen: x.n.seen }])))];
    }),
    p("〔注 1〕这样的记号是注号，请保留。删掉它就是删除这个注号，保存以前会再确认。", { class: "soft" }),
    el("div", { class: "acts" },
      gate.can ? button("预览修改", async () => {
        if (!changed().length) { result.replaceChildren(p("没有改动。", { class: "soft" })); tell("没有改动。"); return; }
        await preview(items(), changed());
      }, { class: "go", id: "preview" }) : null,
      button("保存为草稿", async () => { if (changed().length) await drafts(); else tell("没有改动。"); }),
      boxes.some((x) => x.draft) ? button("丢弃草稿", async () => {
        for (const x of boxes) if (x.draft) await act("revise_draft", { drop: true, draft: x.draft.draft });
        written.delete(sid);
        redraw("草稿已丢弃。");
      }) : null),
    result,
    pending.undo || pending.redo ? el("div", { class: "acts" },
      pending.undo ? button(`撤销上一次改动（${stepWords(pending.undo)}）`, () => settle("revise_undo", { number: pending.undo.number }), { id: "undo" }) : null,
      pending.redo ? button(`重做（${stepWords(pending.redo)}）`, () => settle("revise_undo", { number: pending.redo.number, redo: true })) : null) : null,
    askBox(v, sid, paid, late),
    el("details", {}, el("summary", { text: `历次译文（${v.versions.length} 版）` }), v.versions.toReversed().map((x) => [
      p(`第 ${x.no} 版${x.now ? "（现在用的）" : ""}，${x.how}`, { class: "soft" }), p(x.words, { class: "diff" }),
      x.now ? null : button("采用这一版译文", () => preview([{ do: "用旧稿", id: sid, seen: v.seen, no: x.no }]))])));
};
let lastSaid = "";
const stepWords = (step) => (step.places || []).map((x) => (segments.has(x.id) ? x.what.replace(x.id, `“${headOf(segments.get(x.id)).slice(0, 8)}……”`) : x.what)).join("、") || step.what;
const label = (id) => { const seg = segments.get(id); return seg ? `${placeWords(seg)}“${headOf(seg).slice(0, 12)}……”` : id === "导读" ? "导读" : id; };

const adviceBox = (a, settle) => {
  const stay = ["维持", "不动"].includes(a.action), own = el("textarea", { class: "short", value: a.after || a.before || "" });
  const pick = (choice, text) => settle("revise_decide", { picks: [{ id: a.id, choice, ...(text === undefined ? {} : { text }) }], make: !(pending && pending.batch) });
  return el("div", { class: "box", "data-advice": a.id }, el("b", { text: stay ? "建议不改" : `建议${a.action}` }), p(`理由：${a.reason}`),
    a.protected && !stay ? p("这一处是你先前改定的，采纳才会替换。", { class: "bad" }) : null,
    a.before !== null && a.before !== a.after ? differ(a.before, a.after || "") : null,
    el("div", { class: "acts" }, button(stay ? "知道了" : "采纳", () => pick("采纳"), { class: "go" }), stay ? null : button("不采纳", () => pick("不采纳"))),
    a.action === "删注" ? null : el("details", {}, el("summary", { text: "另行改写" }), field(`把整段${a.side}改成`, own), el("div", { class: "acts" }, button("保存改写", () => pick("另改", own.value)))));
};

/* 请模型复看：先列单子，付费的头要在这里点，别处的“继续”不代它 */
const askBox = (v, sid, paid, late) => {
  const question = el("textarea", { class: "short", maxlength: "1000", placeholder: "请写明疑问，例如：这里的“沙洲”指的是哪里？" });
  const quote = el("input", { type: "text", maxlength: "200", value: String(getSelection()).slice(0, 60) });
  const show_ = async (cap = "") => {
    const asking = { kind: "查错", id: sid, seen: v.seen, question: question.value, quote: quote.value };
    if (!question.value.trim()) { question.focus(); throw new Error("请先写明疑问。"); }
    const offer = await look("revise_offer", { look: asking, cap });
    if (late()) return;
    if (offer.outdated) { paid.replaceChildren(p(offer.said, { class: "bad" })); return; }
    const most = offer.estimate["最高"], over = offer.spent + most > offer.cap_micros, whyNot = offer.can_sign === false ? offer.why_not || [] : null, limit = el("input", { type: "text", inputmode: "decimal", value: String(offer.cap_micros / offer.per) });
    const row = (words, n) => el("tr", {}, el("th", { scope: "row", text: words }), el("td", { text: amount(offer, n) }));
    const impact = offer.impact || [];
    paid.replaceChildren(el("div", { class: "box", id: "offer", tabindex: "-1" }, el("h3", { text: "复看报价" }),
      p("确认以后会发送："), list(offer.sends || offer.scope), p(`由 ${offer.connector} 接收，模型 ${offer.model}。`),
      el("table", { class: "sums" }, el("tbody", {}, row("这一次最多（连同出错重发）", most), row("这一次预计", offer.estimate["预计"]), row("已用和未结清预留", offer.spent), row("累计上限", offer.cap_micros))),
      offer.currency === "Token" ? exactFold([["这一次最多", most], ["这一次预计", offer.estimate["预计"]], ["已用和未结清预留", offer.spent], ["累计上限", offer.cap_micros]]) : null,
      p(offer.real ? offer.price_note : `模拟服务，不向外发送，不产生费用。${offer.price_note || ""}`, { class: "soft" }),
      p(`${offer.single ? offer.single.words : ""}`),
      p(impact.length ? `采纳建议以后，可能需要跟着改的有 ${impact.length} 处：${impact.slice(0, 5).map((x) => label(x.id)).join("、")}${impact.length > 5 ? "等" : ""}。` : "采纳建议以后，没有找到需要跟着改的地方。"),
      p(offer.may_miss || "", { class: "soft" }),
      p("返回的只是建议，由你决定是否采纳。发送以后，不论是否采纳都可能计费；再次复看要另行报价。"),
      whyNot ? el("div", { class: "box risk" }, p("现在不能发送："), list(whyNot), el("p", {}, el("a", { href: `/#/book/${encodeURIComponent(name)}`, text: "回到这本书，在“翻译进度”里处理" }))) : null,
      over ? [p("按最高用量算会超过累计上限，不会发送。请先提高上限，再重新计算。", { class: "bad" }), field("累计上限", limit),
        el("div", { class: "acts" }, button("重新计算", () => show_(capRead(limit.value, offer.currency))))] : null,
      el("div", { class: "acts" },
        over || whyNot ? null : button("发送复看…", async () => {
          if (!await sureSend(offer, label(sid))) return;
          await act("revise_ask", { look: asking, token: offer.token, cap });
          paid.replaceChildren(p("已发送。可以继续阅读，返回的建议会列在这里。", { id: "sent" }));
          tell("已发送，等待返回。");
          waitAdvice(sid, offer.case);
        }, { id: "pay" }),
        button("取消", () => { paid.replaceChildren(); question.focus(); }))));
    paid.firstChild.focus({ preventScroll: true });
    paid.scrollIntoView({ block: "nearest" });
  };
  return el("details", { id: "ask-model" }, el("summary", { text: "请模型复看这一段（会计费，先看报价）" }),
    p("把这一段的原页图、原文、译文和有关的注发给模型复看一次。", { class: "soft" }), field("疑问", question), field("针对哪几个字（可不填）", quote),
    el("div", { class: "acts" }, button("查看报价", () => show_(), { id: "see-offer" })), paid);
};
const waitAdvice = async (sid, number) => {
  for (;;) {
    await new Promise((done) => setTimeout(done, 1000));
    let got;
    try { state = { ...await look("reading_state"), prefs }; got = await look("revise_advice"); } catch { return; }
    const row = got.cases.find((c) => c.case === number);
    if (running() || !row && !state.job?.code) continue;
    const words = row && row.state === "交回了" ? "复看的建议已返回。" : `复看没有完成。${row && row.why ? `${row.why}。` : ""}${(state.job && state.job.code && state.job.said) || ""}`;
    if (sideSid === sid && sideTab === "edit" && !document.activeElement?.matches(".side textarea")) { lastSaid = words; drawSide(); }
    say(words);
    return;
  }
};

/* 图裁坏了就放整页，放整页的也能改回来。另出一版，不花钱 */
const figureBox = (v, sid) => {
  const other = v.figure_mode === "整页" ? "裁图" : "整页";
  return el("div", { class: "box", id: "figure-mode" }, p(v.figure_mode === "整页" ? "这张图现在放的是原书整页。" : "这张图现在放的是从原页裁下的部分。"),
    el("div", { class: "acts" }, button(other === "整页" ? "裁图不完整，改放整页" : "改回只放裁图", () => remake({ [sid]: other }))),
    p("会另外生成一版阅读版，旧版保留，不产生费用。", { class: "soft" }));
};

/* ---------- 注释浮层 ---------- */

let stack = [], noteFrom = null, noteAt = null;
const fillNote = (target) => {
  const copy = target.cloneNode(true);
  for (const part of [copy, ...copy.querySelectorAll("[id]")]) part.removeAttribute("id");
  for (const part of copy.querySelectorAll(".back")) part.remove();
  for (const part of [copy, ...copy.querySelectorAll("[tabindex]")]) part.removeAttribute("tabindex");
  copy.classList.remove("here", "flash");
  noteAt = target;
  $("note-body").replaceChildren(copy);
  $("note-back").hidden = !stack.length;
  note.hidden = false;
  note.scrollTop = 0;
  $("note-close").focus({ preventScroll: true });
};
const openNote = (link) => {
  const target = document.getElementById(link.getAttribute("href").slice(1));
  if (!target) return;
  if (note.contains(link)) stack.push(noteAt);
  else { stack = []; noteFrom = link; }
  fillNote(target);
};
const closeNote = () => {
  if (note.hidden) return;
  note.hidden = true;
  $("note-body").replaceChildren();
  stack = [];
  noteFrom?.focus({ preventScroll: true });
};
$("note-close").addEventListener("click", closeNote);
$("note-back").addEventListener("click", () => fillNote(stack.pop()));
$("note-end").addEventListener("click", () => { const target = noteAt; noteFrom = null; closeNote(); jump(target); });
$("return").addEventListener("click", async () => {
  $("return").hidden = true;
  await go(before);
  stopAt(before.seg);
  before.seg.focus({ preventScroll: true });
  keep();
});

/* ---------- 导出 ---------- */

/* 和书页上的导出是同一套做法：选内容和类型，本机窗口选文件夹，看清名字和地方再写，写完能打开所在位置 */
const CONTENTS = { zh: ["纯中文", "中文正文、注和插图。"], scan: ["中文加整页扫描", "按原书一页一组：先放这一页的扫描图，再放从这一页开始的译文。扫描图多，文件大。"], source: ["中文加原文", "每一段中文后面跟着这一段原文。"] };
const FORMATS = { epub: ["EPUB", "一个 .epub 文件，给电子书阅读软件打开。"], html: ["HTML", "用浏览器打开；带整页扫描时是一个文件夹。"] };
let takeKept = { content: "zh", format: "epub" };
const drawTake = async () => {
  const box = $("take-body");
  box.replaceChildren(p("正在计算大小……", { class: "soft" }));
  const got = await look("takeaway", { version });
  if (got.problem) { box.replaceChildren(p(got.problem, { class: "bad" })); return; }
  const about = el("div", { "aria-live": "polite" }), step = el("div", { "aria-live": "polite" });
  const chosen = () => got.choices.find((c) => c.content === takeKept.content && c.format === takeKept.format);
  let trip = 0;
  const go = button("选文件夹…", () => place("folder"), { class: "go", id: "take-it" });
  const typed = button("填写文件夹路径…", () => place("type"));
  const told = () => {
    trip++;
    const c = chosen();
    step.replaceChildren();
    about.replaceChildren(p(c.why_not || c.words, c.why_not ? { class: "bad" } : {}));
    go.disabled = typed.disabled = Boolean(c.why_not);
  };
  const group = (title, key, table) => el("fieldset", { class: "kind" }, el("legend", { text: title }), Object.entries(table).map(([value, [name, words]]) => {
    const radio = el("input", { type: "radio", name: `take-${key}`, value, onchange: () => { takeKept = { ...takeKept, [key]: value }; told(); } });
    radio.checked = takeKept[key] === value;
    return el("div", {}, el("label", { class: "tick" }, radio, name), p(words, { class: "soft" }));
  }));
  const place = async (how) => {
    const mine = ++trip, asked = { version: got.version, content: takeKept.content, format: takeKept.format };
    step.replaceChildren(p("选位置的窗口已打开。看不到时，请查看任务栏。", { class: "soft" }));
    const chose = await act("take_place", { ...asked, how });
    if (mine !== trip) return;
    if (!chose.place) { step.replaceChildren(p(chose.said, { class: "soft" })); return; }
    const to = chose.place;
    step.replaceChildren(el("div", { class: "box" }, p("确认保存？"),
      list([`形式：${to.form}`, `文件名：${to.file}`, `位置：${to.folder}`, `大小：预计最多 ${(to.reserve / 2 ** 20).toFixed(1)} MiB，写完显示实际大小`, to.room.words,
        ...(to.left_over.length ? [`那里有 ${to.left_over.length} 份上次没有写完的文件，不是成品。`] : [])]),
      el("div", { class: "acts" }, button("存到这里", async () => {
        const done = await act("take_away", { ...asked, place: to.id });
        step.replaceChildren(p(done.said, { class: "taken" }), el("div", { class: "acts" }, button("打开所在的文件夹", () => act("take_reveal", { id: done.id }), { id: "take-reveal" })));
        tell(done.said);
      }, { class: "go", id: "take-go", disabled: !to.room.ok }), button("取消", () => step.replaceChildren()))));
  };
  box.replaceChildren(...[p(`《${got.title}》${got.version}${got.scope === "正文" ? "，先读的一版" : ""}`), list(got.lacking), group("内容", "content", CONTENTS), group("类型", "format", FORMATS),
    about, list(got.notes), el("div", { class: "acts" }, go, typed), step].filter(Boolean));
  told();
};

/* ---------- 点和键 ---------- */

const openers = { take: () => drawTake().catch((e) => $("take-body").replaceChildren(p(e.message, { class: "bad" }))),
  toc: () => {
    const now = chapters[chapterAt((current() || {}).seg || null)];
    for (const x of $("toc-list").querySelectorAll(".go-to")) x.removeAttribute("aria-current");
    const row = now && $("toc-list").querySelector(`[data-to="${now.seg.id}"]`);
    if (!row) return;
    row.setAttribute("aria-current", "true");
    for (let up = row.closest("ul"); up && up.hidden; up = up.parentElement.closest("ul")) unfold(up.parentElement.querySelector(".fold"), true);
    row.scrollIntoView({ block: "center" });
    row.focus({ preventScroll: true });
  } };
const moreBar = (on) => { $("bar-more").classList.toggle("open", on); $("more").setAttribute("aria-expanded", String(on)); };
$("more").addEventListener("click", () => moreBar($("more").getAttribute("aria-expanded") !== "true"));
$("chapter-prev").addEventListener("click", () => turnChapter(-1));
$("chapter-next").addEventListener("click", () => turnChapter(1));

document.addEventListener("click", (event) => {
  if (event.button || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
  const t = event.target;
  const opener = t.closest("[data-open]"), view = t.closest("[data-view]");
  if (opener) { closeNote(); $(opener.dataset.open).showModal(); openers[opener.dataset.open]?.(); return; }
  if (view) { change("view", view.dataset.view); return; }
  const fold = t.closest("#toc-list .fold");
  if (fold) { unfold(fold); return; }
  const toc = t.closest("#toc-list .go-to");
  if (toc) {
    $("toc").close();
    // 去看导读、注、书末说明的，多半还要回来：读到一半的给一个回来的按钮
    jump(toc.dataset.to ? document.getElementById(toc.dataset.to) : main.querySelector(toc.dataset.part), Boolean(toc.dataset.part) && scrollY > 0);
    return;
  }
  const link = t.closest("a");
  if (link) {
    if (link.dataset.page) { event.preventDefault(); openPage(link.dataset.page); }
    else if (link.matches(".ref")) { event.preventDefault(); openNote(link); }
    else if (link.matches(".back-link, .seg-link")) {
      event.preventDefault();
      jump(document.getElementById(link.getAttribute("href").slice(1)));
    }
    return;
  }
  const seg = t.closest("#text .seg[data-seg]");
  if (seg && t.closest(".text, .src-text, img.figure") && String(getSelection()) === "") {
    openSide(seg, seg.dataset.role === "图" && side.hidden ? "page" : sideTab, false);
    seg.focus({ preventScroll: true });
  } else if (!note.hidden && !note.contains(t) && !t.closest("dialog, .side")) closeNote();
});

const step = (seg, by) => {
  const next = order[order.indexOf(seg) + by];
  if (!next) return;
  stopAt(next);
  next.focus({ preventScroll: true });
  const box = next.getBoundingClientRect(), line = topLine(), foot = side.hidden || innerWidth >= 760 ? innerHeight : side.getBoundingClientRect().top;
  if (box.top < line || box.bottom > foot) window.scrollBy(0, box.top < line || box.height > foot - line ? box.top - line : box.bottom - foot + 12);
  if (!side.hidden) openSide(next, sideTab, false);
};
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || document.querySelector("dialog[open]")) return;
  const t = event.target, inText = main.contains(t) || t === document.body;
  if (event.key === "Escape") {  // 一层一层退：注释、侧栏、“更多”
    if (!note.hidden) closeNote();
    else if (!side.hidden) closeSide();
    else if ($("more").getAttribute("aria-expanded") === "true") { moreBar(false); $("more").focus(); }
    return;
  }
  if (t.matches("input, textarea, select") || !inText) return;
  if (event.key === "[" || event.key === "]") { event.preventDefault(); turnChapter(event.key === "[" ? -1 : 1); return; }
  if (!t.matches(".seg[data-seg]")) return;
  const box = t.getBoundingClientRect(), table = t.querySelector(".text.table");
  if (event.key === "ArrowDown" && box.bottom <= innerHeight + 2) { event.preventDefault(); step(t, 1); }  // 段比窗口长的，先照常往下滚完
  else if (event.key === "ArrowUp" && box.top >= topLine() - 2) { event.preventDefault(); step(t, -1); }
  else if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openSide(t); }
  else if (table && (event.key === "ArrowLeft" || event.key === "ArrowRight")) { event.preventDefault(); table.scrollBy(event.key === "ArrowLeft" ? -80 : 80, 0); }
});

/* ---------- 本书查找 ---------- */

let found = null;  // { words, next }
const KINDS = ["原文", "译文", "题名", "原注", "AI 注", "导读"];
const hitTarget = (hit) => {
  if (hit.kind === "AI 注") return main.querySelector(`.ai-note[data-note="${CSS.escape(hit.object.id)}"]`);
  if (hit.kind === "导读") return main.querySelector(".guide");
  return hit.segment_id ? segments.get(hit.segment_id) : main.querySelector(".front");
};
const hitRow = (hit) => {
  const made = el("button", { type: "button" }, el("small", { text: `${hit.kind}${hit.side && hit.side !== hit.kind ? "·" + hit.side : ""}　${hit.place}` }),
    hit.before, el("mark", { text: hit.hit }), hit.after);
  made.addEventListener("click", async () => {
    const target = hitTarget(hit);
    $("find").close();
    if (!target) { say("这一处在页面上找不到。"); return; }
    await jump(target);
    if (hit.side === "原文" && target.matches(".has-source") && prefs.view === "words") openSide(target, "source", false);
  });
  return el("li", {}, made);
};
const searchBook = async (after) => {
  const mine = found;  // 又找了别的，先前那次晚到的不盖上来
  try {
    const got = await look("search", { words: found.words, version, kinds: KINDS, ...(after ? { after } : {}) });
    if (mine !== found) return;
    if (!after) $("hits").replaceChildren();
    $("hits").append(...got.hits.map(hitRow));
    $("found").textContent = [`共 ${got.total} 处。`, ...got.notes].join("");
    found.next = got.next;
    $("more-hits").hidden = !got.next;
  } catch (error) {
    if (mine !== found) return;
    if (!after) { $("hits").replaceChildren(); $("more-hits").hidden = true; }
    $("found").textContent = error.message;
  }
};
$("find-form").addEventListener("submit", (event) => {
  event.preventDefault();
  found = { words: $("words").value };
  searchBook();
});
$("more-hits").addEventListener("click", () => searchBook(found.next));

open_().catch((error) => {
  main.replaceChildren(el("p", { class: "loading", role: "alert", text: error.message }));
});
})();
