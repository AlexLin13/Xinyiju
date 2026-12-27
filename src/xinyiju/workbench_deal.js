/* 要读者点头的两处：看过试读以后的那一张单子，和读完全书的正式报价。
   数、条件、码都照后台交回的摆；改了哪一项就带着新值再问一次，问回来以前按不下去。看过哪一张就交哪一张的码。 */
import { $, acts, adviceTable, amtText, askSend, at, button, capCheck, capRead, capText, cell, choose, doHere, el, exactFold, facts, fail, field, fold, fullText, go, hint, hooks, here, list, look, lookAll, main,
  named, p, scan, section, short, spans, still, sure, table, talk, tell, tick, unitOf, wrong, flat } from "./workbench_base.js";
import { leaveDraft, openDraft, planWords } from "./workbench_draft.js";
import { cash, fitView, goesOut, guardForm, guardTotal, guardWords, nano, sound } from "./workbench_money.js";
import { algorithmFold, costCell, exampleFold, heldForm, keyGate, lackWords, modelList, planFields, sendsList, sendsOn, slowPicker, stepsTable } from "./workbench_open.js";
import { acrossMarks, looseSeams, sampleBlock, segmentText } from "./workbench_trial.js";
import { adoptField } from "./workbench_work.js";

/* 单子的块：书的事实没变就原样留着，读者正填的不动 */
let sheet = { node: null, mark: "" };
export const leaveDeal = () => { sheet = { node: null, mark: "" }; leaveDraft(); };
export const dealBlocks = (b) => {
  const mark = `${b.sheet}|${b.sheet_mark}`;
  if (sheet.mark !== mark) {
    const turn = at.turn, box = section("sheet", "", p("正在读取报价……", { class: "soft" }));
    box.dataset.book = b.name;
    sheet = { node: box, mark };
    (b.sheet === "first" ? heldForm(b) : b.sheet === "start" ? trialAndDeal(b) : quoteSheet(b)).then((kids) => { if (still(turn) && sheet.node === box) box.replaceChildren(...flat(kids)); })
      .catch((e) => { if (still(turn)) { box.replaceChildren(p(e.message, { class: "bad" }), acts(button("重试", () => { leaveDeal(); hooks.redraw(); }))); if (e.otherBook || e.closed) fail(e); } });
  }
  return sheet.node;
};
export const capField = (offer, asked) => {
  const unit = unitOf(offer), was = capText(offer.cap_micros / offer.per, unit), box = el("input", { type: "text", inputmode: unit === "Token" ? "text" : "decimal", value: was, "data-k": "sheet-cap" });
  return { box, value: () => (box.value.trim() === was && !asked.cap ? "" : capRead(box.value, unit)),
    row: field(`累计上限改为（${unit === "Token" ? "Token，可写 1000000、800K、1.5M、80万" : "模拟单位"}，确认以后生效）`, box) };
};
const span = ([low, high], unit) => { if (low === high) return amtText(low, unit); const [a, z] = [Math.min(low, high), Math.max(low, high)]; return unit === "Token" ? `${short(a)}–${short(z).replace(short(a).startsWith("约") ? /^约/ : "", "")} Token` : `${amtText(a, unit)}–${amtText(z, unit)}`; };
/* 改过以后，先前算的数当场作废：重算回来以前写“计算中”，没算成的写“未知”；照旧数说的话和建议先收起，重算好整块重摆 */
const spoil = (box, failed) => {
  for (const x of box.querySelectorAll("dd, .threesums b, .exact > div > span + span")) x.textContent = failed ? "未知" : "计算中";
  for (const x of box.querySelectorAll("button")) x.disabled = true;
  for (const x of box.children) if (!x.matches("dl, .threesums") && !x.querySelector(".exact")) x.hidden = true;
};
const spoilCosts = (costs, failed) => { for (const x of costs) x.textContent = failed ? "未知" : "计算中"; };
/* 写在上限格下面的错；交回错话，写对了是空的 */
const capWrong = (box, unit) => { const said = box.value.trim() ? capCheck(box.value, unit).error || "" : ""; wrong(box, said); return said; };
/* 这一段占整本的多大一截：只照后台交回的 Token 估，缺一样就是未知 */
const likely = (c) => c?.likely ?? (Number.isFinite(c?.low) && Number.isFinite(c?.high) ? (c.low + c.high) / 2 : NaN);
const shareWords = (cost, spent, whole) => {
  const all = spent + likely(whole), part = (n) => { const x = Math.round((n / all) * 100); return x < 1 && n > 0 ? "不到 1%" : `约 ${x}%`; };
  return Number.isFinite(all) && all > 0 && Number.isFinite(likely(cost)) ? `${part(likely(cost))}（照 Token 估算；此前已用和预留${part(spent)}）` : "未知";
};
/* 发送确认里的几样，照后台的单子写；没填费率的写明费用未知和缺什么 */
const costSaid = (c, real) => (!real ? "模拟，不产生费用" : !c?.money ? "未知" : c.money.complete ? `${c.money.words}。按所填费率估算，实际扣费以服务商账单为准` : `费用未知：${named(c.money.words)}`);
const countSaid = (steps) => { const sum = (i) => steps.reduce((n, x) => n + x.count[i], 0); return steps?.length ? `约 ${sum(0) === sum(1) ? sum(0) : `${Math.min(sum(0), sum(1))}–${Math.max(sum(0), sum(1))}`} 次，办完以前无法确定` : "未知"; };
const toSaid = (sends, b) => (sends?.length ? sends.map((x) => `${x.label ? `${x.label}（${x.host}）` : x.host}${x.models?.length ? `，模型 ${x.models.join("、")}` : ""}`).join("；") : b.real ? `连接 ${b.connector}，模型 ${b.model}` : "模拟服务，不向外发送");
const holdSaid = (cap, unit) => `每项发送前先预留，合计不超过 ${amtText(Math.max(0, cap.will_be - cap.spent), unit)}，累计上限 ${amtText(cap.will_be, unit)}`;
const cacheSaid = (x) => (!x.cache ? null : ["缓存", x.cache.on ? "使用" : "不使用"]);
const unpriced = (c) => (c?.money && !c.money.complete ? p(`费用未知：${named(c.money.words)}。确认以后仍会产生费用，只受 Token 上限限制。`, { class: "bad" }) : null);
const capExact = (key, x, c, unit) => (unit === "Token" ? exactFold([["预计再用，低", x.cost.low], ["预计再用，高", x.cost.high], ["已用和预留", c.spent], ["已批准上限", c.granted], ["累计上限", c.will_be]], key) : null);
/* 改了就等一小会儿再问，后问的那一次说了算 */
const asker = (fetching, lay, waiting) => {
  let count = 0, timer = 0;
  return () => {
    const mine = count += 1, turn = at.turn;
    waiting("");
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!still(turn)) return;  // 已经切走了：手上没有这本书，不拿空的去问
      try { const got = await fetching(); if (still(turn) && mine === count) lay(got); }
      catch (e) { if (still(turn) && mine === count) waiting(e.message); if (e.closed || e.otherBook) fail(e); }
    }, 300);
  };
};
const bookOf = (b) => `《${b.title}》（书号尾 ${String(b.book_id).slice(-6)}）`;
const spanCost = (c) => (c ? `${c.words || ""}${c.money?.complete ? `，${c.money.words}` : ""}` : "");
const box_ = (k, name, x) => ({ k, name, raw: () => x.value, put: (v) => { x.value = v ?? ""; } });
const tick_ = (k, name, x, say) => ({ k, name, raw: () => x.checked, put: (v) => { x.checked = Boolean(v); }, say });
const moneyToo = (x) => (x?.money?.complete ? `${x.money.words}，` : "");  // 填了价的，钱在前、Token 跟着
const listen = (inputs, changed) => { for (const x of inputs.filter(Boolean)) for (const e of ["input", "carried"]) x.addEventListener(e, changed); };

/* --- 各道工序用哪个模型、用不用缓存：首次付费前、看完试读、正式报价三处共用。
   只摆后台现算的建议和估计，不替读者改选；读者点了，由挂它的页面写进派单重算 --- */
