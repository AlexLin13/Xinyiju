/* 工作台几屏共用的：造东西、换块、说话、问后台、数目的写法、原页窗口、现在看着什么。
   事实一律取后台现算的，页面自己不推进度、不算钱；文字一律当字放进去，不拼网页。 */
export const $ = (css, from = document) => from.querySelector(css);
export const main = $(".main");
/* 几屏互相要用、又不好互相引的，由 workbench.js 挂上来 */
export const hooks = {};

/* 型号引用（连接号/型号名）是账上认的叫法，给读者看的地方一律换成“叫法：型号名” */
let modelNames = [];
export const lib = { shelf: null, rows: [], byId: {}, connections: null, learned: () => modelNames.length > 0 };
const learn = (got) => {
  const now = got.default_plan || {}, refs = [now.default, now.second, ...Object.values(now.processes || {})].filter(Boolean);
  got.default_sends = (got.connections || []).filter((c) => c.models.some((m) => refs.includes(m.ref)));  // 平常要发给谁：只为顶上那条“模拟”认得出来
  lib.connections = got;
  modelNames = (got.connections || []).flatMap((c) => c.models.map((m) => [m.ref, `${c.label}：${m.name}`])).sort((a, b) => b[0].length - a[0].length);
};
const PLAIN = [["回件不是完整的 JSON", "回件不完整，读不出来"]];
/* 段号是书里认段的号，读者看的地方说成第几页哪一段；已经写着第几页哪一段的，只把号去掉 */
const spots = new Map();
const placed = (words) => (spots.size && /U\d{4}/.test(words) ? words.replace(/(第 [\d、]+ 页的\S*?) ?U\d{4,}/g, "$1").replace(/U\d{4,}/g, (id) => spots.get(id) || id) : words);
export const named = (words) => typeof words !== "string" ? words
  : placed([...PLAIN, ...(words.includes("/") ? modelNames : [])].reduce((out, [was, now]) => out.split(was).join(now), words));

/* --- 造东西 --- */
export const el = (tag, props = {}, ...kids) => {
  const made = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") made.className = v || "";
    else if (k.startsWith("on")) made.addEventListener(k.slice(2), v);
    else if (v === true) made.setAttribute(k, "");
    else if (v !== false && v !== null && v !== undefined) made.setAttribute(k, v);
  }
  const real = flat(kids);
  made.append(...(tag === "textarea" ? real : real.map(named)));
  return made;
};
export const flat = (kids) => [kids].flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false && x !== "");
const running = new WeakSet();  // 正在办的按钮：连点两下只算一下，别的按钮不受影响
const born = new WeakMap();     // 刚换上来的按钮：手指本来要按的不是它，头四百毫秒按到的不算
const FRESH = 400;
export const button = (words, act, props = {}) => {
  const made = el("button", { type: "button", ...props, onclick: async (e) => {
    const me = e.currentTarget;
    if (running.has(me) || (e.detail > 0 && performance.now() - (born.get(me) || 0) < FRESH)) return;
    running.add(me);
    me.setAttribute("aria-busy", "true");
    try { await act(me); } catch (x) { fail(x); } finally { running.delete(me); me.removeAttribute("aria-busy"); }
  } }, words);
  return made;
};
export const section = (key, title, ...kids) => el("section", { "data-key": key }, title ? el("h3", {}, title) : null, ...kids);
export const p = (words, props = {}) => el("p", props, words);
export const hint = (...words) => el("p", { class: "hint" }, ...words);
export const acts = (...kids) => el("div", { class: "acts" }, ...kids);
export const field = (name, input, more) => el("label", {}, el("span", {}, name), input, more ? el("small", {}, more) : null);
export const tick = (words, props = {}) => {
  const box = el("input", { type: props.type || "checkbox", ...props });
  return { box, row: el("label", { class: "pick" }, box, el("span", {}, words)) };
};
export const fold = (key, title, ...kids) => el("details", { class: "fold", "data-k": key }, el("summary", {}, title), ...kids);
/* 打开了才去取的折叠；取的时候切走了就不填 */
export const lazyFold = (key, title, fetching, fill) => {
  const box = el("div", {}, p("正在取……", { class: "soft" })), turn = at.turn;
  return el("details", { class: "fold", "data-k": key, ontoggle: (e) => {
    if (e.currentTarget.open) fetching().then((got) => { if (still(turn)) box.replaceChildren(...flat(fill(got))); }).catch((x) => box.replaceChildren(p(x.message, { class: "bad" })));
  } }, el("summary", {}, title), box);
};
export const choose = (rows, props = {}) => el("select", props, rows.map(([v, words, more]) => el("option", { value: v, ...more }, words)));
export const table = (heads, rows, props = {}) => el("div", { class: "wide", tabindex: "0", role: "group", "aria-label": props["aria-label"] || "表，可以横着滚" }, el("table", props,
  heads ? el("thead", {}, el("tr", {}, heads.map((h) => el("th", { scope: "col", class: h.startsWith("#") ? "n" : null }, h.replace("#", ""))))) : null,
  el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c) => c instanceof HTMLTableCellElement ? c : el("td", {}, c)))))));
