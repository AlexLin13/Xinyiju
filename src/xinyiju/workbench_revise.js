/* 修订：对照原页改译文、改注、改名，拆并挪补删；请模型检查一处（先看报价再发）；建议、相关改动。
   这一页签收起了，页上点不到；别处还用着这里的 idle、settle、marked。 */
import { $, acts, at, askSend, button, capCheck, cell, choose, doHere, el, fail, field, fold, hint, hooks, list, look as lookRaw, learnSpots, amt, amtText, oops, p, panel, perOf, popup, readUrl, scan,
  showPage, still, sums, sure, table, tabName, talk as talkRaw, tell, thisBook, tick, touched, typing, unitOf, wrong, here } from "./workbench_base.js";
import { edition, figureRow, goodWords } from "./workbench_book.js";
import { capField } from "./workbench_deal.js";
import { cash, guardForm } from "./workbench_money.js";
import { keyGate, sendsList, slowPicker } from "./workbench_open.js";

/* 修订这几样的话里都带段号：一律先换成读者认得的 */
const look = async (...asked) => learnSpots(await lookRaw(...asked));
const talk = async (...asked) => learnSpots(await talkRaw(...asked));
/* 前后两种写法，只标不一样的那一截 */
export const marked = (a, b) => {
  let i = 0, j = 0;
  while (i < Math.min(a.length, b.length) && a[i] === b[i]) i += 1;
  while (j < Math.min(a.length, b.length) - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j += 1;
  const cut = (t) => [t.slice(0, i), t.slice(i, t.length - j), t.slice(t.length - j)];
  const [x, y] = [cut(a), cut(b)];
  return el("div", { class: "sbs" }, el("div", {}, el("div", { class: "tag" }, "现在"), el("p", { class: "words" }, x[0], x[1] ? el("del", {}, x[1]) : null, x[2])),
    el("div", {}, el("div", { class: "tag" }, "改成"), b ? el("p", { class: "words" }, y[0], y[1] ? el("ins", {}, y[1]) : null, y[2]) : p("（删去）")));
};
const wait = (ms) => new Promise((done) => { setTimeout(done, ms); });
/* 上一次改完多半正在出网页，书锁在它手里；等它完了再存 */
export const idle = async () => {
  const busy = () => at.book?.jobs.some((j) => j.running);
  if (!busy()) return;
  popup("上一项还在收尾，完成后会接着保存……");
  try { for (let i = 0; i < 60 && busy(); i += 1) { await wait(500); await hooks.refresh(); } } finally { popup(""); }
};
/* 后台认的名目 → 给人看的名目；键存在书里和会话里，不改 */
const KINDS = { "查错": "模型检查", "牵连": "相关改动检查" }, kindName = (k) => KINDS[k] || k;
/* 存一批改动，或者处置建议。三种不能直接写的各有各的话：要先点头的、看过以后又变了的、碰到你先前改定过的 */
export const settle = async (ask) => {
  await idle();
  const got = await talk("/do", { ...ask, ...here() });
  if (got.asks) return await sure(`还没有保存，请先确认。照这样改：\n\n${got.asks.map((x) => `· ${x}`).join("\n")}`, "确认修改") ? settle({ ...ask, confirm: got.confirm }) : null;
  if (got.outdated || got.guarded) { oops(got.said); return got; }
  tell(got.same ? "和现在的内容相同，没有改动。" : [...got.done.said, ...got.done.hints, got.making ? "正在更新阅读版。" : got.behind ? "已保存，阅读版尚未更新；改完以后点“更新阅读版”。" : "",
    got.ripple ? `有 ${got.ripple} 段可能需要跟着改，在阅读页点开那一段会写明为什么。` : ""].filter(Boolean).join("\n"), true);
  at.last = "";
  hooks.refresh(true);
  return { ...got, ok: true };
};

/* 改了会影响到哪里：找得到的逐条列，找不全的也说一句 */
const impactList = (x) => (x.impact?.length || x.may_miss ? el("div", {}, x.impact?.length ? [p("可能受影响的："), list(x.impact.map((i) => `${i.id}：${i.why.join("；")}${i.locked ? "（你改定过，模型不会改动）" : ""}${i.note ? `。${i.note}` : ""}`))] : null, x.may_miss ? hint(x.may_miss) : null) : null);
/* 要付费的：先看报价，在确认框里点了才发 */
const askSays = (offer, unit) => {
  const m = (n) => amtText(n / offer.per, unit);
  return { title: `确认发送${kindName(offer.kind)}`, yes: "确认并发送", count: "发送前不能确定，合计不超过下面的预留", to: [offer.connector, offer.model].filter(Boolean).join("；") || undefined,
    what: (offer.sends?.length ? offer.sends : offer.scope).join("；"), hold: `最多 ${m(offer.estimate["最高"])}`,
    cost: !offer.real ? "模拟，不收费" : `${offer.money?.next ? `按所填费率估算，每次请求最多 ${cash(offer.money.next, offer.money.currency)}` : "未知，没有可以用来估算的费率"}。预计用量 ${m(offer.estimate["预计"])}，最多 ${m(offer.estimate["最高"])}，实际扣费以服务商账单为准`,
    scope: `只限这一次检查，返回的都是建议，不会改动译文。累计上限 ${m(offer.cap_micros)}`, not: "没有列在这里的段落" };
};
const offerBox = (ask, spot, sent) => {
  let last = "";
  const again = () => show(last).catch(fail), guard = guardForm("revise", again, true);
  const show = async (cap) => {
    last = cap;
    const offer = await look("revise_offer", { look: ask, cap, ...guard.ask() });
    if (offer.outdated) { spot.replaceChildren(p(offer.said, { class: "bad" })); return; }
    const unit = unitOf(offer), m = (n) => amt(n / offer.per, unit), box = capField(offer, { cap }), slow = offer.real ? null : slowPicker();
    const yes = button("确认发送检查…", async (me) => {
      if (!await askSend(askSays(offer, unit))) return;
      await idle();
      if (await doHere("revise_ask", { look: ask, token: offer.token, cap, ...guard.ask(), slow: slow ? slow.value() : 0 }, `已发送。返回的都是建议，列在“${PART_NAMES["建议"]}”里，不会替你修改。`, me)) sent();
    }, { "data-wait": true, "data-k": "ask-go" });
    /* 上限动过，这张报价就不作数：写错的当场说，写对的要重新计算过才能确认 */
    let moved = false;
    const off = () => (box.box.value.trim() ? capCheck(box.box.value, unit).error || "" : "");
    box.box.addEventListener("input", () => { moved = true; wrong(box.box, off()); gate(); });
    guard.lay(offer.money ?? undefined);
    const why = el("p", { class: "bad", "aria-live": "polite" }), keys = keyGate({ changed: () => gate() }), gate = () => { const w = moved ? "上限改过了，请先重新计算。" : guard.why() || (offer.real ? keys.why() : ""); yes.disabled = Boolean(w); why.textContent = w; };
    again.quiet = gate;
    if (offer.real) { keys.lay(at.book?.plan); keys.take().catch(fail); }
    gate();
    spot.replaceChildren(el("div", { class: "inset" }, el("h4", {}, `${kindName(offer.kind)}的报价`), p("会发送给模型的内容："), list(offer.scope), offer.sends?.length ? list(offer.sends) : null, offer.single ? p(offer.single.words) : null, impactList(offer),
      offer.spent + offer.estimate["最高"] > offer.cap_micros ? p("按最高用量计算会超过累计上限，超出的部分不会发送。要全部检查，请先提高下面的上限，再点“重新计算”。", { class: "bad" }) : null,
      sums(["预计用量", m(offer.estimate["预计"])], ["最高用量", m(offer.estimate["最高"])], ["已用和未结清预留", m(offer.spent)], ["累计上限", m(offer.cap_micros)]),
      guard.node, keys.node, why, offer.sends_to ? el("div", { class: "sends" }, el("h4", {}, "接收方"), sendsList(offer.sends_to)) : null,
      hint(`连接 ${offer.connector}，模型 ${offer.model}。${offer.price_note || ""}`), box.row, slow ? slow.row : null,
      acts(yes, button("重新计算", () => { if (off()) { box.box.focus(); return; } return show(box.value()); }, { "data-k": "ask-again" }), button("取消", () => spot.replaceChildren()))));
  };
  spot.replaceChildren(p("正在计算……"));
  return show("").catch((e) => { spot.replaceChildren(p(e.message, { class: "bad" })); if (e.otherBook) fail(e); });
};

/* 一条建议：采纳、不采纳、另改。done 是处置完做什么 */
const adviceRow = (a, done, box) => {
  const stay = ["维持", "不动"].includes(a.action), spot = el("div"), open = a.state === "待定";
  const pick = async (choice, text) => { const got = await settle({ action: "revise_decide", picks: [{ id: a.id, choice, ...(text === undefined ? {} : { text }) }] }); if (got) await done(); };
  const own = () => {
    if (spot.firstChild) { spot.replaceChildren(); return; }
    const t = el("textarea", { "aria-label": "另改成什么" }, a.after || a.before || "");
    spot.append(el("div", { class: "inset" }, field(`把整段${a.side}改成`, t), acts(button("保存我写的", () => pick("另改", t.value), { "data-wait": true }))));
    t.focus();
  };
  return el("li", {}, el("div", { class: "pick" }, box || null, el("span", {}, el("b", {}, { "维持": "检查过，建议不改", "不动": "检查过，建议不动" }[a.action] || `建议${a.action}`),
    `　${a.target}　`, el("span", { class: "tag" }, open ? a.id : `${a.id}　${a.state === "过期" ? "已过期：检查以后这一处又改过" : a.state}`))),
    a.protected && !stay ? p("这一处是你先前改定的，要采纳请单独操作。", { class: "bad" }) : null, p(`理由：${a.reason}`),
    a.before !== null && a.before !== a.after ? marked(a.before, a.after) : null,
    open ? acts(button(stay ? "知道了" : "采纳", () => pick("采纳"), { class: "small" }), button("不采纳", () => pick("不采纳"), { class: "small" }),
      a.action === "删注" ? null : button("另改", own, { class: "small" }), a.target.startsWith("U") ? button("看这一段", () => reviseAt(a.target), { class: "small" }) : null) : null, spot);
};

const PARTS = ["挑一段改", "建议", "牵连", "书名、译名、导读"];
const PART_NAMES = { "挑一段改": "修改一段", "建议": "模型建议", "牵连": "相关改动", "书名、译名、导读": "书名、译名、导读" };
let reviseNow = null;  // 修订这一页签的重画，改完、收到建议以后调
export const reviseAt = (sid) => { at.segment = sid; at.revise = "挑一段改"; if (hooks.tabNow() === "改书" && reviseNow) reviseNow(); else hooks.setTab("改书"); window.scrollTo(0, 0); };
const revisePanel = () => {
  const bar = el("div"), body = el("div"), node = el("section", { "data-key": "revise" }, bar, body);
  let turnNo = 0, kept = null, counts = {}, olds = [];  // olds：刚改过的译名，旧译法还写在哪些地方
  const short = (t, n = 60) => { const x = t.replace(/\s+/g, " ").trim(); return x.length > n ? `${x.slice(0, n)}……` : x; };
  const label = (s) => `第 ${s.pages[0]} 页　${s.role}　${short(s.words || s.source, 24)}`;
  const go_ = (part) => { olds = []; at.revise = part; at.segment = null; reviseNow(); };

  /* 挑一段：一次只取原书一页的，要找字的一批一批取，几百页的书也一样快 */
  const pickOne = async () => {
    const finding = Boolean(at.reviseWords || at.reviseOnly);
    const got = await look("revise_book", finding ? { words: at.reviseWords, only: at.reviseOnly } : { page: at.revisePage || 0 });
    const page = el("input", { type: "number", min: 1, max: at.book?.pages, value: got.page ?? "", "data-free": true }), words = el("input", { type: "search", value: at.reviseWords, "data-free": true });
    const only = choose([["", "不限"], ["没办成", "没有译成、没有校完的"], ["改定过", "我改定过的"]].map(([v, w]) => [v, w, { selected: v === at.reviseOnly }]), { "data-free": true });
    const turn = (n) => { Object.assign(at, { revisePage: n, reviseWords: "", reviseOnly: "" }); return reviseNow(); };
    const jump = () => turn(Math.max(1, Math.floor(Number(page.value)) || 1)), find = () => { if (words.value.trim() && !goodWords(words)) return undefined; Object.assign(at, { reviseWords: words.value.trim(), reviseOnly: only.value }); return reviseNow(); };
    page.onkeydown = (e) => { if (e.key === "Enter") jump(); };
    words.onkeydown = (e) => { if (e.key === "Enter" && !e.isComposing) find(); };
    const row = (s) => el("li", {}, el("div", {}, el("div", { class: "hint" }, `${s.role}，原书第 ${s.pages.join("、")} 页`, ["译成", "无文字"].includes(s.state) ? "" : `，${s.state}`, s.protected ? "，你改定过" : ""),
      el("p", { class: "words" }, short(s.words || s.source || "（没有字）", 120))), button("修改这一段", () => reviseAt(s.id), { class: "small", "aria-label": `修改 ${label(s)}` }));
    const out = el("ul", { class: "hits compact" }, got.segments.map(row)), more = el("div");
    const rest = (next) => more.replaceChildren(...(next ? [button(`继续列出（已列 ${out.children.length} 段，共 ${got.total} 段）`, async () => {
      const add = await look("revise_book", { words: at.reviseWords, only: at.reviseOnly, start: next });
      out.append(...add.segments.map(row));
      rest(add.next);
    })] : []));
    rest(got.next);
    const before = got.pages.filter((n) => n < got.page).pop(), after = got.pages.find((n) => n > got.page);
    const walk = () => acts(before ? button(`← 第 ${before} 页`, () => turn(before), { class: "small" }) : null, after ? button(`第 ${after} 页 →`, () => turn(after), { class: "small" }) : null,
      button("看原页", () => showPage(thisBook(), got.page), { class: "small" }));
    return [el("div", { class: "form" }, field("跳到原书第几页", page), acts(button("前往", jump)), field("在全书里查找", words), field("只看", only), acts(button("查找", find))),
      hint(finding ? `找到 ${got.total} 段。` : `原书第 ${got.page} 页，${got.total ? `${got.total} 段` : "这一页没有字"}。`), finding ? acts(button("返回按页查看", () => turn(at.revisePage || 0), { class: "small" })) : walk(), out, more, !finding && got.total > 8 ? walk() : null];
  };

  /* 一段的全貌 */
  const oneSegment = async (sid) => {
    let v;
    try { v = await look("revise_segment", { id: sid }); } catch (e) { if (e.otherBook || e.closed) throw e; at.segment = null; return [p(e.message, { class: "bad" }), await pickOne()]; }
    const mine = (pending?.drafts || []).filter((x) => x.id === sid), drafted = mine.find((x) => x.do === "改译文");
    const words = el("textarea", { "aria-label": "译文" }, v.words), source = el("textarea", { "aria-label": "原文", lang: "und" }, v.source);
    const notes = v.ai_notes.map((n) => [n, el("textarea", { "aria-label": `AI 注 ${n.id}` }, n.text)]);
    const drafts = () => [["译文", words], ["原文", source], ...notes.map(([n, x]) => [`AI 注 ${n.id}`, x])].filter(([, x]) => x.value !== x.defaultValue).map(([k, x]) => `${k}：${x.value}`);
    const spot = el("div"), paid = el("div");
    const reload = async (to = sid) => { at.segment = to; await reviseNow(); };
    /* 看过以后又变了的：重新取；你写的不丢，留在上面照着再填，存成了或者说不要了才拿掉 */
    const after = async (got, to) => { if (got?.outdated) { if (drafts().length) kept = { sid, words: drafts() }; await reload(); } else if (got?.ok) { kept = null; await reload(to); } };
    const save = async (me) => {
      const items = [...(words.value !== v.words ? [{ do: "改译文", id: sid, seen: v.seen, text: words.value }] : []), ...(source.value !== v.source ? [{ do: "改原文", id: sid, seen: v.seen, text: source.value }] : []),
        ...notes.filter(([n, x]) => x.value !== n.text).map(([n, x]) => ({ do: "改注", id: n.id, seen: n.seen, text: x.value }))];
      if (!items.length) { wrong(me, "没有改动，不需要保存。"); return; }
      await after(await settle({ action: "revise", items }));
    };
    /* 拆、并、调序这些动得多的，先做给你看，点了头才写 */
    const plan = async (items, to) => {
      spot.replaceChildren();  // 上一次的样子先收掉，免得和这一次的混了
      let got;
      try { got = await look("revise_preview", { items }); } catch (e) { spot.replaceChildren(p(`不能这样改：${e.message}`, { class: "bad" })); spot.scrollIntoView({ block: "nearest" }); if (e.otherBook || e.closed) fail(e); return; }
      if (got.outdated) { oops(got.said); await reload(); return; }
      const first = got.changes.map((x) => x).find((x) => x.after && !x.before)?.id;
      spot.replaceChildren(el("div", { class: "inset" }, el("h4", {}, "修改后的样子，还没有保存"), list(got.said), impactList(got), got.asks.length ? list(got.asks.map((x) => el("span", { class: "bad" }, x))) : null,
        got.changes.map((x) => el("div", {}, el("div", { class: "tag" }, `${x.id}${x.after ? x.before ? "" : "（新的）" : "（不再用）"}`),
          x.after ? [el("p", { class: "read" }, el("b", {}, "原文"), x.after.source), el("p", { class: "read" }, el("b", {}, "译文"), x.after.words || "（还没有）")] : null)),
        acts(button("确认修改", async () => { const done = await settle({ action: "revise", items, ...(got.token ? { confirm: got.token } : {}) }); await after(done, to || first || sid); }, { "data-wait": true }), button("取消", () => spot.replaceChildren()))));
      spot.scrollIntoView({ block: "nearest" });
    };
    const { nearby, twin } = v, seen = (x) => nearby.find((s) => s.id === x)?.seen;  // twin：后面同一种身份的那一段，只有它并得起来
    const where = (props) => choose(nearby.map((s) => [s.id, label(s)]), props);
    const text = (props = {}) => el("input", { type: "text", ...props });
    const cutSource = text(), cutWords = text(), glue = choose([["", "按原书的样子，由程序判断"], ["加一个空格接", "中间加一个空格"], ["照原样直接接", "直接相连"], ["去掉连字符直接接", "去掉行末连字符再相连"], ["换一行接", "换一行（只用于表）"]]), joined = el("textarea", { placeholder: "空着就把两段译文前后相连" });
    const spotAfter = choose([["", "全书最前面"], ...nearby.map((s) => [s.id, `${label(s)} 的后面`, { selected: s.id === v.prev }])]);
    const owners = nearby.filter((s) => ["正文", "标题"].includes(s.role) || v.belongs_to.includes(s.id)).map((s) => [s.id, tick(label(s), { checked: v.belongs_to.includes(s.id) })]);
    const hangTo = where(), hangFrom = v.cited_by.length > 1 ? choose(v.cited_by.map((x) => [x, x])) : null, afterSource = text(), afterWords = text();
    const role = choose(["正文", "标题", "原注", "表"].map((x) => [x, x])), side = choose([["after", "这一段的后面"], ["before", "这一段的前面"]]), printed = choose([...new Set([...v.pages, ...nearby.flatMap((s) => s.pages)])].sort((a, b) => a - b).map((n) => [n, `第 ${n} 页`, { selected: n === v.pages[0] }]));
    const addSource = el("textarea", { placeholder: "按原书的文字填写" }), addWords = el("textarea", { placeholder: `可以先空着，以后自己填写，或者在“${PART_NAMES["牵连"]}”里请模型补译` }), addNo = text({ maxlength: 20 });
    const insert = () => { const front = side.value === "before", at_ = front ? v.prev || "" : sid;
      return plan([{ do: "插", after: at_, seen: front ? (v.prev ? seen(v.prev) : null) : v.seen, role: role.value, page: Number(printed.value), text: addSource.value, words: addWords.value.trim() ? addWords.value : null, note_no: addNo.value.trim() || null }]); };
    const question = el("textarea", { maxlength: 1000, placeholder: "请写明疑问，例如：这里的“沙洲”指的是哪里？" }), quote = text({ placeholder: "可以空着" });
    return [
      acts(button("← 返回各段", () => go_("挑一段改"), { class: "small" }), v.prev ? button("上一段", () => reviseAt(v.prev), { class: "small" }) : null, v.next ? button("下一段", () => reviseAt(v.next), { class: "small" }) : null),
      el("h3", {}, `${v.role}${v.note_no ? ` ${v.note_no}` : ""}，原书第 ${v.pages.join("、")} 页`, v.state === "译成" ? null : el("span", { class: "tag" }, `　${v.state}`)),
      kept?.sid === sid ? el("div", { class: "inset" }, p("这一段在你查看以后又变过，下面是现在的内容。你刚才写的没有保存，保留在这里：", { class: "bad" }), kept.words.map((x) => el("pre", { class: "said" }, x)),
        button("丢弃", (me) => { kept = null; me.closest(".inset").remove(); }, { class: "small" })) : null,
      drafted ? el("div", { class: "inset" }, p(`这一段有一份没有生效的草稿（${drafted.saved_at}）${drafted.fresh ? "" : "。保存草稿以后这一段又变过，填回来以前请先核对"}：`), el("p", { class: "words" }, drafted.text),
        acts(button("填入下面", () => { words.value = drafted.text; words.focus(); }, { class: "small" }), button("丢弃草稿", async () => { await talk("/do", { action: "revise_draft", ...here(), draft: drafted.draft, drop: true }); await reload(); }, { class: "small" }))) : null,
      Object.entries(v.protected).map(([k, w]) => hint(`${k}是${w}，以后模型不会改它；涉及它的建议都会单独询问你。`)),
      v.reasons.length ? p(v.reasons.join("；"), { class: "bad" }) : null,
      v.ripple.length ? el("div", { class: "inset" }, p(`可能需要跟着改：${v.ripple.join("；")}。`), acts(button("已核对，不用改", async () => after(await settle({ action: "revise", items: [{ do: "不用动", id: sid, seen: v.seen }] })), { class: "small" }))) : null,
      v.advice.length ? [el("h4", {}, "待处理的建议"), el("ul", { class: "hits" }, v.advice.map((a) => adviceRow(a, () => reload())))] : null,
      el("div", { class: "pair" }, el("div", {}, scan(v.pages[0]), v.pages.length > 1 ? el("div", { class: "pages" }, v.pages.slice(1).map((n) => button(`还有第 ${n} 页`, () => showPage(thisBook(), n), { class: "small" }))) : null),
        el("div", {}, field("译文", words), field("原文（抄错了才改）", source),
          v.original_notes.length ? hint("引用的原注：", v.original_notes.map((n) => button(`注 ${n.note_no || n.id}`, () => reviseAt(n.id), { class: "small" }))) : null,
          v.cited_by.length ? hint("引用这条注的段落：", v.cited_by.map((x) => button(x, () => reviseAt(x), { class: "small" }))) : null,
          notes.map(([n, x]) => el("div", {}, field(`AI 注${n.by === "读者" ? "（你改定的）" : ""}${n.quote ? `，注在“${n.quote}”` : ""}`, x),
            button("删除这条注", async () => after(await settle({ action: "revise", items: [{ do: "删注", id: n.id, seen: n.seen }] })), { class: "small" }))),
          hint("〔注 1〕这样的记号是注号，请保留；填写的内容按原样保存。保存以后标明是你改定的，不花钱。"),
          acts(button("保存这一段的改动", save, { class: "go", "data-k": "save" }), button("保存为草稿", async (me) => {
            const items = [...(words.value !== v.words ? [["改译文", sid, v.seen, words.value]] : []), ...(source.value !== v.source ? [["改原文", sid, v.seen, source.value]] : []), ...notes.filter(([n, x]) => x.value !== n.text).map(([n, x]) => ["改注", n.id, n.seen, x.value])];
            if (!items.length) { wrong(me, "没有改动，不需要保存。"); return; }
            for (const [does, id, seen_, text_] of items) await talk("/do", { action: "revise_draft", ...here(), do: does, id, seen: seen_, text: text_ });
            tell("草稿已保存，只存在本机，译文和正在进行的任务都没有变。");
            await reload();
          }, { "data-k": "draft" })))),
      v.figure_mode ? el("div", { class: "inset" }, el("h4", {}, "这张图的显示方式"), figureRow({ id: sid, pages: v.pages, mode: v.figure_mode }, false)) : null,
      fold("ask", "请模型检查这一段（需付费，先看报价）", p("把这一段的原页图、原文、译文和有关的注发给模型复核一次。返回的只是建议和理由，不会替你修改。"),
        field("哪里有疑问", question), field("针对哪几个字", quote), acts(button("查看报价", () => offerBox({ kind: "查错", id: sid, seen: v.seen, question: question.value, quote: quote.value }, paid, () => go_("建议")))), paid),
      fold("versions", `历次译文（${v.versions.length} 版）`, v.versions.slice().reverse().map((x) => el("div", {}, hint(`第 ${x.no} 版${x.now ? "（现在用的）" : ""}，${x.how}`), el("p", { class: "words" }, x.words),
        x.now ? null : acts(button("把这一版填入上面", () => { words.value = x.words; words.focus(); }, { class: "small" }), button("采用这一版", () => plan([{ do: "用旧稿", id: sid, seen: v.seen, no: x.no }]), { class: "small", "aria-label": `采用第 ${x.no} 版译文` }))))),
      fold("more", "拆分、合并、移动、补充、删除", hint("这些改动较大，会先显示改后的样子，确认以后才保存。"),
        v.role === "图" ? null : [el("h4", {}, "从中间拆分"), el("div", { class: "form" }, field("后一段的原文从哪几个字起", cutSource), field("后一段的译文从哪几个字起（可空）", cutWords),
          acts(button("预览拆分结果", () => plan([{ do: "拆", id: sid, seen: v.seen, source_from: cutSource.value, words_from: cutWords.value || null }])))),
        twin ? [el("h4", {}, `与后面那一段${v.role}合并：${label(twin)}`), el("div", { class: "form" }, field("原文怎样相连", glue)), field("合并以后的整段译文", joined),
          acts(button("预览合并结果", () => plan([{ do: "并", id: sid, seen: v.seen, next: twin.id, seen_next: twin.seen, join: glue.value || null, ...(joined.value.trim() ? { text: joined.value } : {}) }])))] : null],
        el("h4", {}, "移动位置"), el("div", { class: "form" }, field("排在哪一段后面", spotAfter), acts(button("预览移动结果", () => plan([{ do: "调序", id: sid, seen: v.seen, after: spotAfter.value }])))),
        ["正文", "标题"].includes(v.role) ? null : [el("h4", {}, "它属于哪一段"), owners.map(([, t]) => t.row), acts(button("预览归属结果", () => plan([{ do: "改归属", id: sid, seen: v.seen, belongs_to: owners.filter(([, t]) => t.box.checked).map(([x]) => x) }])))],
        v.role === "原注" && nearby.length ? [el("h4", {}, "把这条注移到另一段"), el("div", { class: "form" }, hangFrom ? field("从哪一段移走", hangFrom) : null, field("移到哪一段", hangTo), field("注号放在原文哪几个字后面", afterSource), field("注号放在译文哪几个字后面", afterWords),
          acts(button("预览移动结果", () => { const from = hangFrom ? hangFrom.value : v.cited_by[0] || null;
            return plan([{ do: "改挂", id: sid, seen: v.seen, from, seen_from: from ? seen(from) : null, to: hangTo.value, seen_to: seen(hangTo.value), after_source: afterSource.value || null, after_words: afterWords.value || null }]); })))] : null,
        el("h4", {}, "补充遗漏的一段"), el("div", { class: "form" }, field("插在", side), field("是什么", role), field("印在原书", printed), field("注号（原注才写）", addNo)), field("原文", addSource), field("译文", addWords),
        acts(button("预览补充结果", insert)),
        el("h4", {}, "删除这一段"), hint("删除的内容仍然保留，退回以前的版本就能恢复。"), acts(button("预览删除结果", () => plan([{ do: "删", id: sid, seen: v.seen }], v.next || v.prev)))),
      spot];
  };

  /* 建议 */
  const advicePart = (got) => {
    const open = got.advice.filter((a) => a.state === "待定"), past = got.advice.filter((a) => a.state !== "待定"), said = el("div");
    const ticks = open.map((a) => [a, el("input", { type: "checkbox", "aria-label": `勾上 ${a.id}` })]);
    const batch = async (choice, me) => {
      const picks = ticks.filter(([, x]) => x.checked).map(([a]) => ({ id: a.id, choice }));
      if (!picks.length) { wrong(me, "请先勾选几条建议。"); return; }
      const done = await settle({ action: "revise_decide", picks });
      if (done?.guarded) { said.replaceChildren(p(`${done.said}。这几条已取消勾选，其余的仍然勾着，可以再点一次。`, { class: "bad" })); for (const [a, x] of ticks) if (done.guarded.includes(a.id)) x.checked = false; } else if (done) await reviseNow();
    };
    const box = el("div"), spent = (c) => amtText(c.spent_micros / perOf(unitOf(at.book)), unitOf(at.book));
    const again_ = async (c) => offerBox(c.kind === "查错" ? { kind: c.kind, id: c.asked.id, seen: (await look("revise_segment", { id: c.asked.id })).seen, question: c.asked.question }
      : { kind: c.kind, ids: [...c.asked.ripple, ...c.asked.fill] }, box, () => go_("建议"));
    const going = got.cases.filter((c) => c.state === "在办"), lost = got.cases.filter((c) => c.state === "没办成").pop() === got.cases[got.cases.length - 1] ? got.cases[got.cases.length - 1] : null, leaving = !going.length && at.book?.jobs.some((j) => j.running && ["查错", "牵连"].includes(j.action));
    return [leaving ? el("div", { class: "inset" }, p("正在发送检查请求……")) : got.cases.length ? null : p(`还没有请模型检查过。在“${PART_NAMES["挑一段改"]}”里打开一段，可以请它检查；改过原文或译名以后，在“${PART_NAMES["牵连"]}”里可以请它检查别处要不要跟着改。`),
      at.book?.working ? going.map((c) => el("div", { class: "inset" }, p(`${kindName(c.kind)} ${c.case} 正在进行，返回以后列在这里。`))) : null,
      lost ? p(`最近一次检查 ${lost.case} 没有完成：${lost.why}。可以在下面“检查记录”里再查一次。`, { class: "bad" }) : null,
      open.length ? [el("h3", {}, `待处理 ${open.length} 条`), said, el("ul", { class: "hits" }, ticks.map(([a, x]) => adviceRow(a, reviseNow, open.length < 2 ? null : x))),
        open.length < 2 ? null : acts(button("采纳勾选的", (me) => batch("采纳", me), { class: "go", "data-k": "batch-yes" }), button("不采纳勾选的", (me) => batch("不采纳", me), { "data-k": "batch-no" }), button("全部勾选", () => { for (const [, x] of ticks) x.checked = true; }))]
        : got.cases.length ? p("没有待处理的建议。") : null,
      got.cases.length ? fold("cases", `检查记录 ${got.cases.length} 次`, table(["编号", "内容", "状态"], got.cases.map((c) => [cell("tag", c.case), c.kind === "查错" ? `${kindName(c.kind)}：${c.asked.question}（${c.asked.id}）` : `${kindName(c.kind)}：${[...c.asked.ripple, ...c.asked.fill].join("、")}`,
        [c.failed && c.state === "交回了" ? `已返回，${c.failed} 项没有完成` : c.state, c.why ? `：${c.why}` : "", `。用了 ${spent(c)}。`,
          c.again ? button("再查一次（先看报价）", () => again_(c), { class: "small" }) : null]])), box) : null,
      past.length ? fold("past", `已处理和已过期 ${past.length} 条`, el("ul", { class: "hits" }, past.map((a) => adviceRow(a, reviseNow)))) : null];
  };

  /* 相关改动 */
  const ripplePart = (got) => {
    const spot = el("div"), whose = (i) => i.id.startsWith("U") ? i.id : i.id === "导读" ? "导读" : `AI 注 ${i.id}`;
    const edit = (i) => (i.id === "导读" ? go_(PARTS[3]) : reviseAt(i.home || i.id));
    const ticks = got.items.map((i) => [i, el("input", { type: "checkbox", checked: i.near, "aria-label": `勾上 ${i.id}` })]);
    const chosen = () => ticks.filter(([, x]) => x.checked).map(([i]) => i.id);
    const fine = async (ids, me) => { if (!ids.length) { wrong(me, "请先勾选几处。"); return; } if (await settle({ action: "revise", items: ids.map((id) => ({ do: "不用动", id, ...(id === "整体" ? {} : { seen: got.items.find((i) => i.id === id).seen }) })) })) await reviseNow(); };
    if (!got.items.length && !got.hints.length && !got.unknown.length) return [p("没有找到需要跟着改的地方。改了原文、译名或段落次序以后，可能受影响的会列在这里。"), hint("内容上相隔很远的关联可能找不全。")];
    return [p("你改过原文、译名或段落次序，下面这些地方可能需要跟着改。暂时不处理也可以，提示会一直保留。可以自己改，也可以请模型检查，它只给建议。"),
      ticks.length ? el("ul", { class: "hits" }, ticks.map(([i, x]) => el("li", {}, el("div", { class: "pick" }, x, el("span", {}, el("b", {}, `${whose(i)}　${i.kind}`), i.near ? "" : el("span", { class: "tag" }, i.regrouped ? "　只是分组变了，文字没有变，默认不发送" : "　相隔较远，默认不发送"), i.locked ? el("span", { class: "tag" }, "　你改定过") : null)),
        p(i.why.join("；")), el("p", { class: "words" }, short(i.text, 160)), acts(
          (i.id.startsWith("U") ? i.names : []).map(([old, now]) => button(`把“${old}”换成“${now}”`, async () => { const done = await settle({ action: "revise", items: [{ do: "换字", id: i.id, seen: i.seen, old, new: now }] }); if (done) await reviseNow(); }, { class: "small" })),
          button("自己修改", () => edit(i), { class: "small" }), button("已核对，不用改", (me) => fine([i.id], me), { class: "small" }))))) : null,
      ticks.length ? acts(button("请模型检查勾选的（先看报价）", (me) => (chosen().length ? offerBox({ kind: "牵连", ids: chosen() }, spot, () => go_("建议")) : wrong(me, "请先勾选几处。")), { "data-k": "ripple-ask" }), button("勾选的都不用改", (me) => fine(chosen(), me), { "data-k": "ripple-fine" })) : null, spot,
      got.unknown.length ? p(`查不到当时的翻译依据，是否受影响未知：${got.unknown.join("、")}。`, { class: "bad" }) : null,
      got.hints.length ? [el("h4", {}, "影响全书的几项，是否重新检查由你决定"), list(got.hints), acts(button("这几项已核对", (me) => fine(["整体"], me), { class: "small" }))] : null];
  };

  /* 书名、译名、导读 */
  const namesPart = (view) => {
    const title = el("input", { type: "text", maxlength: 200, value: view.title }), author = el("input", { type: "text", maxlength: 200, value: view.author });
    const names = view.names.map((n) => [n, el("input", { type: "text", value: n.translation, "aria-label": `${n.source} 的译法` })]);
    const was = view.guide ? view.guide.paragraphs.join("\n\n") : "", guide = el("textarea", { class: "tall", "aria-label": "导读" }, was);
    const save = async (me) => {
      const table_ = { seen: view.names_seen }, moved = names.filter(([n, x]) => x.value.trim() !== n.translation);
      const items = [...(title.value.trim() !== view.title ? [{ do: "改书名", ...table_, text: title.value }] : []), ...(author.value.trim() !== view.author ? [{ do: "改作者", ...table_, text: author.value }] : []),
        ...moved.map(([n, x]) => ({ do: "改译名", ...table_, source: n.source, scope: n.scope, text: x.value })), ...(guide.value !== was ? [{ do: "改导读", seen: view.guide.seen, text: guide.value }] : [])];
      if (!items.length) { wrong(me, "没有改动，不需要保存。"); return; }
      const pairs = moved.map(([n, x]) => [n.translation, x.value.trim()]), done = await settle({ action: "revise", items });
      if (!done) return;
      if (done.ok) olds = await Promise.all(pairs.map(async ([old, now]) => [old, now, (await look("revise_uses", { old, new: now })).uses]));
      await reviseNow();
    };
    const left = olds.length ? el("div", { class: "inset" }, el("h4", {}, "仍在使用旧译法的地方"), hint("只改了译名表，正文没有改动。同形不同义的也会列出来，是否替换请逐处核对。"),
      olds.map(([old, now, uses]) => [p(`“${old}”改成“${now}”：${uses.length ? "" : "别处没有使用。"}`), uses.length ? el("ul", { class: "lists" }, uses.map((u) =>
        el("li", {}, `${u.where}${u.id === u.where ? "" : ` ${u.id}`}（${u.count} 处）：${u.text}　`, u.id.startsWith("U") ? button("查看这一段", () => reviseAt(u.id), { class: "small" }) : null))) : null])) : null;
    return [left, el("div", { class: "form" }, field("中文书名", title), field("作者", author)),
      names.length ? [el("h4", {}, `译名表（${names.length} 条）`), table(["原名", "译法", "适用范围", "来源"], names.map(([n, x]) => [n.source, x, cell("tag", n.scope), cell("tag", n.by === "读者" ? "你填写的" : "程序拟定")]))] : p("这本书没有译名表。"),
      view.guide ? [el("h4", {}, "导读"), field("空一行就是另起一段；全部删空就是不要导读", guide)] : null, hint(`目录里的标题和正文一样，在“${PART_NAMES["挑一段改"]}”里修改。`), acts(button("保存", save, { class: "go", "data-k": "names-save" }))];
  };

  /* 存了几处、下一步撤销的是哪一个动作、攒不攒：都照后台说的 */
  let pending = null;
  const undo = async (x, redo) => { await settle({ action: "revise_undo", number: x.number, ...(redo ? { redo: true } : {}) }); await reviseNow(); };
  const places = (x) => (x.places || []).map((y) => y.what).join("、");
  const pendingBar = () => {
    if (!pending) return null;
    const x = pending, batch = tick("暂不更新，改完几处再一起更新阅读版", { checked: x.batch, "data-free": true });
    batch.box.onchange = async () => { const got = await talk("/do", { action: "revise_batch", ...here(), on: batch.box.checked }); tell(got.words); await reviseNow(); };
    const loose = (n) => { const spot = el("input", { type: "text", placeholder: "填写现在译文里的几个字", "aria-label": `${n.id} 放在哪几个字后面` });
      return el("li", {}, p(`${n.id}　原来在“${n.quote}”后面，${n.why}`), el("p", { class: "words" }, n.text), acts(spot, button("放到这几个字后面", async () => { if (await settle({ action: "revise", items: [{ do: "挂注", id: n.id, seen: n.seen, quote: spot.value }] })) await reviseNow(); }, { class: "small" }), button("看这一段", () => reviseAt(n.segment_id), { class: "small" }))); };
    return el("div", { class: "pending" }, x.gate && !x.gate.can ? p([el("b", {}, `${x.gate.state}　`), x.gate.why], { class: "bad" }) : null,
      acts(el("b", { role: "status" }, x.words), x.saved ? button(`更新阅读版（${x.saved} 处）`, async () => { const got = await talk("/do", { action: "revise_batch", ...here(), make: true }); tell(got.words); at.last = ""; await hooks.refresh(true); await reviseNow(); }, { "data-k": "batch-make" }) : null,
        x.undo ? button(`撤销上一次改动（${places(x.undo) || x.undo.what}）`, () => undo(x.undo), { class: "small", "data-k": "undo" }) : null, x.redo ? button(`重做（${places(x.redo) || x.redo.what}）`, () => undo(x.redo, true), { class: "small", "data-k": "redo" }) : null),
      batch.row, x.saved ? fold("pending-places", "已保存、阅读版还没有更新的几处", list(x.places.map((y) => y.what))) : null,
      x.drafts.length ? fold("drafts", `没有生效的草稿 ${x.drafts.length} 份`, el("ul", { class: "hits" }, x.drafts.map((y) => el("li", {}, p(`${y.id}　${y.do}${y.fresh ? "" : "　保存以后那一处又变过"}`), el("p", { class: "words" }, short(y.text, 80)),
        acts(y.id.startsWith("U") ? button("前往这一段", () => reviseAt(y.id), { class: "small" }) : null, button("丢弃", async () => { await talk("/do", { action: "revise_draft", ...here(), draft: y.draft, drop: true }); await reviseNow(); }, { class: "small" })))))) : null,
      x.loose_notes.length ? fold("loose", `待定位的 AI 注 ${x.loose_notes.length} 条`, hint("译文改过以后，注原来所在的文字没有了。注还在，请指定放到哪里；不指定的先放在段末。"), el("ul", { class: "hits" }, x.loose_notes.map(loose))) : null);
  };
  const draw_ = async () => {
    const mine = turnNo += 1, turn = at.turn, part = at.revise || PARTS[0], late = () => !still(turn) || mine !== turnNo;
    if (!body.firstChild) body.replaceChildren(p("正在读取……"));
    let kids;
    try {
      pending = await look("revise_pending");
      if (late()) return;
      kids = part === "建议" ? advicePart(await look("revise_advice")) : part === "牵连" ? ripplePart(await look("revise_ripple"))
        : part === PARTS[3] ? namesPart(await look("revise_names")) : await (at.segment ? oneSegment(at.segment) : pickOne());
    } catch (e) {
      if (late()) return;
      bar.replaceChildren();
      body.replaceChildren(p(e.message, { class: "bad" }), acts(button("返回各段", () => { Object.assign(at, { reviseWords: "", reviseOnly: "", revisePage: "" }); return go_(PARTS[0]); })));
      if (e.otherBook || e.closed) fail(e);
      return;
    }
    if (late()) return;
    const tabs = PARTS.map((x) => el("button", { type: "button", "aria-current": String(x === part), "data-k": `part-${x}`, onclick: () => go_(x) }, PART_NAMES[x], el("span", {}, counts[x] ? `（${counts[x]}）` : "")));
    const back = at.from ? el("p", {}, el("a", { href: readUrl(at.name, at.id, at.from.v, at.from.sid) }, "返回阅读位置"),
      at.from.v && at.book?.web.versions.length && at.from.v !== at.book.web.current ? el("span", { class: "hint" }, `　刚才阅读的是${edition(at.from.v)}，这里修改的是当前译文。`) : null) : null;
    bar.replaceChildren(...[back, el("nav", { class: "parts minor", "aria-label": `${tabName("改书")}的分页` }, tabs), pendingBar()].filter(Boolean));
    body.replaceChildren(...kids.flat(Infinity).filter(Boolean));
    /* 页签上的数另取，不叫读者等它 */
    look("revise_waiting").then((n) => { if (late()) return; counts = { "建议": n.advice, "牵连": n.ripple }; PARTS.forEach((x, i) => { tabs[i].lastChild.textContent = counts[x] ? `（${counts[x]}）` : ""; }); }).catch(() => {});
  };
  /* 手上有没有没存的字、没点完的单子；有就不自己重画 */
  node.busy = () => Array.from(body.querySelectorAll(":is(input, textarea, select):not([data-free])")).some(touched) || Boolean(body.querySelector(".inset [data-wait]")) || Boolean(at.segment && body.querySelector("details[open]"));
  node.news = () => { if (!$(".news", bar)) bar.append(acts(button("内容有更新，重新读取（没有保存的文字会丢失）", draw_, { class: "small news" }))); };
  reviseNow = draw_;
  draw_();
  return node;
};
/* 命令办完、出了新版，跟着重取；正写到一半的不动 */
export const reviseTab = (b) => {
  const node = panel("revise", "", revisePanel), mark = `${b.working}|${b.web.versions.join()}|${b.web.behind}|${b.jobs.some((j) => j.running)}|${b.stuck.length}`;
  if (at.reviseMark !== undefined && at.reviseMark !== mark) { if (node.busy() || node.contains(typing())) node.news(); else reviseNow(); }
  at.reviseMark = mark;
  return node;
};
/* 换一屏、换一本，手上这一段的重画也作废 */
export const leaveRevise = () => { reviseNow = null; };