/* 重摆一格里的东西：展开的折叠照旧展开，焦点留在原来那一处 */
export const renew = (box, ...kids) => {
  const on = box.contains(document.activeElement) ? document.activeElement.dataset.k : "", open = new Set(Array.from(box.querySelectorAll("details[open]"), (x) => x.dataset.k));
  box.replaceChildren(...flat(kids));
  for (const x of box.querySelectorAll("[data-k]")) { if (open.has(x.dataset.k)) x.open = true; if (on && x.dataset.k === on) x.focus({ preventScroll: true }); }
};
const TRIAL_STEPS = ["scout", "seam_observe", "transcribe", "proofread", "reading_review"];  // 首次付费只办到试读，先摆这几道
const pagesSaid = (numbers) => `第 ${spans(numbers).replace(/,/g, "、")} 页`;
const between_ = (low, high, sign) => (low === high ? cash(low, sign) : `${cash(low, sign)}–${cash(high, sign)}`);
const bare = (text) => text.replace(/^-/, "");
const lackSaid = (name, cost) => (cost?.lacking?.length ? `${name}缺少${cost.lacking.join("、")}费率` : "");
/* 换过去比现在多花、少花多少；比不出的说为什么，不当成零 */
const gapSaid = (against, now, then) => {
  if (!against || nano(against.low) === null || nano(against.high) === null)
    return `无法比较：${[lackSaid("建议的模型", then), lackSaid("当前选择", now)].filter(Boolean).join("；") || (now?.currency && then?.currency && now.currency !== then.currency ? `币种不同（${now.currency} 和 ${then.currency}）` : "没有足够的费用资料")}`;
  const [a, z] = [against.low, against.high].sort((x, y) => (nano(x) < nano(y) ? -1 : nano(x) > nano(y) ? 1 : 0)), sign = against.currency;
  if (nano(a) === 0n && nano(z) === 0n) return "费用相同";
  if (nano(z) <= 0n) return `约少 ${between_(bare(z), bare(a), sign)}`;
  return nano(a) >= 0n ? `约多 ${between_(a, z, sign)}` : `少 ${cash(bare(a), sign)} 到多 ${cash(z, sign)}`;
};
const ownCost = (cost) => (cost && nano(cost.low) !== null && nano(cost.high) !== null ? `约 ${between_(cost.low, cost.high, cost.currency)}` : `费用未知${cost?.lacking?.length ? `，缺少${cost.lacking.join("、")}费率` : ""}`);
/* offer.advice 空着交回空。models 是 modelList(got) 那种；pick(工序名, 型号引用) 由挂它的页面写进派单 */
export const advicePanel = (offer, { models = [], pick, key = "advice" }) => {
  const a = offer?.advice;
  if (!a?.rows) return null;
  const changed = new Map((a.changed || []).map((x) => [x.process, x])), hard = a.traits?.groups?.["难"] || [], unsure = a.traits?.groups?.["说不准"] || [];
  const nameOf = (ref) => { const m = models.find((x) => x.ref === ref); return m ? `${m.conn.label}：${m.name}` : named(ref); };
  const other = (r) => (r.alternatives || []).find((x) => x.model === r.suggest);
  const chooser = (r) => {
    const fits = models.filter((m) => !r.images || m.sees_images !== false), out = new Map((r.ruled_out || []).map((x) => [x.model, x.why]));
    const rows = fits.map((m) => [m.ref, `${nameOf(m.ref)}${out.has(m.ref) ? `（可能不能用：${out.get(m.ref)}）` : ""}`, { selected: m.ref === r.current }]);
    if (!fits.some((m) => m.ref === r.current)) rows.unshift([r.current, `${named(r.current)}${models.some((m) => m.ref === r.current) ? "（不能看图）" : ""}`, { selected: true }]);
    return choose(rows, { "aria-label": `${r.label}使用的模型`, "data-k": `${key}-${r.process}`, onchange: (e) => pick(r.process, e.currentTarget.value) });
  };
  const moves = (r) => { const to = other(r); return to && to.host !== r.host ? `${r.sends || "内容"}将改发给 ${to.host}` : ""; };
  const suggestion = (r) => !r.suggest ? [r.advice === "blocked" ? "现有的模型都不能用于这一道" : r.confidence === "高" ? "保持当前选择" : "资料不足，保持当前选择"]
    : [`${nameOf(r.suggest)} `, button("采用", (me) => { const box = me.closest("tr").querySelector("select"); if (Array.from(box.options).some((o) => o.value === r.suggest)) box.value = r.suggest; pick(r.process, r.suggest); }, { class: "small", "data-k": `${key}-take-${r.process}`, "aria-label": `${r.label}采用${nameOf(r.suggest)}` })];
  const before = (r) => { const was = changed.get(r.process)?.before; return was ? hint(`试读前的建议：${was.suggest ? nameOf(was.suggest) : was.advice === "blocked" ? "没有可用的模型" : "保持当前选择"}，把握${was.confidence || "未知"}`) : null; };
  const doubts = (r) => { const to = r.suggest ? other(r) : null, risk = to?.risk || []; return [`把握${r.confidence || "未知"}`, to?.evidence && !risk.some((w) => w.startsWith(to.evidence)) ? to.evidence : "", ...risk].filter(Boolean).join("；"); };
  const more = (r) => { const rest = (r.alternatives || []).filter((x) => x.model !== r.suggest), out = r.ruled_out || []; return rest.length + out.length ? fold(`${key}-more-${r.process}`, `其他模型 ${rest.length + out.length} 个`, list([...rest.map((x) => `${nameOf(x.model)}：${x.evidence}；${gapSaid(x.against, r.cost, x.cost)}${x.host !== r.host ? `；${r.sends || "内容"}会改发给 ${x.host}` : ""}`), ...out.map((x) => `${nameOf(x.model)}：不能用，${x.why}`)])) : null; };
  const basis = (r) => [r.advice === "blocked" || (r.suggest && r.words) ? p(named(r.words)) : null, (r.basis || []).join("；"), more(r)];
  const cost = (r) => (r.in_sheet === false ? "这张报价还用不到这一道，没有费用" : r.suggest ? gapSaid(other(r)?.against, r.cost, other(r)?.cost) : `不换。这一道${ownCost(r.cost)}`);
  const plainRow = (r) => [r.label, chooser(r), [suggestion(r), moves(r) ? p(moves(r), { class: "bad" }) : null], basis(r), doubts(r), cost(r)];
  const HEADS = ["工序", "当前选择", "建议", "依据与限制", "不确定之处", "费用差"];
  const trialled = a.traits?.trial !== null && a.traits?.trial !== undefined, inSheet = a.rows.filter((r) => r.in_sheet !== false);
  const moved = a.rows.filter((r) => changed.has(r.process)), first = offer.kind === "opening" ? inSheet.filter((r) => TRIAL_STEPS.includes(r.process) || (r.process === "translate" && offer.try_translate?.on) || r.advice !== "keep") : a.rows.filter((r) => r.advice !== "keep");
  const shown = first.filter((r) => !changed.has(r.process)), rest = a.rows.filter((r) => !changed.has(r.process) && !shown.includes(r));
  return el("div", { class: "advise", "data-k": `${key}-panel` }, el("h4", {}, moved.length ? `试读后，${moved.length} 道工序的建议有变化` : "各道工序使用的模型"),
    p(`${trialled ? "建议只依据已有的试读结果" : "建议只依据本机已有的页面特征和模型资料"}，没有为此发送内容。不点“采用”就保持原来的选择。`),
    hard.length ? p(`难页：${pagesSaid(hard)}。`) : null, unsure.length ? p(`难度不确定的页：${pagesSaid(unsure)}。`) : null, !hard.length && !unsure.length && a.traits?.words ? p(a.traits.words) : null,
    moved.length ? adviceTable(["工序", "当前选择", "建议改为", "试读中的新证据", "不确定之处", "剩余费用影响", "外发变化"],
      moved.map((r) => [r.label, chooser(r), [suggestion(r), before(r)], [(changed.get(r.process).why || []).join("；"), more(r)], doubts(r), cost(r), moves(r) || "接收方不变"]), "试读后建议有变化的工序") : trialled ? p("试读前后，各道工序的建议没有变化。") : null,
    shown.length ? adviceTable(HEADS, shown.map(plainRow)) : moved.length ? null : p("各道工序都建议保持当前选择。"),
    rest.length ? fold(`${key}-rest`, `其余 ${rest.length} 道工序，建议保持当前选择`, adviceTable(HEADS, rest.map(plainRow), "其余工序使用的模型")) : null,
    a.second?.words ? hint(`复看拿不准时另换的模型：${named(a.second.words)}。`) : null,
    fold(`${key}-limits`, "这些建议的局限", list([...(a.limits || []), ...(a.traits?.unknown || [])])));
};
/* 缓存：默认使用，由后台拼单子时定。now 是读者选过的 "on"、"off"，没选过是 null，不带进派单，勾没勾照后台交回的摆。数目两头都摆，都是估的 */
const savedSaid = (text, sign) => (nano(text) === null ? "费用未知" : nano(text) < 0n ? `约多花 ${cash(bare(text), sign)}` : nano(text) === 0n ? "费用不变" : `约少花 ${cash(text, sign)}`);
export const cachePick = (offer, { now = null, changed = () => {}, key = "cache" } = {}) => {
  let was = now, told = null, touched = false;
  const use = tick("使用缓存（默认使用）", { checked: now === "on", "data-k": `${key}-on` }), body = el("div", { "aria-live": "polite" }), state = el("span", { class: "state" }), node = el("div", { class: "cachebox", hidden: true }, el("h4", {}, "缓存（估计）", state), use.row, body);
  const value = () => (touched ? (use.box.checked ? "on" : "off") : was);
  const steps = (c) => (c.steps?.length ? fold(`${key}-steps`, "逐步的估计", table(["哪一步", "#几件", "全部未命中", "正常命中"], c.steps.map((s) => [s.step, cell("n", s.count?.[0] === s.count?.[1] ? String(s.count?.[0] ?? "未知") : `${s.count[0]}–${s.count[1]}`), ...(s.able ? [savedSaid(s.worst, s.currency), savedSaid(s.best, s.currency)] : [`用不上：${named(s.why)}`, ""])]))) : null);
  const lay = (x) => {
    const c = x?.cache;
    node.hidden = !c;
    if (!c) return;
    told = c.choice ?? null;
    if (!touched) use.box.checked = (was ?? told) === "on";
    use.box.disabled = !c.can && !use.box.checked;  // 用不了的点不上；先前选了的还能去掉
    state.textContent = c.on ? "这张报价会用" : "这张报价不用";
    const lost = [...new Set((c.off || []).map((o) => o.why).filter((w) => w && !["你还没有选用", "你选了不用"].includes(w)))];
    renew(body, c.can ? [(c.saving || []).length ? facts(["全部未命中", c.saving.map((s) => savedSaid(s.worst, s.currency)).join("；")], ["正常命中", c.saving.map((s) => savedSaid(s.best, s.currency)).join("；")]) : p("能省多少、可能多花多少：未知。"),
      p("两个数都是估计，以下面几条成立为前提，没有在真实服务上验过："), list(c.assume || []), hint("缓存不减少 Token 上限的占用，也没有算进上面的预计费用。")] : p(use.box.checked ? "选了也用不上，这张报价不会使用缓存。" : "现在用不了缓存。", { class: use.box.checked ? "bad" : null }),
    lost.length ? [p(c.can ? "其中这些用不上：" : "原因："), list(lost.map(named))] : null, c.can ? steps(c) : null);
  };
  for (const e of ["change", "carried"]) use.box.addEventListener(e, () => { touched = true; changed(); });
  lay(offer);
  return { node, value, lay, put: (v) => { touched = false; was = v ?? null; use.box.checked = (was ?? told) === "on"; } };
};