export const cell = (cls, ...kids) => el("td", { class: cls }, ...kids);
export const facts = (...rows) => el("dl", { class: "facts" }, rows.filter(Boolean).map(([k, v, cls]) => [el("dt", {}, k), el("dd", { class: cls }, v)]));
export const sums = (...rows) => el("dl", { class: "sums" }, rows.filter(Boolean).map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v))));
export const list = (words) => el("ul", { class: "lists" }, words.map((w) => el("li", {}, w)));

/* 换块：没变的原地不动；换掉的把填过的字、展开的折叠、焦点带过去；正在里面打字的，码没变就先不换 */
export const typing = () => main.contains(document.activeElement) && document.activeElement.matches("input, select, textarea") ? document.activeElement : null;
const nameOf = (x) => x.dataset.k || `${x.tagName}|${x.textContent}|${x.getAttribute("aria-label") || ""}`;
const picked = (x) => Array.from(x.options).findIndex((o) => o.defaultSelected);
export const touched = (n) => n.tagName === "SELECT" ? n.selectedIndex !== Math.max(0, picked(n)) : ["checkbox", "radio"].includes(n.type) ? n.checked !== n.defaultChecked : n.value !== n.defaultValue;
const carry = (was, x) => {
  const to = new Map(Array.from(x.querySelectorAll("[data-k]"), (n) => [n.dataset.k, n]));
  for (const n of was.querySelectorAll("[data-k]")) {
    const now = to.get(n.dataset.k);
    if (!now || now.tagName !== n.tagName) continue;
    if (n.tagName === "DETAILS") now.open = n.open;
    else if (was.dataset.code !== x.dataset.code) continue;
    else if (touched(n)) { if (["checkbox", "radio"].includes(n.type)) now.checked = n.checked; else now.value = n.value; now.dispatchEvent(new Event("carried")); }
  }
};
export const draw = (...kids) => {
  const wanted = flat(kids);
  const old = new Map(Array.from(main.children, (x) => [x.dataset.key, x]));
  const active = typing(), focused = main.contains(document.activeElement) ? document.activeElement : null;
  let refocus = null;
  const keep = wanted.map((x) => {
    const was = old.get(x.dataset.key);
    if (!was || was === x) return x;
    if (was.isEqualNode(x)) return was;
    if (was.dataset.book !== x.dataset.book) return x;
    if (active && was.contains(active) && was.dataset.code === x.dataset.code) return was;
    carry(was, x);
    if (focused && was.contains(focused)) refocus = Array.from(x.querySelectorAll("button, input, select, textarea, summary")).find((n) => nameOf(n) === nameOf(focused));
    return x;
  });
  for (const x of keep) if (!main.contains(x)) for (const n of x.querySelectorAll("button.go, button.pay, button.second")) born.set(n, performance.now());
  for (const x of Array.from(main.children)) if (!keep.includes(x)) x.remove();
  keep.forEach((x, i) => { if (main.children[i] !== x) main.insertBefore(x, main.children[i] || null); });
  if (refocus) refocus.focus({ preventScroll: true });
};

