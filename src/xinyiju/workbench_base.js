/* 工作台几屏共用的：造东西、换块、说话、问后台、数目的写法、公共组件、原页窗口、现在看着什么。
   事实一律取后台现算的，页面自己不推进度、不算钱；文字一律当字放进去，不拼网页。 */
export const $ = (css, from = document) => from.querySelector(css);
export const main = $(".main");
/* 几屏互相要用、又不好互相引的，由 workbench.js 挂上来 */
export const hooks = {};
/* 单书页签的显示名。键是内部值，存在会话里，网址和跳转也认它，不改；给人看的地方一律经 tabName */
export const TAB_NAMES = { "办理": "翻译进度", "改书": "修订", "带走和各版": "导出与版本", "找一找": "搜索", "书情和历史": "书籍信息与历史" };
export const tabName = (key) => TAB_NAMES[key] || key;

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
const clickable = new WeakSet();  // 自己接了点击的，不只按钮：整行可点的那种也算
export const el = (tag, props = {}, ...kids) => {
  const made = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") made.className = v || "";
    else if (k.startsWith("on")) { made.addEventListener(k.slice(2), v); if (k === "onclick") clickable.add(made); }
    else if (v === true) made.setAttribute(k, "");
    else if (v !== false && v !== null && v !== undefined) made.setAttribute(k, v);
  }
  const real = flat(kids);
  made.append(...(tag === "textarea" ? real : real.map(named)));
  return made;
};
export const flat = (kids) => [kids].flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false && x !== "");
const running = new WeakMap();  // 正在办的按钮 → 办着同一件事的那几个：连点两下只算一下，块换新了也不能再按一次
const born = new WeakMap();     // 刚换上来的按钮：手指本来要按的不是它，头四百毫秒按到的不算
const FRESH = 400;
const early = (e, me) => e.detail > 0 && performance.now() - (born.get(me) || 0) < FRESH;
/* act 收到按下的那个钮。没办成的话写在这个钮下面，不走顶上的提示条 */
export const button = (words, act, props = {}) => {
  const made = el("button", { type: "button", ...props, onclick: async (e) => {
    const me = e.currentTarget;
    if (running.has(me) || early(e, me)) return;
    const same = new Set([me]);
    running.set(me, same);
    me.setAttribute("aria-busy", "true");
    oops("");
    wrong(me, "");
    try { await act(me); } catch (x) { fail(x, me); } finally { for (const x of same) { running.delete(x); x.removeAttribute("aria-busy"); } }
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

/* 换块。约定：
   一、长得一样的旧块原地留着（不闪、不丢焦点和选中的字），点下去的那一下先换成最新造的那一块，再由新块上的同一个钮去办，动作和它读的格子因此总是一套新的。
   二、正在写字、下拉开着的块先不换，等焦点离开再换；这中间按到的钮要是内容已经变了，只换上新的、请读者看过再点，不替他按。
   要按到新动作的钮给 data-k；常驻的节点直接交给 draw 或 cols，不要包进每回新造的块。
   填过的字、打的勾、展开的折叠、正在办的按钮、写在钮下面的错，凭 data-k 带到新块；决定变了（data-code 不同）的，填过的不带。 */
const TEXT = "select, textarea, input:not([type=checkbox], [type=radio], [type=button])";
export const typing = () => main.contains(document.activeElement) && document.activeElement.matches(TEXT) ? document.activeElement : null;
const nameOf = (x) => x.dataset.k || `${x.tagName}|${x.textContent}|${x.getAttribute("aria-label") || ""}`;
const picked = (x) => Array.from(x.options).findIndex((o) => o.defaultSelected);
const ticked = (n) => ["checkbox", "radio"].includes(n.type);
export const touched = (n) => n.tagName === "SELECT" ? n.selectedIndex !== Math.max(0, picked(n)) : ticked(n) ? n.checked !== n.defaultChecked : n.value !== n.defaultValue;
const keyed = (root) => new Map(Array.from(root.querySelectorAll("[data-k]"), (n) => [n.dataset.k, n]));
/* 一格填的带过去；读者没动过的照新块自己的初值 */
const hand = (n, now) => {
  const own = ticked(now) ? now.defaultChecked : now.tagName === "SELECT" ? now.options[Math.max(0, picked(now))]?.value ?? "" : now.defaultValue;
  const want = !touched(n) ? own : ticked(n) ? n.checked : n.value;
  if ((ticked(now) ? now.checked : now.value) === want) return;
  if (ticked(now)) now.checked = want; else now.value = want;
  now.dispatchEvent(new Event("carried"));
};
const carry = (was, x) => {
  const to = keyed(x), code = was.dataset.code === x.dataset.code;
  for (const n of x.querySelectorAll(".wrong[data-for], [aria-invalid]")) if (n.matches(".wrong")) n.remove(); else n.removeAttribute("aria-invalid");
  for (const [key, n] of keyed(was)) {
    const now = to.get(key);
    if (!now || now.tagName !== n.tagName) continue;
    if (n.tagName === "DETAILS") { if (now.open !== n.open) now.open = n.open; continue; }
    if (!code) continue;
    const same = running.get(n);
    if (same && !running.has(now)) { same.add(now); running.set(now, same); now.setAttribute("aria-busy", "true"); }
    if (n.matches("input, select, textarea")) hand(n, now);
  }
  for (const w of was.querySelectorAll(".wrong[data-for]")) { const now = to.get(w.dataset.for); if (now) mark(now, w.textContent); }
};
/* 填了字却带不过去的（没有 data-k，或者重了名）：换了就丢，这种块点下去仍由旧块自己办 */
const loose = (was) => { const known = keyed(was); return Array.from(was.querySelectorAll("input, select, textarea")).some((n) => touched(n) && known.get(n.dataset.k) !== n); };
const newest = new WeakMap();  // 留着的旧块 → { x: 这一回造的那一块, held: 内容已经不同，只因为正在写字才没有换 }
let composing = false;         // 输入法正在组字
let chosen = null;             // 刚选定的下拉：已经收起来了，不必再等它
const freshen = (x) => { for (const n of x.querySelectorAll("button.go, button.pay, button.again, button.second")) born.set(n, performance.now()); };
const twin = (x, was, n) => n === was ? x : Array.from(x.querySelectorAll("button, input, select, textarea, summary, a[href], [tabindex]")).find((m) => nameOf(m) === nameOf(n)) || null;
/* 两块长得一样时，按第几个孩子找到同一处 */
const along = (x, was, n) => { const path = []; for (let at_ = n; at_ !== was; at_ = at_.parentNode) path.unshift(Array.from(at_.parentNode.childNodes).indexOf(at_)); return path.reduce((to, i) => to.childNodes[i], x); };
const swap = (was, x, same) => {
  const on = was.contains(document.activeElement) ? document.activeElement : null, to = on && (same ? along(x, was, on) : twin(x, was, on));
  newest.delete(was);
  if (!same) freshen(x);
  was.replaceWith(x);
  if (on) (to || main).focus({ preventScroll: true });
};
/* 一格里的几块照次序摆好：box 是整页，或者两列里的一列 */
const lay = (box, wanted) => {
  const old = new Map(Array.from(box.children, (x) => [x.dataset.key, x]));
  const now = typing(), active = now === chosen ? null : now, focused = box.contains(document.activeElement) ? document.activeElement : null;
  let refocus = null;
  const keep = wanted.map((x) => {
    const was = old.get(x.dataset.key);
    if (!was || was === x || was.dataset.book !== x.dataset.book) return x;
    carry(was, x);
    const same = was.isEqualNode(x);
    if (same || (active && was.contains(active) && (composing || was.dataset.code === x.dataset.code))) { newest.set(was, { x, held: !same }); return was; }
    if (focused && was.contains(focused)) refocus = twin(x, was, focused);
    return x;
  });
  for (const x of keep) if (!box.contains(x)) freshen(x);
  for (const x of Array.from(box.children)) if (!keep.includes(x)) x.remove();
  keep.forEach((x, i) => { if (box.children[i] !== x) box.insertBefore(x, box.children[i] || null); });
  if (focused && !focused.isConnected) (refocus || main).focus({ preventScroll: true });  // 原来那一处没有了，退到正文开头，不掉到整页最前面
};
/* 宽窗两列：左边进度和决定，右边费用；窄窗先左后右一列。一屏只放一个，各列里照样一块一块换 */
export const cols = (left, right, label = "费用") => ({ left, right, label });
const twoCols = ({ left, right, label }) => {
  const box = $(":scope > .cols", main) || el("div", { class: "cols", "data-key": "cols" }, el("div", { class: "stack" }), el("aside", { class: "stack", "aria-label": label }));
  lay(box.children[0], flat([left]));
  lay(box.children[1], flat([right]));
  return box;
};
export const draw = (...kids) => lay(main, flat(kids).map((x) => (x instanceof Node ? x : twoCols(x))));

/* 点到留着的旧块：先换成最新的那一块，再由新的去办。下拉的改选、格子里的回车也一样。
   旧块自己后来又多出东西的（取回来的明细、展开的小单子），新块上没有这个钮，就照旧由它自己办 */
const stopHere = (e) => { e.preventDefault(); e.stopImmediatePropagation(); };
const follow = (e) => {
  if (!(e.target instanceof Element)) return;
  if (e.type !== "click") chosen = e.type === "change" && e.target.tagName === "SELECT" ? e.target : null;
  let was = null, by = null;
  for (let n = e.target; n && n !== main; n = n.parentElement) if (newest.has(n)) was = n;
  for (let n = e.target; was && !by && n !== was.parentElement; n = n.parentElement) if (clickable.has(n) || n.matches("button, a[href], summary, label, input, select, textarea")) by = n;
  if (!by) return;
  const click = e.type === "click", enter = e.type === "keydown" && e.key === "Enter" && !e.isComposing && by.matches("input");
  if (click ? by.matches(TEXT) : !by.dataset.k || !(enter || (e.type === "change" && by.tagName === "SELECT"))) return;
  if (click && early(e, by)) { stopHere(e); return; }
  if (loose(was)) return;
  const { x, held } = newest.get(was);
  carry(was, x);
  const same = was.isEqualNode(x), to = same ? along(x, was, by) : click ? twin(x, was, by) : null;
  if (!same && held && click && (clickable.has(by) || by.matches("button, a[href]"))) {
    stopHere(e);
    swap(was, x, false);
    tell("这里的内容刚刚更新，请核对以后再点一次。");
    return;
  }
  if (!to || (!same && !held && !by.dataset.k)) return;
  stopHere(e);
  const on = by.checked;
  swap(was, x, same);
  if (!click) to.dispatchEvent(new e.constructor(e.type, e));
  else if (ticked(by) && to.checked === on) for (const kind of ["input", "change"]) to.dispatchEvent(new Event(kind, { bubbles: true }));  // 勾已经跟着带过来了，再点一下反倒去掉
  else to.click();
};
for (const kind of ["click", "change", "keydown"]) main.addEventListener(kind, follow, true);
/* 鼠标按着还没松开时不换页面：换掉了，这一下就点空 */
let pressing = false;
export const pressed = () => pressing;
/* 焦点离开以后，把先前没有换的补上 */
const settle = () => {
  if (pressing) return;
  const on = typing();
  for (const was of main.querySelectorAll("[data-key]")) {
    const late = newest.get(was);
    if (!late?.held || was.contains(on)) continue;
    carry(was, late.x);
    if (was.isEqualNode(late.x)) late.held = false; else swap(was, late.x, false);
  }
};
const soon = () => { setTimeout(settle, 0); };
main.addEventListener("pointerdown", () => { pressing = true; chosen = null; });
for (const over of ["pointerup", "pointercancel"]) window.addEventListener(over, () => { setTimeout(() => { pressing = false; settle(); }, 0); });
main.addEventListener("focusout", soon);
main.addEventListener("compositionstart", () => { composing = true; });
main.addEventListener("compositionend", () => { composing = false; soon(); });

/* --- 说话 --- */
/* 顶上的提示条只报已经办成的事，占窗口顶上一整行，把下面的往下推，不压住按钮；过一会儿自己收起 */
let toastTimer = 0;
export const tell = (words, long) => {
  const box = $(".toast");
  box.textContent = named(words);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, long ? 15000 : 7000);
};
$(".toast").onclick = () => { $(".toast").hidden = true; };
/* 出错写在出错的那一项下面，不自动消失：by 是那个钮或那一格，words 空着就是去掉。有 data-k 的，块重画了错还在 */
const mark = (by, words) => {
  const spot = by.closest(".acts, label") || by, was = spot.nextElementSibling?.matches(".wrong") ? spot.nextElementSibling : null;
  if (by.matches("input, select, textarea")) { if (words) by.setAttribute("aria-invalid", "true"); else by.removeAttribute("aria-invalid"); }
  was?.remove();
  if (words) spot.after(el("p", { class: "bad wrong", role: "alert", "data-for": by.dataset.k }, words));
};
const byKey = (key) => (key ? Array.from(main.querySelectorAll("[data-k]")).find((n) => n.dataset.k === key) : null);
const nowOf = (n) => (n?.isConnected ? n : byKey(n?.dataset?.k)) || null;
export const wrong = (by, words) => {
  const now = nowOf(by);
  if (now) mark(now, words); else if (by && !by.isConnected && !words) mark(by, ""); else if (words) oops(words);
};
/* 说不出是哪一项的错：顶上留一条，读者收起、换屏或者再按别的钮才没有 */
export const oops = (words) => { const box = $(".oops"); $("span", box).textContent = named(words || ""); box.hidden = !words; };
$(".oops button").onclick = () => oops("");
/* 先问一句。焦点放在“取消”上，回车、Esc 都是取消；关掉以后焦点回到唤起它的地方，块重画过的凭 data-k 找回 */
let asking = null;
const ask = (title, body, yes, look_ = "go") => new Promise((done) => {
  asking?.();
  const box = $("dialog.ask"), ok = $(".yes", box), no = $(".no", box), from = document.activeElement;
  const end = (answer = false) => {
    if (asking !== end) return;
    asking = null;
    if (box.open) box.close();
    (from === document.body ? null : from?.isConnected ? from : byKey(from?.dataset?.k))?.focus({ preventScroll: true });
    done(answer);
  };
  asking = end;
  $("h3", box).textContent = named(title);
  $(".ask-body", box).replaceChildren(...flat(body));
  ok.textContent = yes;
  ok.className = `yes ${look_}`;
  born.set(ok, performance.now());  // 连点两下的第二下落在这上面，不算答应
  ok.onclick = (e) => { if (!early(e, ok)) end(true); };
  no.onclick = () => end(false);
  box.oncancel = (e) => { e.preventDefault(); end(false); };
  box.onclose = () => { if (!box.open) end(false); };  // 上一问的收尾晚到，这一问还开着，不算
  box.showModal();
  no.focus();
});
/* words 头一段是问句，空一行以后是说明；look 写 "again" 的是红色描边 */
export const sure = (words, yes, look_) => { const [title, ...rest] = words.split("\n\n"); return ask(title, rest.length ? el("p", { class: "said" }, rest.join("\n\n")) : null, yes, look_); };
/* 发送确认：花钱的只从这里点出去。件数说在最前。接收方、内容、预留、费用、范围和停止后一定列，没给的写“未知”；办理方式和不会发送的，有内容才列。
   items 是 [[哪一件, 是不是补发], …]；说不准件数的（试读、整本）给 title 和 count。 */
export const STOP_WORDS = "不再开始新的请求。已经开始的请求不能撤回，可能仍会上传、返回并计费。";
const SAYS = [["to", "接收方"], ["what", "内容"], ["hold", "新增预留"], ["cost", "费用"], ["way", "办理方式"], ["scope", "授权范围"], ["not", "不会发送"], ["stop", "停止后"]];
export const askSend = ({ plain = 0, again = 0, title, count, items = [], yes, ...says }) => {
  const n = plain + again;
  if (!title && !n) return Promise.resolve(false);
  return ask(title || `将发送 ${n} 项${again ? `，其中补发 ${again} 项` : ""}`, [
    again ? p("补发的原请求可能已经计费，两次可能都收费。", { class: "warnline bad" }) : null,
    items.length ? el("ol", { class: "sendlist" }, items.map(([words, twice]) => el("li", { class: twice ? "bad" : null }, twice ? `补发　${words}` : words))) : null,
    facts(title ? ["请求数", count ?? "未知"] : null, ...SAYS.filter(([k]) => !["way", "not"].includes(k) || says[k]).map(([k, name]) => [name, says[k] ?? (k === "stop" ? STOP_WORDS : "未知")]))], yes || `确认发送这 ${n} 项`, again ? "again" : "go");
};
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
    const gone = new Error("工作台已经关闭，这个页面显示的是关闭以前的内容。正在办理的书不受影响。重新启动工作台以后可以继续查看。");
    gone.closed = true;
    throw gone;
  }
  const value = await reply.json();
  if (reply.ok) return value;
  const no = new Error(value.error || "操作没有完成。");
  no.otherBook = value.other_book;
  Object.assign(no, { theirs: value.theirs, broken: value.broken });  // 草稿：别的窗口存的那一份、读不出来
  throw no;
};
/* 出错就照后台的话说，by 是出错的那个钮或那一格；书号对不上的，手上这本全清掉，按现在的重新取 */
export const fail = (e, by) => {
  if (e.closed) { notice(e.message, "down"); return; }
  if (by) wrong(by, e.message); else oops(e.message);
  if (e.otherBook && at.view === "book") { oops(e.message); hooks.reopen(at.name); }
};

/* --- 数目：两种单位各写各的，绝不混加、不互换 --- */
export const num = (n) => String(Number(n.toFixed(6)));
export const FAKE = "模拟单位，不产生费用";
export const TOKEN = "Token 按响应报告的用量记录。金额按所填费率估算，不是实际扣费，实际扣费以服务商账单为准";
export const unitOf = (x) => x?.unit || x?.currency || (x?.real ? "Token" : "模拟单位");
export const perOf = (unit) => unit === "Token" ? 1 : 1e3;
/* Token 只用整数运算。不是可靠的非负整数一律当未知，不当零；缩写只供显示，比较、提交、保存用原整数 */
const UNKNOWN = "未知", K = 1000n, M = 1000000n, MOST = 10n ** 12n;  // 上限的最大数，和后台一致
const natural = (n) => (typeof n === "number" && Number.isSafeInteger(n) && n >= 0 ? BigInt(n) : null);
const grouped = (v) => String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
/* 原整数带千分位：1,240,000 */
export const whole = (n) => { const v = natural(n); return v === null ? UNKNOWN : grouped(v); };
/* 常规读数：最多两位小数，不是整整好的加“约”；舍入会跨到下一档的写 <1M，不写成 1M */
export const short = (n) => {
  const v = natural(n);
  if (v === null) return UNKNOWN;
  if (v < K) return String(v);
  const [unit, name] = v >= M ? [M, "M"] : [K, "K"], cents = (v * 100n + unit / 2n) / unit;
  if (unit === K && cents >= 100000n) return "<1M";
  const tail = String(cents % 100n).padStart(2, "0").replace(/0+$/, "");
  return `${cents * unit === v * 100n ? "" : "约"}${grouped(cents / 100n)}${tail && `.${tail}`}${name}`;
};
const worded = (n, unit, say) => unit === "Token" ? (natural(n) === null ? UNKNOWN : `${say(n)} Token`) : typeof n === "number" && Number.isFinite(n) ? `${num(n)} ${unit}` : UNKNOWN;
/* 平常摆的用 amtText 或 amt；fullText 写全，只放在折叠、明细和要核对的地方 */
export const amtText = (n, unit) => worded(n, unit, short);
export const fullText = (n, unit) => worded(n, unit, whole);
export const amt = (n, unit) => unit === "Token" && natural(n) !== null ? el("span", { class: "qty", title: `${whole(n)} Token` }, amtText(n, unit)) : amtText(n, unit);
/* 上限那一格里填什么：原整数，不缩写 */
export const capText = (n, unit) => unit === "Token" ? String(natural(n) ?? "") : typeof n === "number" && Number.isFinite(n) ? num(n) : "";
/* 读者填的上限 → { value, text } 或 { error }。不四舍五入，不猜逗号；text 是交给后台的 */
export const capCheck = (text, unit = "Token") => {
  const t = String(text ?? "").replace(/，/g, ",").trim().replace(/\s*Token$/i, "").trim();
  if (!t) return { error: "请填写上限" };
  if (unit !== "Token") return /^\d{1,13}(\.\d{1,6})?$/.test(t) && Number(t) > 0 ? { value: Number(t), text: t } : { error: "请填写大于 0 的数，不带逗号" };
  const m = t.match(/^(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([KkMm万]?)$/);
  if (!m) return { error: "格式不对，可填 1000000、1,000,000、800K、1.5M 或 80万" };
  const part = m[2] || "", base = 10n ** BigInt(part.length), all = BigInt(m[1].replace(/,/g, "") + part) * { "": 1n, k: K, m: M, "万": 10000n }[m[3].toLowerCase()];
  if (all % base) return { error: "换算后不是整数 Token，请直接填写完整数字" };
  const v = all / base;
  return v === 0n ? { error: "上限必须大于 0" } : v > MOST ? { error: "数值超出可用范围，最多 1,000,000,000,000" } : { value: Number(v), text: String(v) };
};
/* 交给后台的字：写对的是整数，写错的原样交去由后台拒收，绝不替读者改数。要在格子下说哪里不对，用 capCheck */
export const capRead = (text, unit) => capCheck(text, unit).text ?? String(text ?? "").trim();
export const intOrNull = (text) => capCheck(text).value ?? null;
export const spans = (numbers) => {
  const out = [];
  for (const n of numbers) { const end = out[out.length - 1]; if (end && end[1] === n - 1) end[1] = n; else out.push([n, n]); }
  return out.map(([a, z]) => (a === z ? `${a}` : `${a}-${z}`)).join(",");
};
export const formatWords = (f) => f && ({ images: "一组图片", docx: "Word 文档", txt: "TXT 文本" }[f] || f.toUpperCase());

/* --- 公共组件：只管样子和键盘，不认后台的名目；要写的字、要办的事由各页交来 --- */
/* 抄一段字；浏览器不让写剪贴板的，替读者在 node 里选中 */
export const copyRaw = async (text, node, done = `已复制：${text}`) => {
  try { await navigator.clipboard.writeText(text); tell(done); return; } catch { /* 下面替他选中 */ }
  node.textContent = text;
  getSelection().selectAllChildren(node);
  tell("浏览器不允许直接复制，已选中，请按 Ctrl+C。");
};
/* 精确数值：每块数字下面一个，rows 是 [[名目, 原整数], …]，逐项抄不带分隔的整数 */
export const exactFold = (rows, key = "exact") => fold(key, "精确数值", el("div", { class: "exact" }, rows.map(([name, n]) => {
  const raw = capText(n, "Token"), out = el("span", {}, whole(n));
  return el("div", {}, el("span", {}, name), out, raw ? button("复制", () => copyRaw(raw, out), { class: "small", "data-k": `${key}-${name}`, "aria-label": `复制${name}的整数` }) : null);
})));
/* 费用列：rows 是 [[名目, 数, 小注], …]，头一行是总额；数空着写“未知” */
export const costTable = (rows, label = "费用估算") => el("table", { class: "costs", "aria-label": label }, el("tbody", {}, rows.filter(Boolean).map(([name, value, more], i) =>
  el("tr", { class: i ? null : "sum" }, el("th", { scope: "row" }, name, more ? el("small", {}, more) : null), el("td", {}, value ?? UNKNOWN)))));
/* 阻碍列表：一条原因配一个去处 { why, words, go, k }；没有去处的给 none 说明为什么 */
export const fixList = (rows) => el("ul", { class: "fix" }, rows.filter(Boolean).map((x) => el("li", {}, el("span", {}, x.why),
  x.go ? button(x.words, x.go, { "data-k": x.k }) : el("small", {}, x.none || "这一条没有可以直接修改的地方。"))));
/* 逐项处理的一行。三个钮各办各的，点一个只动这一件；哪个不许就不给，三个都不给的只能看。more 放折叠一类 */
export const itemRow = ({ id, title, words, rows = [], keep, decline, approve, more }) => el("li", { class: "item", tabindex: "-1", "data-k": `item-${id}` }, el("h4", {}, title), words ? p(words) : null, rows.length ? facts(...rows) : null,
  keep || decline || approve ? acts(keep ? button("暂留", keep, { "data-k": `keep-${id}`, "aria-label": `暂留 ${title}` }) : null,
    decline ? button("不再补发…", decline, { "data-k": `no-${id}`, "aria-label": `不再补发 ${title}` }) : null,
    approve ? button("批准补发…", approve, { class: "again", "data-k": `yes-${id}`, "aria-label": `批准补发 ${title}` }) : null) : null, more);
export const itemList = (rows, label) => el("ul", { class: "items", "aria-label": label }, rows);
/* 分工序推荐表的外框：宽窗是表，窄窗每道工序一段。heads 是各列名，每行头一格是工序 */
export const adviceTable = (heads, rows, label = "各工序使用的模型") => el("table", { class: "advice", "aria-label": label }, el("thead", {}, el("tr", {}, heads.map((h) => el("th", { scope: "col" }, h)))),
  el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => (i ? el("td", { "data-h": heads[i] }, c) : el("th", { scope: "row" }, c)))))));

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
  asking?.();  // 开着没答的那一问，算取消
  if (view !== was || name !== at.name) oops("");
  composing = false;
  /* 换一屏、换一本，先前选的段、页、字全清掉，不带到别的书上 */
  Object.assign(at, { view, name, id, words, book: null, last: "", seen: 0, panels: {}, looking: null, turn: at.turn + 1,
    segment: null, revise: null, revisePage: "", reviseWords: "", reviseOnly: "", reviseMark: undefined, replan: null, from: null, back: null, way: null, read: false, making: null }, more);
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
/* by 是按下的那个钮：没办成的话写在它下面。没办成交回空，不抛 */
export const act = async (ask_, note, by) => {
  at.making = null;  // 又办了别的，先前等着打开的那一次作罢
  try {
    const turn = at.turn, got = await talk("/do", ask_);
    if (got.opened) tell(`已在浏览器里打开。离线网页，关闭工作台以后也能看：\n${got.opened}`);
    else if (got.said) tell(got.said, true);
    else if (note) tell(note);
    if (!still(turn)) return got;
    if (got.book && (got.book !== at.name || at.view !== "book")) { await hooks.loadShelf(); await hooks.openBook(got.book); } else { at.last = ""; await hooks.refresh(true); }
    return got;
  } catch (e) { fail(e, by); return null; }
};
export const doHere = (action, more = {}, note, by) => act({ action, ...here(), ...more }, note, by);
/* 做一份阅读版，做好就打开：只等刚交出去的这一次。没做成、离开这本书、换页签、又办了别的，都作罢，日后做好了也不跳 */
export const making = (b) => Boolean(b?.jobs?.some((j) => j.running && j.action === "网页"));
export const makeAndOpen = async (more = {}, note, by) => {
  const mine = { started: false }, sent = doHere("new_web", more, note, by);
  at.making = mine;  // act 一开头清掉旧的，这里才记上这一次；等回话的时候被谁清掉了，就不再等
  const got = await sent;
  if (at.making !== mine) return got;
  if (!got) { at.making = null; return null; }
  mine.started = true;
  mine.job = got.job;
  at.last = "";
  await hooks.refresh(true);
  return got;
};
/* 每回看到新的情形问一次：是不是该打开了。等的那一次收了场就不再等，不管成没成 */
export const madeNow = (b) => {
  if (!at.making?.started || making(b)) return false;
  const { job } = at.making;
  at.making = null;
  return (b.jobs || []).find((j) => j.id === job)?.code === 0 && Boolean(b.can?.read);  // 只认这一条命令，别的动作做好的不算
};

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
/* names 里一项是内部值，或者 [内部值, 显示名]；pick 收到的总是内部值 */
export const parts = (key, label, names, now, pick, look_ = "") => el("nav", { class: `parts ${look_}`.trim(), "data-key": key, "aria-label": label },
  names.map((n) => (Array.isArray(n) ? n : [n, n])).map(([n, words]) => el("button", { type: "button", "aria-current": String(n === now), "data-k": `${key}-${n}`, onclick: () => pick(n) }, words)));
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
const WINDOWS = { key: "填写 API 密钥", pdf: "选文件", source: "选文件", images: "选图片", ledger: "指定收件记录", renew: "选资料文件" };
let watching = false;
/* 后台另起的小窗：一直看到它关掉，再说它的结果 */
export const watchWindow = async (kind, after) => {
  if (watching) return;
  watching = true;
  popup(`“${WINDOWS[kind] || kind}”的窗口已打开，请在那里完成。看不到窗口时，请查看任务栏。`);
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
export const chooseFolder = async (ask_, words = "选文件夹", by) => {
  popup(`“${words}”的窗口已打开，请在那里选择。看不到窗口时，请查看任务栏。`);
  try { return await talk("/do", ask_); } catch (e) { fail(e, by); return null; } finally { popup(""); }
};