/* 办理方式：即时还是批处理，两样都不预先选中，没选完不能确认；也可以逐道工序选。哪一道能不能走批、为什么不能，都照后台交回的摆 */
const NOW = "即时办理", BATCH = "批处理办理";
export const waySaid = (chosen) => (!chosen ? "没有选" : chosen.length ? `${chosen.join("、")}走批处理，其余即时` : "全部即时办理");
export const wayPick = (offer, { now = null, changed = () => {}, key = "way" } = {}) => {
  let steps = [], first = now, picked = null, last = null;  // picked：工序 → "now"、"batch" 或者空；整个是空的，读者还没动过
  const state = el("span", { class: "state" }), whys = el("div", { "aria-live": "polite" }), each = el("div"), node = el("div", { class: "cachebox", hidden: true, "data-k": `${key}-panel` });
  const spread = (chosen) => (chosen ? Object.fromEntries(steps.map((s) => [s.name, chosen.includes(s.name) ? "batch" : "now"])) : null);
  const held = () => picked || spread(first), can = () => steps.filter((s) => s.can).map((s) => s.name);
  const value = () => { const x = held(); return x && steps.every((s) => x[s.name]) ? steps.map((s) => s.name).filter((n) => x[n] === "batch") : null; };
  const all = (words, more, batch) => {
    const t = tick([el("b", {}, words), `　${more}`], { type: "radio", name: `${key}-all`, value: words, "data-k": `${key}-${batch ? "batch" : "now"}` });
    for (const e of ["change", "carried"]) t.box.addEventListener(e, () => { if (t.box.checked) { picked = spread(batch ? can() : []); show(); changed(); } });
    return t;
  };
  const plain = all(NOW, "发送以后随即返回。", false), some = all(BATCH, "约半价，以所填的批处理价为准；每一轮提交以后要等待；书稿和结果会在服务商处留存。", true);
  const show = () => {
    const x = held(), got = value(), left = x ? steps.filter((s) => !x[s.name]).length : steps.length;
    plain.box.checked = Boolean(got && !got.length);
    some.box.checked = Boolean(got?.length && got.length === can().length);
    some.box.disabled = !can().length;
    state.textContent = got ? waySaid(got) : x ? `还有 ${left} 道工序没有选` : "还没有选";
    for (const s of steps) { const box = $(`[data-k="${key}-${s.name}"]`, each); if (box) box.value = x?.[s.name] || ""; }
  };
  const lay = (x) => {
    const b = x?.batch;
    node.hidden = !b;
    if (!b) return;
    last = b;
    steps = b.steps;
    if (!picked) first = b.chosen ?? null;
    const not = new Map();
    for (const s of steps) if (!s.can) not.set(s.why, [...(not.get(s.why) || []), s.name]);
    whys.replaceChildren(...flat([[...not].map(([why, names]) => p(`${names.join("、")}不能走批处理：${named(why)}。`, { class: "hint" })),
      not.size ? acts(button("前往模型服务", () => go("connect", null, null, "", { back: at.name }), { class: "quiet", "data-k": `${key}-connect` })) : null]));
    renew(each, table(["工序", "办理方式", "模型"], steps.map((s) => [s.name, choose([...(held()?.[s.name] ? [] : [["", "请选择"]]), ["now", NOW], ...(s.can || held()?.[s.name] === "batch" ? [["batch", s.can ? BATCH : `${BATCH}（不可用）`]] : [])],
      { "aria-label": `${s.name}的办理方式`, "data-k": `${key}-${s.name}`, onchange: (e) => { picked = { ...(held() || {}), [s.name]: e.currentTarget.value }; show(); changed(); } }), named(s.model)])));
    show();
  };
  node.append(el("h4", {}, "办理方式", state), plain.row, some.row, whys, fold(`${key}-each`, "逐道工序选办理方式", each, hint("识书、通书、定名、复看、通读等工序一律即时办理。")));
  lay(offer);
  return { node, value, lay, put: (v) => { first = v ?? null; picked = v ? spread(v) : null; if (last) lay({ batch: { ...last, chosen: v ?? last.chosen } }); } };
};
/* 选了批处理的单子要说清的几句，照后台写的摆 */
export const batchTold = (x) => (x?.batch?.outlook ? el("div", { class: "tellme" }, p(el("b", {}, "走批处理的工序")), list(x.batch.outlook.words)) : null);

/* --- 离线样书的单子，只有“办到定名”一条路 --- */
const plainCost = (est, per) => ({ low: est["预计"] / per, high: est["最高"] / per, words: "" });
const sampleDeal = (o) => {
  const per = o.per, spent = o.spent / per, cap = { granted: o.granted_cap / per, asked: null, suggest: null, spent, will_be: o.cap_micros / per }, cost = plainCost(o.estimate, per);
  return { kind: "deal", can_sign: true, why_not: [], title: { source: o.title, author: o.author, chinese: o.reader_title, opinion: o.title_opinion }, hard: { troubles: o.troubles, notes: o.notes, examples: [], unknown: [] },
    pages: o.numbers.pages, chosen: null, options: null, parts: [], granted: cap.granted, spent, plan: null, models: o.models, model: o.model, second: o.second_model, sends_to: [], model_advice: o.model_advice, history: [], money_notes: [o.price_note].filter(Boolean),
    stops: { "定名": { token: o.token, cost, steps: [], split: null, cap, expected_total: [spent + cost.low, spent + cost.high], bound: null, warn: cap.will_be < spent + cost.low ? ["上限低于预计用量，可能中途停下"] : [], words: "", will_stop: ["上限不够发送下一件", "定名完成，给出正式报价"] } } };
};
const sampleQuote = (o) => {
  const per = o.per, spent = o.spent / per, cost = plainCost(o.estimate, per), row = (x) => ({ on: x.on, low: x["预计"] / per, high: x["最高"] / per });
  return { ...o, kind: "quote", spent, cost, steps: [], split: null, estimate_words: [], expected_total: [spent + cost.low, spent + cost.high], cap: { granted: o.granted_cap / per, asked: null, suggest: null, spent, will_be: o.cap_micros / per },
    held: { "没抄出来": o.pending, "没对校": o.unproofread, "没对校的页界": o.unchecked_boundaries, "还没着落": o.open_questions }, ways: o.pending.length ? [{ gaps: null, words: "照实标缺：带着已列的缺口办，成品里写明缺哪几页" }, { gaps: "重读", words: "只重读这些页并补定名，完成后重新报价，确认以后才开译" }] : [],
    chosen: { notes: o.options["AI 注"].on, guide: o.options["导读"].on, keep_missing: o.options["缺口照做"].on }, options: { notes: row(o.options["AI 注"]), guide: row(o.options["导读"]) }, lock_conflicts: [], sends_to: [], plan: null, history: [], money_notes: [o.price_note].filter(Boolean), through: null };
};