/* --- 说话 --- */
/* 说一句的黑条不许压住按钮和格子：几处挨个试，头一处没压着的就是它；都压着就用头一处 */
const SPOTS = ["", "up", "left", "right"];
const settleToast = (box) => {
  const hits = () => { const r = box.getBoundingClientRect(); return Array.from(document.querySelectorAll("button, input, select, textarea, summary")).some((x) => { if (x === box || !x.checkVisibility()) return false; const q = x.getBoundingClientRect(); return q.left < r.right && q.right > r.left && q.top < r.bottom && q.bottom > r.top; }); };
  const at_ = (spot) => { box.className = `toast ${spot}`.trim(); };
  for (const spot of SPOTS) { at_(spot); if (!hits()) return; }
  at_("");
};
let toastTimer = 0;
export const tell = (words, long) => {
  const box = $(".toast");
  box.textContent = named(words);
  box.hidden = false;
  settleToast(box);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, long ? 15000 : 7000);
};
$(".toast").onclick = () => { $(".toast").hidden = true; };
/* 先问一句。焦点放在“先不”上，按 Esc 也算先不；关掉以后焦点回到唤起它的地方 */
export const sure = (words, yes) => new Promise((done) => {
  const box = $("dialog.ask");
  $("p", box).textContent = named(words);
  $(".yes", box).textContent = yes;
  $(".yes", box).onclick = () => { box.close(); done(true); };
  $(".no", box).onclick = () => { box.close(); done(false); };
  box.oncancel = () => done(false);
  box.showModal();
  $(".no", box).focus();
});
export const notice = (words, look) => { const box = $(".notice"); box.className = `notice ${look || ""}`.trim(); box.textContent = named(words); box.hidden = !words; };
export const down = () => $(".notice").classList.contains("down");
/* 整窗标“模拟”：样书的模拟单位，或者叫法里写明“模拟”、地址又到不了外面的那条连接（本机，或者永远解析不出来的 .invalid）。只有叫法不算，免得花钱的服务被当成模拟 */
const NOWHERE = /^(127\.0\.0\.1|localhost|\[::1\]|[\w.-]+\.invalid)(:\d+)?$/;
export const pretend = (sends) => Boolean(sends?.length) && sends.every((s) => NOWHERE.test(s.host || "") && (s.label || "").includes("模拟"));
export const band = (on) => { $(".band").hidden = !on; };

export const talk = async (path, ask) => {
  let reply;
  try {
    reply = await fetch(path, ask === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json", "X-Workbench": "1" }, body: JSON.stringify(ask) });
  } catch {
    const gone = new Error("工作台已经关了，这个页面看到的是关掉以前的样子。正在办的书不会因此停下。重新启动工作台就能接着看。");
    gone.closed = true;
    throw gone;
  }
  const value = await reply.json();
  if (reply.ok) return value;
  const no = new Error(value.error || "没有办成。");
  no.otherBook = value.other_book;
  Object.assign(no, { theirs: value.theirs, broken: value.broken });  // 草稿：别的窗口存的那一份、读不出来
  throw no;
};
/* 出错就照后台的话说；书号对不上的，手上这本全清掉，按现在的重新取 */
export const fail = (e) => {
  if (e.closed) { notice(e.message, "down"); return; }
  tell(e.message, true);
  if (e.otherBook && at.view === "book") hooks.reopen(at.name);
};

/* --- 数目：两种单位各写各的，绝不混加、不互换 --- */
export const num = (n) => String(Number(n.toFixed(6)));
export const FAKE = "模拟单位，不是真钱";
export const TOKEN = "Token 按回件报的用量记。按费率折算的金额只供参考，不是厂家实扣。实际扣费看你那家服务的账单";
export const unitOf = (x) => x?.unit || x?.currency || (x?.real ? "Token" : "模拟单位");
export const perOf = (unit) => unit === "Token" ? 1 : 1e3;
export const whole = (n) => Math.round(n).toLocaleString("en-US");
/* K、M 最多两位小数；只是写法，底数不动 */
export const short = (n) => {
  const to = (d) => Math.round(n / d * 100) / 100;
  return Math.abs(n) < 1000 ? String(n) : Math.abs(to(1e3)) < 1000 ? `${to(1e3)}K` : `${to(1e6)}M`;
};
export const amtText = (n, unit, rough) => n === null || n === undefined ? "还不知道" : unit === "Token" ? `${short(n)} Token` : `${num(n)} ${unit}`;
/* 账上的数写全：1,240,000 Token */
export const fullText = (n, unit) => unit === "Token" && n !== null && n !== undefined ? `${whole(n)} Token` : amtText(n, unit);
/* Token 缩写的数，停在上面看得到原始整数 */
export const amt = (n, unit, rough) => unit === "Token" && n !== null && n !== undefined ? el("span", { class: "qty", title: `${whole(n)} Token` }, amtText(n, unit)) : amtText(n, unit, rough);
/* 上限那一格里写什么：除得尽才缩写，不让缩写改了数 */
export const capText = (n, unit) => unit !== "Token" ? num(n) : n >= 1e6 && n % 1e4 === 0 ? `${n / 1e6}M` : n >= 1000 && n % 1000 === 0 ? `${n / 1000}K` : String(n);
/* 读者写 800K、1.5M、80万 都认，交给后台的是整数；认不出的原样交去，让后台说哪里不对 */
export const capRead = (text, unit) => {
  if (unit !== "Token") return text.trim();
  const t = text.replace(/[,，\s]|Token/gi, ""), m = t.match(/^(\d+(?:\.\d+)?)([KkMm万]?)$/);
  if (!m || (!m[2] && t.includes("."))) return t;
  return String(Math.round(Number(m[1]) * ({ k: 1e3, m: 1e6, "万": 1e4 }[m[2].toLowerCase()] || 1)));
};
export const intOrNull = (text) => { const t = capRead(text, "Token"); return /^\d+$/.test(t) && Number(t) > 0 ? Number(t) : null; };
export const spans = (numbers) => {
  const out = [];
  for (const n of numbers) { const end = out[out.length - 1]; if (end && end[1] === n - 1) end[1] = n; else out.push([n, n]); }
  return out.map(([a, z]) => (a === z ? `${a}` : `${a}-${z}`)).join(",");
};
export const formatWords = (f) => f && ({ images: "一组图片", docx: "Word 文档", txt: "TXT 文本" }[f] || f.toUpperCase());

/* --- 现在看着什么 --- */
export const at = { view: "", name: null, id: null, turn: 0, book: null, last: "", panels: {} };
export const memory = (() => { try { return JSON.parse(sessionStorage.getItem("at")) || {}; } catch { return {}; } })();
memory.tabs ??= {};
export const remember = () => {
  try { sessionStorage.setItem("at", JSON.stringify(memory)); } catch { /* 记不住也不碍事 */ }
};
/* 现在在哪一屏写在网址里：刷新、前进后退、从阅读页过来，都认它 */
const hashNow = () => at.view === "home" ? "#/" : ["book", "row"].includes(at.view) ? `#/book/${encodeURIComponent(at.name)}` : `#/${at.view}`;
export const VIEWS = {};  // 哪一屏 → 画它的函数
export const go = async (view, name = null, id = null, words = "", more = {}) => {
  if (hooks.unsaved?.() && !await hooks.keepDraft()) {  // 单子上刚改的没存上，读者要留下
    if (hashNow() !== (location.hash || "#/")) history.pushState(null, "", hashNow());
    return;
  }
  const was = at.view;
  /* 换一屏、换一本，先前选的段、页、字全清掉，不带到别的书上 */
  Object.assign(at, { view, name, id, words, book: null, last: "", seen: 0, panels: {}, looking: null, turn: at.turn + 1,
    segment: null, revise: null, revisePage: "", reviseWords: "", reviseOnly: "", reviseMark: undefined, replan: null, from: null, back: null, way: null, read: false }, more);
  hooks.leave();
  spots.clear();
  if (hashNow() !== (location.hash || "#/")) history.pushState(null, "", hashNow());
  main.replaceChildren();
  window.scrollTo(0, 0);
  notice("");
  band(false);
  document.body.dataset.view = view;
  for (const x of document.querySelectorAll("[data-go]")) x.setAttribute("aria-current", String(x.dataset.go === at.view));
  if (was === "about" && view !== was && document.activeElement === document.body) $(".free").focus();  // 从“关于”退出来，回到唤起它的那个钮
  try { await VIEWS[view](); } catch (e) { fail(e); }
};
/* 切走以后才回来的，不许画到别的屏上 */
export const still = (turn) => turn === at.turn;
export const here = () => ({ book: at.name, book_id: at.id });
export const look = (what, more = {}) => talk("/ask", { what, ...here(), ...more });
export const lookAll = async (what, more = {}) => {
  const got = await talk("/ask", { what, ...more });
  if (what === "connections") learn(got);
  return got;
};
export const act = async (ask, note) => {
  try {
    const turn = at.turn, got = await talk("/do", ask);
    if (got.opened) tell(`已经在浏览器里打开。它是离线网页，关掉工作台也能看：\n${got.opened}`);
    else if (got.said) tell(got.said, true);
    else if (note) tell(note);
    if (!still(turn)) return got;
    if (got.book && (got.book !== at.name || at.view !== "book")) { await hooks.loadShelf(); await hooks.openBook(got.book); } else { at.last = ""; await hooks.refresh(true); }
    return got;
  } catch (e) { fail(e); return null; }
};
export const doHere = (action, more = {}, note) => act({ action, ...here(), ...more }, note);

/* 取回来的话里带着段号的，先问清各是第几页哪一段 */
export const learnSpots = async (got) => {
  const ids = [...new Set(JSON.stringify(got).match(/U\d{4,}/g) || [])].filter((x) => !spots.has(x)).slice(0, 400);
  if (ids.length && at.name) for (const [id, words] of Object.entries((await look("spots", { ids })).spots)) spots.set(id, words);
  return got;
};
/* 先放一句“正在取”，取到再填；取的时候切走了就不填 */
export const filled = (key, fetching, fill) => {
  const node = section(key, "", p("正在取……", { class: "soft" })), turn = at.turn;
  fetching.then((got) => { if (still(turn)) node.replaceChildren(...flat(fill(got))); })
    .catch((e) => { if (still(turn)) { node.replaceChildren(p(e.message)); if (e.otherBook || e.closed) fail(e); } });
  return node;
};
/* 这一本书里只造一次的块；mark 变了才重造 */
export const panel = (key, mark, make) => {
  if (at.panels[key]?.mark !== mark) at.panels[key] = { mark, node: make() };
  return at.panels[key].node;
};
export const parts = (key, label, names, now, pick, look_ = "") => el("nav", { class: `parts ${look_}`.trim(), "data-key": key, "aria-label": label },
  names.map((n) => el("button", { type: "button", "aria-current": String(n === now), onclick: () => pick(n) }, n)));
export const readUrl = (name, id, version, sid) => `/read?book=${encodeURIComponent(name)}&id=${encodeURIComponent(id)}${version ? `&v=${encodeURIComponent(version)}` : ""}${sid ? `#${encodeURIComponent(sid)}` : ""}`;
export const openReading = (version, sid) => { location.assign(readUrl(at.name, at.id, version, sid)); };

/* --- 原页 --- */
const viewer = $(".viewer");
let shown = null;
const pageUrl = (b, no) => `/page?name=${encodeURIComponent(b.name)}&id=${encodeURIComponent(b.id)}&no=${no}`;
/* b.src 给还没开成书的原件用：照第几页给网址 */
export const showPage = (b, no) => {
  shown = { b, no };
  $("strong", viewer).textContent = `${b.called || "原书"}第 ${no} 页${b.pages ? `，共 ${b.pages} 页` : ""}`;
  $(".viewer-body", viewer).replaceChildren(el("img", { src: b.src ? b.src(no) : pageUrl(b, no), alt: `原书第 ${no} 页`, onerror: () => {
    $(".viewer-body", viewer).replaceChildren(p("这一页的图现在看不了。")); } }));
  $(".prev", viewer).disabled = no <= 1;
  $(".next", viewer).disabled = Boolean(b.pages) && no >= b.pages;
  if (!viewer.open) { viewer.showModal(); $(".close", viewer).focus(); }
};
const turnPage = (by) => { const no = shown.no + by; if (no >= 1 && (!shown.b.pages || no <= shown.b.pages)) showPage(shown.b, no); };
$(".prev", viewer).onclick = () => turnPage(-1);
$(".next", viewer).onclick = () => turnPage(1);
$(".close", viewer).onclick = () => viewer.close();
const zoom = (on) => { $(".viewer-body", viewer).classList.toggle("large", on); $(".zoom", viewer).setAttribute("aria-pressed", String(on)); };
$(".zoom", viewer).onclick = () => zoom(!$(".viewer-body", viewer).classList.contains("large"));
/* 翻页和加减只在这一层起作用；放大时方向键留给滚动 */
viewer.addEventListener("keydown", (e) => {
  if (e.key === "+" || e.key === "=") zoom(true);
  else if (e.key === "-") zoom(false);
  else if (!$(".viewer-body", viewer).classList.contains("large") && (e.key === "ArrowLeft" || e.key === "ArrowRight")) turnPage(e.key === "ArrowLeft" ? -1 : 1);
});
export const thisBook = () => ({ name: at.name, id: at.id, pages: at.book?.pages });
export const scan = (no, b = thisBook()) => el("button", { type: "button", class: "scan", "aria-label": `放大原书第 ${no} 页`, onclick: () => showPage(b, no) },
  el("img", { src: b.src ? b.src(no) : pageUrl(b, no), alt: `原书第 ${no} 页`, loading: "lazy" }));

/* --- 本机小窗 --- */
export const popup = (words) => { const box = $(".popup"); box.textContent = words; box.hidden = !words; };
const WINDOWS = { key: "填钥匙", pdf: "选文件", source: "选文件", images: "选图片", ledger: "指出收件记录" };
let watching = false;
/* 后台另起的小窗：一直看到它关掉，再说它的结果 */
export const watchWindow = async (kind, after) => {
  if (watching) return;
  watching = true;
  popup(`“${WINDOWS[kind] || kind}”的小窗开着，请到那边办。看不见的话，它可能压在别的窗口后面，看看任务栏。`);
  try {
    for (;;) {
      await new Promise((r) => { setTimeout(r, 700); });
      const got = await lookAll("connections");
      if (got.window?.open) continue;
      if (got.window?.said) tell(got.window.said, true);
      after?.(got);
      return;
    }
  } catch (e) { fail(e); } finally { watching = false; popup(""); }
};
export const openWindow = async (ask, after) => {
  const got = await talk("/do", ask);
  watchWindow(got.window.kind, after);
};
/* 选文件夹的窗口：请求要等到选完才回来 */
export const chooseFolder = async (ask, words = "选文件夹") => {
  popup(`${words}的窗口开着，请到那边选。看不见的话，它可能压在别的窗口后面，看看任务栏。`);
  try { return await talk("/do", ask); } catch (e) { fail(e); return null; } finally { popup(""); }
};