/* --- 看试读：原页、照录并排；试译过的，中文放在最前 --- */
const noted = (notes) => (notes.length ? el("ul", { class: "lists" }, notes.map((n) => el("li", {}, n.text, el("span", { class: "tag" }, `　依据：第 ${n.pages.map((x) => String(x).replace(/^p/, "")).join("、")} 页`)))) : p("没有发现特别难的。"));
/* 程序自己记的疑问带着内部叫法和页号，换成读者的话 */
const readable = (t) => t.replace(/(?<![A-Za-z0-9_])p(\d+)(?![A-Za-z0-9_])/g, "原书第 $1 页");
const found = (rows_) => rows_.map((x) => hint(`${x.from === "seam_unjoined" ? "两页接不上" : x.from}：${readable(x.issue)} → ${readable(x.result)}`));
const pageView = (t) => {
  const segment = (s) => el("div", { class: "read" }, el("b", {}, s.role + (s.note_no ? ` ${s.note_no}` : "")), segmentText(t, s), acrossMarks(t, s));
  return el("div", { class: "pair", id: `try-${t.no}` }, el("div", {}, el("h4", {}, `原书第 ${t.no} 页`), scan(t.no)),
    el("div", {}, el("h4", {}, "照录"), hint([t.why.join("、"), t.kind, `对校：${t.proofread}`, t.read_by ? `由 ${named(t.read_by)} 照录` : ""].filter(Boolean).join("；")),
      t.segments.map(segment), looseSeams(t), t.skipped.length ? hint(`略过（页眉、页码一类）：${t.skipped.join("；")}`) : null,
      t.found.length ? fold(`found-${t.no}`, `接缝、疑字和未核对的 ${t.found.length} 处`, found(t.found)) : null));
};

/* --- 历次估的数和报价存证：重算以后旧的都在 --- */
const recordView = (x) => [facts(["时间", x.at ? new Date(x.at * 1000).toLocaleString("zh-CN") : ""], ["书名", x.book_title.text], ["底本范围", `第 ${spans(x.numbers)} 页`], ["翻译范围", x.parts.filter((y) => y.translate).map((y) => y.name).join("、")],
  ["选项", `AI 注${x.chosen.notes ? "要" : "不要"}，导读${x.chosen.guide ? "要" : "不要"}`], ["接收方", x.sends_to.map((s) => `${s.host}（${s.models.join("、")}）`).join("、")], ["后续预计", costCell(x.cost)], ["预计累计", span(x.expected_total, "Token")]),
  x.through?.why?.length ? [el("b", {}, "当时停下的原因"), list(x.through.why)] : null, x.toc.length ? fold("rec-toc", `当时的中文目录（${x.toc.length} 条）`, list(x.toc.map((t) => `${t.source} → ${t.text}`))) : null,
  x.names.length ? fold("rec-names", `当时的译名（${x.names.length} 条）`, list(x.names.map((n) => `${n.source} → ${n.translation}`))) : null];
export const historyFold = (rows) => {
  if (!rows?.length) return null;
  const spot = el("div");
  return fold("offers", `历次报价（${rows.length} 张）`, table(["报价", "后续预计", "#当时已用和预留", ""], rows.map((x) => [x.what, span([x.low, x.high], "Token"), cell("n", fullText(x.spent, "Token")),
    x.version === undefined ? "" : button("查看", async () => { spot.replaceChildren(el("div", { class: "inset" }, ...flat(recordView(await look("deal", { version: x.version }))))); }, { class: "small" })])), spot);
};

/* --- 第二次点头：上面这本书要怎样办，下面两张去处 --- */
const TO = { "成书": ["办到成书", "同意按这张报价办到成书", "读完全书并定名，符合下面的条件就继续翻译、校对、通读，再补所选的注和导读。正文完成以后就能先读。", "确认并翻译整书"],
  "定名": ["只办到定名", "只办到定名，开译前给我看", "读完全书并定名以后停下，给出正式报价。开译要再次确认。", "确认并办到定名"] };
const stopCard = (stop, first, unit, i, sign, blocked) => {
  const [name, words_, does] = TO[stop], box = el("input", { type: "text", "data-k": i ? "sheet-cap-2" : "sheet-cap", "aria-label": `${name}：累计上限改为`, placeholder: `不填就保持 ${fullText(first.cap.granted, unit)}` });
  const numbers = el("div", { "aria-live": "polite" });
  let now = null, fine = false, mine = "";
  const why = p("", { class: "bad", "aria-live": "polite" }), gate = () => { const w = (fine ? "" : mine || "选择已改变，正在重新计算。计算完成前不能确认。") || blocked(); yes.disabled = !fine || Boolean(w); why.textContent = w; };
  const yes = button(words_, (me) => sign(stop, now, me), { class: i ? "second" : "go", disabled: true, "data-k": i ? "sign-names" : "sign" });
  for (const e of ["input", "carried"]) box.addEventListener(e, () => capWrong(box, unit));
  const lay = (x, can, shared = [], whole = null) => {
    now = x;
    const c = x.cap, top = c.will_be;
    renew(numbers, facts(["预计再用", costCell(x.cost, unit)], ["占整本", shareWords(x.cost, c.spent, whole || (stop === "成书" ? x.cost : null))], ["已批准上限", amtText(c.granted, unit)], ["累计到", span(x.expected_total, unit)], ["累计上限改为", el("b", {}, amtText(top, unit))], unit === "Token" ? ["金额保护", guardWords(x.money)] : null, guardTotal(x.money),
      x.bound ? ["预计累计界", `${amtText(x.bound, unit)}。读完重算超过它就停下`] : null), unpriced(x.cost), x.warn.map((w) => p(`${w}。`, { class: "bad" })), top <= c.spent ? p("上限低于已用和预留，不能发送。", { class: "bad" }) : null,
      adoptField(c.suggest && c.suggest !== top ? c.suggest : null, unit, box, "按已用、预留和这一段的预计，留有余量"), batchTold(x), capExact(`exact-${i ? "names" : "book"}`, x, c, unit));
    const own = (x.why_not || []).filter((w) => !shared.includes(w));  // 只归这一个停点的原因
    if (own.length) numbers.append(...own.map((w) => p(`${named(w)}。`, { class: "bad" })));
    fine = can && x.can_sign !== false && !own.length && top > c.spent;
    mine = own.length ? `${own[0]}。` : shared.length ? `${shared[0]}。` : top <= c.spent ? "上限低于已用和预留，不能发送。" : "现在还不能确认，原因见上面。";
    gate();
  };
  const conditions = first.will_stop.filter((w) => w.startsWith("不符合：")).map((w) => w.slice(4)), plain = first.will_stop.filter((w) => !w.startsWith("不符合："));
  return { box, gate, lay, wait: (failed = "") => { fine = false; now = null; mine = failed ? `${failed}先前的报价作废。` : ""; spoil(numbers, failed); gate(); }, node: el("div", { class: i ? "to" : "to first" }, el("h4", {}, name, i || unit !== "Token" ? null : el("span", { class: "chip" }, "推荐")), p(does),
    i ? null : p("确认以后，条件都符合就一直办到成书，定名以后不再停下确认。想在开译前再看一次，选“只办到定名”。", { class: "warnline" }), numbers, field("累计上限改为", box, "到上限就停下，不会超出。"),
    el("div", {}, el("b", {}, "遇到这些情况会停下"), list([...plain, ...(conditions.length ? ["读完全书重算以后，有一条和确认时不同"] : [])]), conditions.length ? fold(`stops-${stop}`, "核对的条件", list(conditions)) : null), acts(yes), why) };
};
/* 选型、缓存和办理方式写进这一张的派单：没动过就不带，照书里现在的 */
const planPicker = (got, first, key, changed) => {
  if (!first.plan) return null;
  let asked = null;
  const cache = cachePick(first, { now: first.cache?.choice ?? null, key: `${key}-cache`, changed: () => take() }), advice = el("div", { "aria-live": "polite" }), fields = planFields(got, first.plan, () => take());
  const way = wayPick(first, { now: first.batch?.chosen ?? null, key: `${key}-way`, changed: () => take() });
  const take = (more) => { asked = { ...fields.value(), ...more, ...(cache.value() ? { cache: cache.value() } : {}), ...(way.value() ? { "批处理": way.value() } : {}) }; changed(); };
  const pick = (name, ref) => { const now = fields.value(), processes = { ...now.processes, [name]: ref }; fields.put({ ...now, processes }); take({ processes }); };
  return { rows: fields.rows, cache, advice, way, asked: () => asked,
    lay: (x) => { cache.lay(x); way.lay(x); renew(advice, advicePanel(x, { models: modelList(got), pick, key: `${key}-advice` })); },
    field: { k: "plan", name: "服务和模型", on: () => asked !== null, raw: () => asked, put: (v) => { asked = v ?? null; fields.put(v ?? first.plan); cache.put(v ? v.cache ?? null : first.cache?.choice ?? null); way.put(v ? v["批处理"] ?? null : first.batch?.chosen ?? null); } } };
};
const trialAndDeal = async (b) => {
  const token = unitOf(b) === "Token";
  const fits = (more) => look("fit", more).then(fitView, (e) => ({ stop: true, nodes: [p(e.message, { class: "bad" })] }));
  const draft = await openDraft("deal", here(), `${bookOf(b)}试读以后的报价`);
  const [view, got_, got, room] = token ? await Promise.all([look("trial"), look("deal"), lookAll("connections"), fits({})])
    : await talk("/sheet", here()).then((o) => [{ pages: o.trial, notes: o.trial_notes, translation: null, offer: null }, sampleDeal(o), null, null]);
  const checked = sound("deal", got_), first = checked.x;
  if (!Object.keys(first.stops).length) return [el("h3", {}, "这张报价读不出来"), checked.words.map((w) => p(w, { class: "bad" })), acts(button("重试", () => hooks.reload()))];
  const unit = unitOf(b), t = first.title;
  const pages = el("input", { type: "text", value: spans(first.pages), "data-k": "deal-pages" }), title = el("input", { type: "text", maxlength: 200, value: t.chinese || "", placeholder: `空着就由定名时拟定${t.source ? `；原书名 ${t.source}` : ""}`, "data-k": "deal-title" });
  const front = choose([["", "仅留原页和中文题名"], ["1", "也译成中文"]], { "data-k": "deal-front" }), gaps = choose([["1", "照实标出，不再询问"], ["", "交书前问我", { selected: first.chosen?.keep_missing === false }]], { "data-k": "deal-gaps" });
  const notes = tick(el("b", {}, "AI 注"), { checked: first.chosen?.notes, "data-k": "deal-notes" }), guide = tick(el("b", {}, "导读"), { checked: first.chosen?.guide, "data-k": "deal-guide" });
  const plan = planPicker(got, first, "deal", () => changed()), planAsked = () => plan?.asked() || null;
  const model = first.models ? choose(first.models.map((m) => [m, m, { selected: m === first.model }])) : null, second = first.models ? choose([["不用", "不换"], ...first.models.filter((m) => m !== first.model).map((m) => [m, m, { selected: m === first.second }])]) : null;
  const slow = b.real ? null : slowPicker(), more = { notes: el("span", { class: "cost" }), guide: el("span", { class: "cost" }) }, parts = el("div", { "aria-live": "polite" }), sends = el("div", { class: "sends" });
  const stops = token ? ["成书", "定名"] : ["定名"];
  const shared = () => (token ? { pages: pages.value, title: title.value, notes: notes.box.checked, guide: guide.box.checked, keep_missing: gaps.value === "1", front_matter: front.value === "1", ...(planAsked() ? { plan: planAsked() } : {}),
    caps: Object.fromEntries(stops.map((s, i) => [s, cards[i].box.value.trim() ? capRead(cards[i].box.value, unit) : ""])), ...guard.ask() }
    : { pages: pages.value, cap: capRead(cards[0].box.value, unit), model: model.value, second: second.value === model.value ? "不用" : second.value });
  let shown = first;
  const sign = async (stop, x, me) => {
    const names = stop === "定名", whole = token ? shown.stops["成书"].cost : null;
    const agreed = async () => await guard.agree() && askSend({ title: names ? "确认办到定名" : "确认翻译整书", count: countSaid(x.steps), yes: TO[stop][3], to: toSaid(shown.sends_to, b),
      what: token ? `原书第 ${spans(shown.pages)} 页的${(x.steps || []).some((y) => y.sends_images) ? "页图和文字" : "文字"}` : `原书第 ${pages.value.trim() || spans(first.pages)} 页，样书的模拟内容`, hold: holdSaid(x.cap, unit), cost: costSaid(x.cost, b.real),
      scope: names ? `读完全书并定名，占整本 ${shareWords(x.cost, x.cap.spent, whole)}。开译前出正式报价，另行确认` : `到成书为止，占整本 ${shareWords(x.cost, x.cap.spent, whole)}。条件都符合时定名后直接开译，中间不再停下确认；到上限或条件变化时停下`, way: x.batch ? waySaid(x.batch.chosen) : null,
      not: names ? "译文、注释和导读的请求，要等下一次确认" : null });
    const made = await draft.sign(async (more) => await agreed() && (token ? doHere("sign", { sheet: "deal", stop, token: x.token, ...shared(), ...more }, "", me) : doHere("accept_start", { token: x.token, ...shared(), slow: slow ? slow.value() : 0 }, "", me)));
    if (made) window.scrollTo(0, 0);
  };
  let odd = [], unfit = room?.stop;
  const keys = keyGate({ changed: () => gate() });
  const blocked = () => [draft.why(), guard.why(), token ? keys.why() : "", unfit ? "“能不能办完”没有算出来，算出来以前不能确认。" : ""].filter(Boolean)[0] || "";
  const cards = stops.map((stop, i) => stopCard(stop, first.stops[stop], unit, i, sign, blocked)), trouble = el("div", { "aria-live": "polite" }), able = el("div", {}, ...flat(room ? room.nodes : [])), out = el("div");
  const gate = () => { for (const c of cards) c.gate(); trouble.replaceChildren(...[...odd, blocked()].filter(Boolean).map((w) => p(w, { class: "bad" }))); };
  const lay = (given) => {
    const { x, words: ill, stop } = sound("deal", given);
    odd = [...ill, ...x.why_not.map((w) => `${w}。`)];
    if (stop) { waiting("报价有几项读不出来。"); odd = [...ill, ...x.why_not.map((w) => `${w}。`)]; gate(); return; }
    shown = x;
    guard.lay(token ? x.money : undefined);
    plan?.lay(x);
    if (token) keys.lay(planAsked() || x.plan);
    out.replaceChildren(...flat([goesOut(x.goes_out)]));
    stops.forEach((s, i) => cards[i].lay(x.stops[s], x.can_sign, x.why_not, x.stops["成书"]?.cost));
    for (const k of ["notes", "guide"]) if (x.options) more[k].replaceChildren(`预计${x.options[k].money?.complete ? `多用${x.options[k].money.words}，` : ""}${x.options[k].money?.complete ? x.options[k].words.replace(/^多用 /, "") : x.options[k].words}`);
    const book = x.stops["成书"];
    parts.replaceChildren(...flat([x.parts.length ? el("div", { class: "threesums" }, x.parts.map((r) => el("div", {}, el("span", {}, `${r.name}还需`), el("b", {}, r.tokens[1] ? `${moneyToo(r)}${span(r.tokens, unit)}` : "不办")))) : null, book ? [book.cost.money?.complete ? lackWords([book.cost]) : null, exampleFold("example-deal", [["办到成书", book.cost], ["只办到定名", x.stops["定名"].cost]])] : null]));
    sends.replaceChildren(el("h4", {}, "接收方"), x.sends_to.length ? sendsList(sendsOn(got, planAsked() || x.plan, x.sends_to)) : p(b.real ? `连接 ${b.connector}，模型 ${first.model}` : "模拟服务，不向外发送。"));
    const names = x.stops["定名"], yes = (on) => (on ? "要" : "不要");
    draft.compare([["办哪些页", token ? spans(x.pages) : pages.value], ...(token ? [["中文书名", title.value.trim() || "没有定"], ["AI 注", yes(notes.box.checked)], ["导读", yes(guide.box.checked)], ["出版事务", front.selectedOptions[0].textContent], ["有缺口的地方", gaps.selectedOptions[0].textContent], ["服务和模型", planWords(planAsked() || x.plan)], ...(x.cache ? [cacheSaid(x)] : [])] : []),
      ...(book ? [["办到成书，预计再用", spanCost(book.cost)], ["Token 上限", fullText(book.cap.will_be, unit)]] : []), ["只办到定名，预计再用", spanCost(names.cost) || span([names.cost.low, names.cost.high], unit)], ["只办到定名的上限", fullText(names.cap.will_be, unit)], ...(token ? [["金额保护", guardWords(x.money)]] : [])]);
    gate();
  };
  const waiting = (w) => { for (const c of cards) c.wait(w); spoil(parts, w); spoilCosts([more.notes, more.guide], w); sends.replaceChildren(el("h4", {}, "接收方"), p(w ? "未知" : "计算中")); if (w) odd = [w]; gate(); };
  const again = asker(async () => {
    const [x, fit] = token ? await Promise.all([look("deal", shared()), fits({ pages: pages.value, ...(planAsked() ? { plan: planAsked() } : {}) })]) : [sampleDeal(await talk("/sheet", { ...shared(), ...here() })), null];
    return { x, fit };
  }, ({ x, fit }) => { if (fit) { unfit = fit.stop; able.replaceChildren(...flat(fit.nodes)); } lay(x); }, (w) => { odd = []; waiting(w); });
  const changed = () => { draft.note(); again(); }, guard = guardForm("deal", changed);
  changed.quiet = () => gate();
  listen([pages, title, front, gaps, notes.box, guide.box, model, second, ...cards.map((c) => c.box)], changed);
  const refill = draft.bind(token ? [box_("pages", "办哪些页", pages), box_("title", "中文书名", title), tick_("notes", "AI 注", notes.box), tick_("guide", "导读", guide.box),
    { k: "front_matter", name: "出版事务也译", raw: () => front.value === "1", put: (v) => { front.value = v ? "1" : ""; } }, { k: "keep_missing", name: "缺口照实标出", raw: () => gaps.value === "1", put: (v) => { gaps.value = v ? "1" : ""; } },
    ...(plan ? [plan.field] : []),
    { k: "caps", name: "累计上限", raw: () => Object.fromEntries(stops.map((s, i) => [s, cards[i].box.value])), put: (v) => stops.forEach((s, i) => { cards[i].box.value = v?.[s] ?? ""; }) }, ...guard.fields]
    : [box_("pages", "办哪些页", pages), box_("cap", "累计上限", cards[0].box), box_("model", "型号", model), box_("second", "更强型号", second)], { changed: again, ready: gate });
  if (refill) { guard.lay(token ? first.money : undefined); again(); } else lay(got_);  // 摆回了先前填的，等照它重算的单子回来才摆数、才能签
  const book = first.stops["成书"];
  return [el("div", { class: "headline-row" }, el("h3", {}, "试读结果"), acts(view.pages.length > 1 ? view.pages.slice(0, 6).map((x) => button(`看第 ${x.no} 页`, () => $(`#try-${x.no}`).scrollIntoView({ block: "start" }), { class: "small" })) : null,
    button("前往报价", () => { const x = $(".decide", main); x.scrollIntoView({ block: "start" }); x.focus({ preventScroll: true }); }, { class: "small", "data-k": "to-decide" }),
    button("就到这里，保留已有的", async (me) => { if (await sure("停在这里？\n\n原件、照录、试译和费用记录都保留，不再发送新请求。以后要继续，点“查看继续清单”会重新给出报价。", "就到这里") && await doHere(token ? "stop_here" : "stop", {}, "已停在这里。书和费用记录都保留，没有发送新请求。", me)) go("home"); }, { "data-k": "stop-here" }))),
  token ? sampleBlock(view) : null, view.notes?.map((n) => hint(n)), view.pages.map(pageView),
  el("h3", {}, "书籍情况"), facts(["原书名", t.source || "没有看到"], ["作者", t.author || "没有看到"]), el("h4", {}, "难点"), noted(first.hard.troubles),
  first.hard.examples.length ? [el("h4", {}, "遇到的例子"), list(first.hard.examples.map((x) => `第 ${x.page} 页：${readable(x.issue)}${x.quote ? `（“${x.quote}”）` : ""} → ${readable(x.result)}`))] : null,
  first.hard.notes.length ? fold("notes-shared", "各部分共用的背景", noted(first.hard.notes)) : null, first.hard.unknown.length ? [el("h4", {}, "还不知道的"), list(first.hard.unknown)] : null,
  t.opinion ? p(`对你给的书名“${t.chinese}”有一条意见，由你决定：${t.opinion}`) : null,
  el("h3", { class: "decide", tabindex: "-1" }, "后续报价"), draft.node,
  el("div", { class: "form" }, token ? field("书名", title) : null, field("办哪些页", pages), token ? field("出版事务（版权页一类）", front) : null, token ? field("有缺口的地方", gaps, "包括没抄出来、没对校、没译成、没校完的，成品里逐处写明。") : null, model ? field("模型", model) : null, second ? field("复看拿不准时换用的模型", second) : null),
  plan ? [plan.way.node, plan.advice, plan.cache.node] : null,
  token ? el("div", { class: "opts" }, el("div", {}, notes.row, more.notes), el("div", {}, guide.row, more.guide), hint("原注始终保留。两项共用一次复审，两个“多用”不能相加。")) : null,
  first.model_advice ? hint(first.model_advice) : null, parts, sends, out, room ? el("div", {}, el("h4", {}, "能不能办完"), able) : null, plan ? fold("deal-plan", "更换服务或模型", plan.rows) : null,
  book ? stepsTable("deal-steps", book.steps) : null, algorithmFold("deal-how", book?.split, first.money_notes), historyFold(first.history), slow ? fold("slow", "演示选项", slow.row) : null, guard.node, token ? keys.node : null, trouble,
  el("div", { class: "tos" }, cards.map((c) => c.node))];
};

/* --- 名字：报价单上和开译以后的“译名”用同一块。done 是改完以后做什么 --- */
const nameRows = (got, done) => {
  const titles = got.toc || got.titles, by = (who) => cell("tag", who === "读者" ? "你定的" : "定名拟的");
  const title = el("input", { type: "text", value: got.book_title.text, maxlength: 200, "data-k": "name-title" });
  const author = el("input", { type: "text", value: got.author.text, maxlength: 200, "data-k": "name-author" });
  const toc = titles.map((t) => [t, el("input", { type: "text", value: t.text, "aria-label": `${t.source || t.text} 的译法` })]);
  /* 段首兼着的题名只有那几个字，译法记在译名里：目录里照样列出来，在译名表里改 */
  const names = got.names.map((n) => [n, el("input", { type: "text", value: n.translation, "aria-label": `${n.source} 的译法` })]);
  const more = [el("input", { type: "text", placeholder: "原名", "aria-label": "新加的原名" }), el("input", { type: "text", placeholder: "译法", "aria-label": "新加的译法" })];
  const rename = async () => {
    const ask = { action: "rename", ...here(), title: title.value.trim() !== got.book_title.text ? title.value : "", author: author.value.trim() !== got.author.text ? author.value : "",
      titles: Object.fromEntries(toc.filter(([t, x]) => t.whole !== false && x.value.trim() !== t.text).map(([t, x]) => [t.segment_id, x.value])),
      names: names.filter(([n, x]) => x.value.trim() !== n.translation).map(([n, x]) => ({ source: n.source, scope: n.scope, translation: x.value })) };
    if (more[0].value.trim()) ask.names.push({ source: more[0].value, translation: more[1].value, scope: null });
    const told = await talk("/do", ask);
    if (document.activeElement) document.activeElement.blur();
    await done(told.changed);
  };
  return [
    el("div", { class: "form" }, field(`中文书名（${got.book_title.by === "读者" ? "你定的" : "定名拟的"}）`, title), field(`作者（${got.author.by === "读者" ? "你定的" : "定名拟的"}）`, author)),
    fold("toc", `中文目录（${titles.length} 条）`, titles.length ? table(["原题名", "译法", "在哪里", "谁定的"], toc.map(([t, x]) => [
      el("span", { class: `level-${Math.min(4, (t.level || 0) + 1)}` }, t.source), t.whole === false ? [t.text, hint("和正文同在一段，在译名表里改。")] : x, cell("tag", t.page ? `第 ${t.page} 页${t.aside ? "，收在书末" : ""}` : ""), by(t.by)])) : p("这本书没有题名。")),
    fold("names", `译名表（${got.names.length} 条）`, table(["原名", "译法", "适用范围", "谁定的"], [...names.map(([n, x]) => [n.source, x, cell("tag", n.scope), by(n.by)]),
      [more[0], more[1], cell("tag", "另加一条"), ""]]), got.style ? hint(`全书文风：${got.style}`) : null),
    acts(button("存下改的名字", rename, { "data-k": "rename" }))];
};
/* 开译以后的译名表：要看了才取；出过阅读版的，这里只看 */
export const namesPanel = () => {
  const box = el("div", {}, p("正在读取……")), turn = at.turn;
  const load = async () => {
    const got = await look("names");
    if (!still(turn)) return;
    box.replaceChildren(...flat(got.may_change ? [hint("修改以后，译文里仍用旧译法的地方会在下一轮各复看一次；单独改的题名直接采用。正在办理时不能保存，请先点“停止发送”。"),
      nameRows(got, async (changed) => { tell(changed ? "已保存，标明是你定的，以后一律使用。" : "和原来的相同，没有改动。"); await load(); })]
      : [p(`${got.why_not}。`), table(["原名", "译法", "适用范围"], got.names.map((n) => [n.source, n.translation, n.scope]))]));
  };
  return section("names", "译名", el("details", { class: "fold", "data-k": "names-panel", ontoggle: (e) => { if (e.currentTarget.open) load().catch((x) => box.replaceChildren(p(x.message))); } }, el("summary", {}, "查看中文目录和译名，修改译名"), box));
};

/* --- 正式报价 --- */
/* 挂账：在哪一页、是哪一类、照这样办会少什么。出过阅读版以前只会有前两类 */
const HUNG = { "没抄出来": ["整页没有抄出来", "成品里这几页没有译文，写明缺哪几页，能看原页"], "没对校": ["抄出来了，没有核过", "可能有未发现的错字、漏行"] };
const hungTable = (held) => {
  const rows = Object.entries(HUNG).flatMap(([k, [what, loss]]) => (held[k] || []).filter((n) => k === "没抄出来" || !held["没抄出来"].includes(n)).map((n) => [button(`第 ${n} 页`, () => hooks.showPage(n), { class: "small" }), `${k}：${what}`, loss]));
  return rows.length ? table(["页", "情况", "对成品的影响"], rows, { "aria-label": "缺项" }) : null;
};
const quoteSheet = async (b) => {
  const token = unitOf(b) === "Token", unit = unitOf(b), draft = await openDraft("quote", here(), `${bookOf(b)}的正式报价`), got_ = token ? await look("deal") : sampleQuote(await talk("/sheet", here()));
  const checked = sound("quote", got_), first = checked.x;
  if (!first.cap) return [el("h3", {}, "这张报价读不出来"), checked.words.map((w) => p(w, { class: "bad" })), acts(button("重试", () => hooks.reload()))];
  const got = first.plan ? await lookAll("connections") : null;
  let now = null, asked = {}, odd = [], fine = false;
  const cap = el("input", { type: "text", "data-k": "sheet-cap", placeholder: `不填就保持 ${fullText(first.cap.granted, unit)}` });
  const plan = planPicker(got, first, "quote", () => changed()), planAsked = () => plan?.asked() || null;
  const parts_ = first.parts.map((x) => [x, tick(`${x.name}（${x.use}，第 ${spans(x.pages)} 页）${x.translate ? "" : "　不译，原文收在书末，可以查看原页"}`, { checked: x.translate, "data-k": `part-${x.first}` })]);
  /* 没抄出来的页：不选就是照实标缺，交的是空的；另选的只有重读。早先的草稿里存着“照做”的，原样交回，意思一样 */
  const REREAD = "重读", ways = first.ways.map((w) => [w.gaps || "", tick(w.words, { type: "radio", name: "gaps", value: w.gaps || "", checked: (first.gaps === REREAD) === (w.gaps === REREAD), "data-k": `gaps-${w.gaps || "标缺"}` })]);
  let marked_ = first.gaps === REREAD ? "" : first.gaps || "";
  const gapsNow = () => (ways.some(([g, x]) => g === REREAD && x.box.checked) ? REREAD : marked_);
  const opt = (k, name, words) => ({ k, words, cost: el("span", { class: "cost" }), ...tick(el("b", {}, name), { checked: first.chosen[k], "data-k": `opt-${k}` }) });
  const extra = [opt("notes", "AI 注", "给难懂的地方写注，成品里标明是 AI 写的。不选也会通读全书检查译文。"), opt("guide", "导读", "书前写一篇导读，标明是 AI 写的，可以跳过。")];
  const keep = tick("没抄出来、没对校、没译成、没校完的地方，照实标在成品里，不再询问", { checked: first.chosen.keep_missing, "data-k": "keep" });
  const collect = () => ({ ...(cap.value.trim() ? { cap: capRead(cap.value, unit) } : {}), ...(planAsked() ? { plan: planAsked() } : {}), gaps: gapsNow(),
    choices: Object.fromEntries(parts_.map(([x, t]) => [x.first, t.box.checked])), ...guard.ask(), notes: extra[0].box.checked, guide: extra[1].box.checked, keep_missing: keep.box.checked });
  const slow = b.real ? null : slowPicker(), numbers = el("div", { "aria-live": "polite" }), sends = el("div", { class: "sends" }), said = el("p", { class: "bad", "aria-live": "polite" }), trouble = el("div", { "aria-live": "polite" }), out = el("div");
  const agreed = async (x) => {
    const again_ = x.gaps === "重读", rest = parts_.filter(([, t]) => !t.box.checked).map(([y]) => y.name);
    return await guard.agree() && askSend({ title: again_ ? "确认重读这些页" : "确认开译", count: again_ ? "未知" : countSaid(x.steps), yes: again_ ? "确认并重读" : "确认并开译", to: toSaid(x.sends_to, b),
      what: again_ ? `原书第 ${spans(first.held["没抄出来"])} 页的页图和文字，以及补定名要用的文字` : `原书第 ${spans(x.numbers)} 页的${(x.steps || []).some((y) => y.sends_images) ? "页图和文字" : "文字"}`, hold: holdSaid(x.cap, unit),
      cost: again_ && b.real ? `重读这一步的费用未知；后续全部：${costSaid(x.cost, b.real)}` : costSaid(x.cost, b.real),
      scope: again_ ? "只重读没抄出来的页并补定名，办完重新报价，另行确认" : `译、校、通读和所选的注释、导读，占整本 ${shareWords(x.cost, x.spent, x.cost)}。办到成书，中间不再停下确认；到上限或条件变化时停下`, way: again_ || !x.batch ? null : waySaid(x.batch.chosen),
      not: again_ ? "开译和以后的请求，要等下一次确认" : rest.length ? `没有选译的部分：${rest.join("、")}` : null });
  };
  const yes = button("按这张报价开译", async (me) => {
    const x = now, want = asked;
    if (await draft.sign(async (more) => await agreed(x) && (token ? doHere("sign", { sheet: "quote", token: x.token, ...want, ...more }, "", me) : doHere("accept_quote", { token: x.token, ...want, slow: slow ? slow.value() : 0 }, "", me)))) window.scrollTo(0, 0);
  }, { class: "go", disabled: true, "data-k": "accept-quote" });
  const names_ = el("div", {}, ...flat(nameRows(first, async (did) => { tell(did ? "已保存，标明是你定的，以后一律使用。报价已重新计算。" : "和原来的相同，没有改动。"); await draft.settle(); leaveDeal(); at.last = ""; await hooks.refresh(true); })));
  const title = $('[data-k="name-title"]', names_), unsavedName = () => (title.value.trim() !== first.book_title.text ? `书名改动还没有保存：点“存下改的名字”，或者改回“${first.book_title.text}”。` : "");
  const keys = keyGate({ changed: () => gate() });
  const gate = () => { const why = [draft.why(), guard.why(), token ? keys.why() : "", unsavedName()].filter(Boolean)[0] || ""; yes.disabled = !fine || Boolean(why); trouble.replaceChildren(...[...odd, why].filter(Boolean).map((w) => p(w, { class: "bad" }))); };
  const lay = (given) => {
    const { x, words: ill, stop } = sound("quote", given);
    odd = [...ill, ...(x.why_not || []).map((w) => `${w}。`)];
    now = x;
    if (stop) { waiting("报价有几项读不出来。"); return; }
    guard.lay(token ? x.money : undefined);
    plan?.lay(x);
    if (token) keys.lay(planAsked() || x.plan);
    out.replaceChildren(...flat([goesOut(x.goes_out)]));
    const c = x.cap, top = c.will_be;
    renew(numbers, facts(["后续预计", costCell(x.cost, unit)], ["占整本", shareWords(x.cost, c.spent, x.cost)], ["已用和预留", amtText(c.spent, unit)], ["累计到", span(x.expected_total, unit)], ["已批准上限", amtText(c.granted, unit)], ["累计上限改为", el("b", {}, amtText(top, unit))], token ? ["金额保护", guardWords(x.money)] : null, guardTotal(x.money)),
      unpriced(x.cost), x.cost.money?.complete ? lackWords([x.cost]) : null, exampleFold("example-quote", [["后续全部", x.cost]]), x.estimate_words.map((w) => hint(`${w}。`)), adoptField(c.suggest && c.suggest !== top ? c.suggest : null, unit, cap, "按已用、预留和后续预计，留有余量"), batchTold(x), capExact("exact-quote", x, c, unit));
    for (const t of extra) t.cost.replaceChildren(x.options[t.k]?.words ? `预计${x.options[t.k].money?.complete ? `多用${x.options[t.k].money.words}，${x.options[t.k].words.replace(/^多用 /, "")}` : x.options[t.k].words}` : x.options[t.k] ? `预计多用 ${span([x.options[t.k].low, x.options[t.k].high], unit)}` : "");
    sends.replaceChildren(el("h4", {}, "接收方"), x.sends_to.length ? sendsList(sendsOn(got, planAsked() || x.plan, x.sends_to)) : p(b.real ? `连接 ${b.connector}，模型 ${b.model}` : "模拟服务，不向外发送。"));
    yes.textContent = x.gaps === "重读" ? "只重读这些页并补定名" : "按这张报价开译";
    fine = x.can_sign !== false && top > c.spent;
    said.textContent = top <= c.spent ? "上限低于已用和预留，不能发送。" : top < x.expected_total[1] ? "按较高的预计会不够用；到上限就停下，不会超出。" : "";
    const on = (k) => (extra.find((t) => t.k === k).box.checked ? "要" : "不要");
    draft.compare([["办哪些页", spans(x.numbers)], ["译哪些部分", parts_.filter(([, t]) => t.box.checked).map(([y]) => y.name).join("、") || "都不译"], ["AI 注", on("notes")], ["导读", on("guide")], ["有缺口的地方", keep.box.checked ? "照实标出，不再询问" : "交书前问我"],
      ["没抄出来的页", x.gaps || (x.ways.length ? "照实标缺" : "没有")], ["服务和模型", planWords(planAsked() || x.plan)], ...(x.cache ? [cacheSaid(x)] : []), ["后续预计", spanCost(x.cost) || span([x.cost.low, x.cost.high], unit)], ["预计累计", span(x.expected_total, unit)], ["Token 上限", fullText(top, unit)], ...(token ? [["金额保护", guardWords(x.money)]] : [])]);
    gate();
  };
  const waiting = (w) => { fine = false; now = null; spoil(numbers, w); spoilCosts(extra.map((t) => t.cost), w); sends.replaceChildren(el("h4", {}, "接收方"), p(w ? "未知" : "计算中")); said.textContent = w ? `${w}先前的数不作数。` : "选择已改变，正在重新计算。计算完成前不能确认。"; gate(); };
  const again = asker(async () => { const want = collect(), x = token ? await look("deal", want) : sampleQuote(await talk("/sheet", { ...want, ...here() })); asked = want; return x; }, lay, (w) => { odd = []; waiting(w); });
  const changed = () => { draft.note(); again(); }, guard = guardForm("quote", changed);
  changed.quiet = () => gate();
  listen([cap, ...parts_.map(([, t]) => t.box), ...ways.map(([, t]) => t.box), ...extra.map((t) => t.box), keep.box], changed);
  for (const e of ["input", "carried"]) { title.addEventListener(e, () => { draft.note(); gate(); }); cap.addEventListener(e, () => capWrong(cap, unit)); }
  const refill = draft.bind([...(plan ? [plan.field] : []), box_("title", "中文书名", title),
    { k: "choices", name: "译哪些部分", raw: () => Object.fromEntries(parts_.map(([x, t]) => [x.first, t.box.checked])), put: (v) => { for (const [x, t] of parts_) t.box.checked = v?.[x.first] ?? x.translate; }, say: (v) => parts_.filter(([x]) => v[x.first]).map(([x]) => x.name).join("、") || "都不译" },
    ...(ways.length ? [{ k: "gaps", name: "没抄出来的页怎样处理", raw: gapsNow, put: (v) => { if (v !== REREAD) marked_ = v || ""; for (const [g, x] of ways) x.box.checked = (g === REREAD) === (v === REREAD); } }] : []),
    ...extra.map((t) => tick_(t.k, t.k === "notes" ? "AI 注" : "导读", t.box)), tick_("keep_missing", "缺口照实标出", keep.box), box_("cap", "累计上限", cap), ...guard.fields], { changed: again, ready: gate });
  if (refill) guard.lay(token ? first.money : undefined); else lay(got_);
  /* 先前签的是办到成书的，头一张只为说明为什么停下；要签的照格子里这几样重问一次，码和要交的才是同一套 */
  if (refill || first.through) again();
  const jump = (k) => () => { const x = $(`details[data-k="${k}"]`, main); x.open = true; x.scrollIntoView({ block: "start" }); $("input", x)?.focus({ preventScroll: true }); };
  const hung = hungTable(first.held), left = [first.not_asked.length ? `没有选入范围的页：第 ${spans(first.not_asked)} 页，成品里写明。` : "",
    first.held["没对校的页界"].length ? `没对校的页界：${first.held["没对校的页界"].map(([x, y]) => `第 ${x} 页与第 ${y} 页之间`).join("、")}。` : ""].filter(Boolean), loose = first.held["还没着落"];
  return [el("h3", {}, "正式报价"), p(`全书已读完并定名，原书第 ${spans(first.numbers)} 页。这张报价会保存，确认以后才开译。`),
    first.through?.why?.length ? el("div", { class: "tellme" }, p(el("b", {}, "先前确认的是办到成书，停在这里的原因：")), list(first.through.why)) : null,
    acts(button("查看中文目录", jump("toc"), { class: "small" }), button("查看译名", jump("names"), { class: "small" }), button("改这一项", () => $('[data-k="name-title"]', main).focus(), { class: "small", "aria-label": "改书名、作者" })),
    el("h4", {}, "名字（你改过的一律使用）"), names_,
    first.lock_conflicts?.length ? [el("h4", {}, "你定的名字之间有冲突，按下面处理"), list(first.lock_conflicts.map((x) => (typeof x === "string" ? x : x.words)))] : null,
    el("h4", {}, "翻译范围"), parts_.map(([, t]) => t.row), left.length ? list(left) : null,
    loose.length ? fold("open", `原文里未解决的疑问 ${loose.length} 处`, hint("按现在的文字翻译，生成阅读版以后可以自己改。"), list(loose.map((q) => `第 ${q.pages.join("、")} 页：${q.what}（${q.why}）`))) : null,
    hung ? [el("h4", {}, "挂着没办成的"), hung, ways.map(([, t]) => t.row), ways.length ? acts(button("暂不确认", () => { tell("没有发送新请求，报价保留。"); go("home"); }, { class: "small" })) : null] : null,
    el("h4", {}, "注和导读"), el("div", { class: "opts" }, extra.map((x) => el("div", {}, x.row, x.cost, el("small", {}, x.words)))), hint("原注始终保留。两项共用一次复审，两个“多用”不能相加。"), keep.row,
    el("h3", { class: "decide", tabindex: "-1" }, "这张报价"), draft.node, plan ? [plan.way.node, plan.advice, plan.cache.node] : null, numbers, sends, out, stepsTable("quote-steps", first.steps), algorithmFold("quote-how", first.split, first.money_notes), historyFold(first.history),
    plan ? fold("replan-in-quote", "更换服务或模型", plan.rows) : null, field("累计上限改为", cap, "到上限就停下，不会超出。"), guard.node, token ? keys.node : null, said, trouble, slow ? slow.row : null, acts(yes)];
};
