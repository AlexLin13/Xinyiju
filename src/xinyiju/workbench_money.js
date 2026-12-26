/* 费用估算、停在哪里、金额保护，和后台交来的形状对不对。
   钱数全是后台算好的十进制字符串，这里只管怎么写；不知道的写未知，不写成零；几种币各说各的，不相加。 */
import { acts, amtText, at, button, cell, costTable, doHere, el, exactFold, facts, field, fixList, fold, go, hint, hooks, list, look, main, named, p, panel, section, still, sure, table, tell, tick, unitOf, whole, wrong } from "./workbench_base.js";

/* --- 钱怎么写 --- */
const NANO = 10n ** 9n;
/* 十进制字符串折成纳元，负的照样认；不是数的交回空 */
export const nano = (text) => { const m = typeof text === "string" && text.match(/^(-?)(\d{1,12})(?:\.(\d{1,9}))?$/), n = m && BigInt(m[2]) * NANO + BigInt((m[3] || "").padEnd(9, "0")); return m ? (m[1] ? -n : n) : null; };
const SIGNS = { USD: "$", CNY: "¥", EUR: "€", GBP: "£" };
const worded = (digits, sign) => (SIGNS[sign] ? `${SIGNS[sign]}${digits}` : `${digits} ${sign || ""}`.trim());
/* 平常看到分；不足一分的不写成零，连细数一起写 */
export const cash = (text, sign) => {
  const n = nano(text);
  if (n === null) return "未知";
  if (n === 0n) return worded("0", sign);
  if (n < 0n) return `负 ${cash(text.slice(1), sign)}`;
  if (n < NANO / 100n) return `不到 ${worded("0.01", sign)}（${worded(text, sign)}）`;
  const cents = (n + NANO / 200n) / (NANO / 100n);
  return worded(`${(cents / 100n).toLocaleString("en-US")}.${String(cents % 100n).padStart(2, "0")}`, sign);
};
/* 还能用多少：已经过头的说过了多少 */
const room = (text, sign) => (nano(text) < 0n ? `没有了，已经超出 ${cash(text.slice(1), sign)}` : cash(text, sign));
const reach = (both, sign) => (Array.isArray(both) && both.length === 2 ? both[0] === both[1] ? cash(both[0], sign) : `${cash(both[0], sign)}–${cash(both[1], sign)}` : "无法给出");

/* --- 后台交来的形状：只在这一处核一遍。认不得的明说读不出来；关键的缺了，不许签 --- */
const isText = (x) => typeof x === "string", isObject = (x) => Boolean(x) && typeof x === "object" && !Array.isArray(x);
const texts = (x) => Array.isArray(x) && x.every((w) => isText(w) && w.trim());
const worded_ = (x) => isObject(x) && isText(x.words) && Boolean(x.words.trim());
const pagesList = (x) => Array.isArray(x) && x.every(Number.isInteger);
const HELD = { "没抄出来": pagesList, "没对校": pagesList, "没对校的页界": (x) => Array.isArray(x) && x.every((y) => pagesList(y) && y.length === 2), "还没着落": (x) => Array.isArray(x) && x.every((y) => isObject(y) && Array.isArray(y.pages) && isText(y.what)) };
const capShape = (x) => isObject(x) && Number.isFinite(x.granted) && Number.isFinite(x.will_be) && Number.isFinite(x.spent);
/* 名目 → [叫法, 对不对, 缺了怎么摆, 是不是关键] */
const SHAPES = {
  fit: {
    blocked: ["装不下的步", (x) => Array.isArray(x) && x.every(worded_), [], true], short_of_money: ["授权占不占得住", texts, [], true],
    space: ["盘上够不够", (x) => worded_(x) && typeof x.ok === "boolean", null, true], risky: ["书更密时的风险", texts, [], false],
    largest: ["最大的一件", (x) => isObject(x) && (!Object.keys(x).length || worded_(x)), {}, false],
    rows: ["逐步的数", (x) => Array.isArray(x) && x.every((r) => isObject(r) && isText(r.what) && isText(r.words)), [], false],
  },
  opening: { can_sign: ["能不能签", (x) => typeof x === "boolean", false, true], why_not: ["为什么不能签", texts, [], true], cap: ["累计上限", (x) => isObject(x) && Number.isFinite(x.suggest), {}, true] },
  deal: {
    can_sign: ["能不能签", (x) => typeof x === "boolean", false, true], why_not: ["为什么不能签", texts, [], true],
    stops: ["两种办法", (x) => isObject(x) && Object.values(x).length > 0 && Object.values(x).every((s) => isObject(s) && isText(s.token) && capShape(s.cap) && texts(s.warn) && texts(s.will_stop)), {}, true],
    options: ["注和导读多用多少", (x) => x === null || ["notes", "guide"].every((k) => worded_(x?.[k])), null, false],
  },
  quote: {
    held: ["挂着没办成的", (x) => isObject(x) && Object.entries(HELD).every(([k, fine]) => fine(x[k])), Object.fromEntries(Object.keys(HELD).map((k) => [k, []])), true],
    ways: ["没抄出来的页怎么办", (x) => Array.isArray(x) && x.every((w) => worded_(w) && (w.gaps === null || isText(w.gaps))), [], true],
    through: ["先前签的条件", (x) => x === null || (isObject(x) && texts(x.why)), null, true], cap: ["累计上限", capShape, null, true],
    options: ["注和导读多用多少", (x) => isObject(x) && Object.values(x).every(isObject), {}, false],
  },
};
/* 交回 {x: 换掉坏项以后能摆的, words: 要说的, stop: 关键的坏了} */
export const sound = (kind, got) => {
  const out = { ...got }, words = [];
  let stop = false;
  for (const [key, [name, fine, instead, vital]] of Object.entries(SHAPES[kind])) {
    let ok = false;
    try { ok = got !== null && got !== undefined && fine(got[key]); } catch { /* 样子不对 */ }
    if (ok) continue;
    out[key] = instead;
    stop ||= vital;
    words.push(`“${name}”这一项读不出来${vital ? "，弄清以前不能签" : ""}。`);
  }
  return { x: out, words, stop };
};
/* 能不能办完：办到哪里、最大的一件、空间、说不准的。交回 {nodes, stop} */
export const fitView = (got) => {
  const { x: f, words, stop } = sound("fit", got), money = f.short_of_money;
  return { stop, nodes: [words.map((w) => p(w, { class: "bad" })), p(isText(f.words) && f.words ? f.words : f.blocked.length ? `能办到“${f.ok_until}”，再往后有装不下的。` : "照现在知道的，每一步都装得下。", { class: f.blocked.length ? "bad" : null }),
    f.blocked.length ? [el("b", {}, "装不下的（加授权没有用）"), list(f.blocked.map((x) => x.words))] : null, f.space ? p(f.space.words, { class: f.space.ok ? "hint" : "bad" }) : null,
    f.risky.length ? [el("b", {}, "书比估的更密时，可能装不下的"), list(f.risky)] : null, money.length ? [el("b", {}, "授权占不住的（加授权就能接着办）"), list(money)] : null,
    f.largest.words ? hint(f.largest.words) : null,
    f.rows.length ? fold("fit-rows", "逐步看", table(["哪一步", "#最大一件约", "#能装", "怎样"], f.rows.map((r) => [`${r.what}${r.where ? `（${r.where}）` : ""}`, cell("n", Number.isFinite(r.need) ? whole(r.need) : ""), cell("n", Number.isFinite(r.room) ? whole(r.room) : ""), r.words]))) : null] };
};
/* 点同意以前说清会把哪几页图发出去；后台没给就不摆 */
export const goesOut = (x) => (worded_(x) ? [el("h4", {}, "会发出去的页图"), p(`${x.words}。`)] : null);

/* --- 要改价、要换模型的去处：费用和金额保护共用 --- */
/* 到模型服务，停在要填的那一格。不知道缺哪一档的停在头一个空格 */
const toRate = async (ref, lacking = []) => {
  await go("connect", null, null, "", { back: at.name || "new" });
  if (at.view !== "connect") return;  // 单子上有没存的，读者要留下
  const spot = (k) => Array.from(main.querySelectorAll("[data-k]")).find((x) => x.dataset.k === k), box = ref && spot(`rate-${ref}`);
  if (!box) return;
  box.open = true;
  const inputs = Array.from(box.querySelectorAll("input")), to = spot(`${ref}-${lacking[0]}`) || inputs.find((x) => !x.value) || inputs[0];
  box.scrollIntoView({ block: "center" });
  to?.focus({ preventScroll: true });
};
/* 这一屏上选模型的地方：单子里的，或者进度页的“更换” */
const toModel = (me) => {
  const to = main.querySelector('[data-k="plan-default"]') || main.querySelector('[data-k="replan"]');
  if (!to) { wrong(me, "现在这一页不能更换模型。先停止发送，再到“更换服务或模型”里改。"); return; }
  for (let x = to.closest("details"); x; x = x.parentElement.closest("details")) x.open = true;
  to.scrollIntoView({ block: "center" });
  to.focus({ preventScroll: true });
};
/* 一条阻碍一个去处。后台没有分条的，退回只列原因；没有就地办法的照实说 */
const NO_WAY = { no_service: "要先选用自己的服务和模型。示例书不花真钱，用不上金额保护。", past: "以前的请求没有留下足够的用量或费率，现在补不出来。可以只用 Token 上限。",
  odd: "没有就地的办法。可以只用 Token 上限。", ceiling: "没有就地的办法。可以只用 Token 上限。", too_big: "没有就地的办法。请核对费率有没有填错。", amount: "在“保护金额”一格里填写。", resign: "在这一格里核对五档费率，勾上以后重新确认。" };
const blockList = (m, key) => {
  const why = texts(m.why_not) ? m.why_not : [], known = (Array.isArray(m.blocks) ? m.blocks : []).filter(worded_), rest = known.length ? why.filter((w) => !known.some((x) => x.words === w)) : why;
  const row = (x, i) => ({ why: named(x.words), k: `${key}-fix-${i}`, ...(x.fix === "price" ? { words: { missing_price: "补全费率", expired_price: "更新费率" }[x.kind] || "查看费率", go: () => toRate(x.model, Array.isArray(x.lacking) ? x.lacking : []) }
    : x.fix === "model" ? { words: "更换模型", go: toModel } : { none: NO_WAY[x.kind] || "现在没有可以就地解决的办法。" }) });
  return known.length + rest.length ? [p(`${m.now ? "接着使用" : "启用"}前需解决 ${known.length + rest.length} 项：`), known.length ? fixList(known.map(row)) : null, rest.length ? list(rest.map(named)) : null] : null;
};

/* --- 金额保护那一格：每一张会花钱的单子、中途单改，用同一块。状态写在标题旁，照后台此刻记着的说。
   没动过就不带，照旧；价或者型号和签的时候不一样了（resign），核过价勾上才算重签，才带。
   kind 是真的用在试译、修订这些小单子：不在这里启用、更改，平时只说一句还剩多少，要重签才摆价和那一勾。
   kind 写 "panel" 是进度页上单独的那一块：没有启用的勾，填金额就是要启用或者改金额，解除另有按钮 --- */
const LIMITS = "适用于这本书以后的每一项新请求：发送以前先按最坏的情形预留费用，已用、预留加上这一项超过设定金额，就不发送。已经开始的请求不受影响，可能仍会返回并计费。Token 上限同时有效，两样都要够。这是按所填费率的判断，实际扣费以服务商账单为准。";
const WHAT = "发送新请求前，如果估算会超过设定金额，就暂停发送。仅按所填费率判断，不是服务商账单上限。";
export const guardState = (g) => (g === undefined ? "状态未知" : g?.on ? `已启用 · ${cash(g.cap, g.currency)}` : "未启用");
const priceTable = (rows) => table(["型号", ...Object.values(rows[0].names).map((x) => `#${x}`), "币种"], rows.map((r) => [named(r.model), ...Object.keys(rows[0].names).map((k) => cell("n", r[k] ?? "没填")), r.currency]), { "aria-label": "要锁定的五档费率" });
const MONEY = /^\d{1,9}(\.\d{1,9})?$/;
export const guardForm = (key, changed, kind = false) => {
  const small = kind === true, alone = kind === "panel", state = el("span", { class: "state" });
  const on = tick(el("b", {}, "启用金额保护"), { "data-k": `${key}-money-on` }), cap = el("input", { type: "text", inputmode: "decimal", "data-k": `${key}-money-cap` });
  const row = field("保护金额", cap), body = el("div", { "aria-live": "polite" }), read = tick("上面每一档费率都已核对，按它控制发送", { "data-k": `${key}-money-read` }), node = el("div", { class: "guard" });
  if (!alone) on.row.lastElementChild.append(state);  // 状态跟在字后面，不另占一行
  let now = null, none = true, touched = false, seen = "", mark = "";
  const told = () => {
    row.hidden = !alone && !on.box.checked;
    const had = Boolean(now?.now);
    state.textContent = `${guardState(now && { on: had, cap: now.granted, currency: now.currency })}${touched && had !== on.box.checked ? had ? "，签字后解除" : "，签字后启用" : ""}`;
  };
  const touch = () => { touched = true; if (alone) on.box.checked = true; told(); changed(); };
  for (const e of ["change", "carried"]) on.box.addEventListener(e, touch);
  for (const e of ["input", "carried"]) cap.addEventListener(e, touch);
  read.box.addEventListener("change", () => {
    seen = read.box.checked ? mark : "";
    if (seen && !touched && now?.resign) { touched = true; (changed.now || changed)(); } else changed.quiet?.();  // 重签也是一次改动：照带着的重问一张
  });
  const wanted = () => (touched ? on.box.checked : Boolean(now?.on));
  const mustRead = () => Boolean(wanted() && now?.prices?.length && (touched || now.resign || !now.now));
  const lay = (m) => {
    none = m === undefined;  // 样书没有这一格
    now = isObject(m) && typeof m.on === "boolean" ? m : null;
    if (!now) { node.replaceChildren(...(none ? [] : [p("“金额保护”这一项读不出来，弄清以前不能签。", { class: "bad" })])); return; }
    if (!touched) { on.box.checked = now.on; if (document.activeElement !== cap) cap.value = now.granted || ""; }
    if (small && !wanted()) { node.replaceChildren(); return; }
    on.box.disabled = !now.can && !now.now && !on.box.checked;
    mark = JSON.stringify(now.prices || []);
    read.box.checked = Boolean(seen) && seen === mark;  // 价换过就要重新核，勾也不存进草稿
    const sign = now.currency, stuck = texts(now.why_not) && now.why_not.length && !(now.resign && now.can) && (wanted() || !now.can);
    cap.placeholder = now.suggest ? `例如 ${now.suggest}` : "例如 30";
    $row(row, sign);
    body.replaceChildren(...[
      stuck ? el("div", {}, blockList(now, key)) : null,
      small ? hint(`金额保护 ${cash(now.will_be ?? now.granted, sign)}：已用 ${cash(now.spent, sign)}，未结清预留 ${cash(now.held, sign)}，还能用 ${room(now.left, sign)}，这一项最多预留 ${cash(now.next, sign)}。`)
        : wanted() ? facts(["已用费用估算", cash(now.spent, sign)], ["未结清预留", cash(now.held, sign)], ["按这个金额还能用", now.left === null ? "写好金额就算" : room(now.left, sign)], ["下一项最多预留", cash(now.next, sign)]) : null,
      now.backfill?.items && on.box.checked ? p(`先前有 ${now.backfill.items} 件发出时没有记全价，照现在所填的价补算约 ${cash(now.backfill.amount, sign)}，计进已用。启用就是同意照这样补算；原来的记录不改，也不是账单实扣。`) : null,
      (small ? mustRead() : wanted() && now.prices?.length) ? el("div", {}, now.resign ? p(`价、型号或者补算的件，和签 ${cash(now.granted, sign)} 那时不一样了。金额不变，要照下面的价重新签，勾上才算。`, { class: "bad" }) : null, p("要锁定的费率（每百万 Token）。以后改了费率，要重新签："), priceTable(now.prices), mustRead() ? read.row : null) : null,
      !small && (now.on || now.now) ? now.words && fold(`${key}-money-words`, "金额保护的明细", p(named(now.words))) : null].filter(Boolean));
    if (!node.firstChild) node.append(...(small ? [body] : alone ? [p(WHAT), body, row] : [on.row, row, hint(WHAT), body, fold(`${key}-money-limits`, "适用范围", p(LIMITS))]));
    told();
  };
  const off = () => { if (!now) return false; const was = nano(now.granted), to = nano(now.will_be); return Boolean(now.now && (!now.on || (was !== null && to !== null && to > was))); };
  return {
    node, lay, touched: () => touched,
    ask: () => (touched ? { money: { on: on.box.checked, cap: on.box.checked ? cap.value.trim() : "" } } : {}),
    fields: [{ k: "money_on", name: "金额保护", on: () => touched, raw: () => on.box.checked, put: (v) => { touched = v !== undefined; on.box.checked = v ?? Boolean(now?.now); told(); }, say: (v) => (v ? "启用" : "不启用") },
      { k: "money_cap", name: "保护金额", on: () => touched, raw: () => cap.value, put: (v) => { cap.value = v ?? now?.granted ?? ""; } }],
    /* 还不能签的原因；能签是空的 */
    why: () => {
      if (none || (now && !wanted())) return "";
      if (!now) return "金额保护读不出来，弄清以前不能签。";
      const want = touched ? cap.value.trim() : now.granted || "", spent = nano(now.spent), held = nano(now.held);
      if (!now.can) return `金额保护现在不能启用：${named(now.why_not?.[0] || "原因看上面")}。`;
      if (!want) return "先写金额保护的累计金额。";
      if (!MONEY.test(want) || !nano(want)) return "金额要写成 1000 或者 30.5 这样，不带逗号，要大于零。";
      if (spent !== null && held !== null && nano(want) < spent + held) return `金额不能低于已用和预留合计的 ${worded(plain(spent + held), now.currency)}。`;
      if (mustRead() && !read.box.checked) return "金额保护要锁定的五档费率，先核过再勾上。";
      return texts(now.why_not) && now.why_not.length ? `金额保护：${named(now.why_not[0])}。` : "";
    },
    /* 解除、提高，都另外再问一遍 */
    agree: async () => !off() || (now.on ? sure(`把金额保护从 ${cash(now.granted, now.currency)} 提高到 ${cash(now.will_be, now.currency)}？\n\n提高以后可以多花 ${cash(plain(nano(now.will_be) - nano(now.granted)), now.currency)}。`, "确认提高") : sureOff(now.granted, now.currency)),
  };
};
const sureOff = (cap, sign) => sure(`解除金额保护？\n\n当前为 ${cash(cap, sign)}。解除后仅受 Token 上限限制，费用不再触发暂停。`, "确认解除", "again");
const plain = (n) => { const text = String(n).padStart(10, "0"), tail = text.slice(-9).replace(/0+$/, ""); return `${text.slice(0, -9)}${tail ? `.${tail}` : ""}`; };
const $row = (row, sign) => { row.firstElementChild.textContent = `保护金额（${sign ? `${sign}，` : ""}累计，含已用）`; };

/* 补办附项那张单子不带金额：要重签的，先去保护那一块签好再回来 */
const toGuard = (me) => { const x = main.querySelector('[data-k="guard-panel"]'); if (!x) { wrong(me, "金额保护现在不能更改，停止发送以后再点。"); return; } x.scrollIntoView({ block: "start" }); x.focus({ preventScroll: true }); };
export const guardResign = (m) => (m?.resign ? el("div", {}, p("价、型号或者补算的件和签金额保护的时候不一样了。先在“金额保护”里把五档费率核过、重新保存金额，再回来看这张单子。", { class: "bad" }), acts(button("更改金额保护", toGuard, { "data-k": "resign-to-guard" }))) : null);
/* 签字的地方都写：保护启没启用，金额是多少。办到哪里停，金额各算各的 */
export const guardWords = (m) => (m?.on ? cash(m.will_be, m.currency) : "未启用");
export const guardTotal = (m) => (m?.on && m.expected_total ? ["预计总费用（含预留）", reach(m.expected_total, m.currency)] : null);

/* 中途启用、保存金额、解除：停着才改，看过照码点，只记决定，不发。办好以后说的是后台重新读出来的那一份 */
const guardPanel = (b) => {
  const had = b.account.guard, box = el("div", {}, p("正在取……", { class: "soft" })), turn = at.turn, said = p("", { class: "bad", "aria-live": "polite" });
  if (b.working) return p(`${WHAT}停止发送以后才能更改。`);
  let count = 0, timer = 0, now = null;
  const send = async (ask, token, me) => {
    const got = await doHere("set_money_guard", { ...ask, token }, "", me), g = at.book?.account?.guard;
    if (got) tell(`${got.changed ? "已保存" : "这一张先前已经点过，没有再改"}。金额保护现在${g?.on ? `为 ${cash(g.cap, g.currency)}` : g === undefined ? "状态未知" : "未启用"}，没有发送请求。`);
  };
  const yes = button(had?.on ? "保存金额" : "启用金额保护", async (me) => { if (await form.agree()) await send(form.ask().money, now.token, me); }, { disabled: true, "data-k": "guard-go" });
  const off = had?.on ? button("解除保护…", async (me) => {
    const ask = { on: false, cap: "" }, got = await look("money_guard", { money: ask });
    if (!got.token) { wrong(me, "现在不能解除，请刷新以后再试。"); return; }
    if (await sureOff(had.cap, had.currency)) await send(ask, got.token, me);
  }, { "data-k": "guard-off" }) : null;
  const told = () => { yes.disabled = !now?.token || Boolean(form.why()); said.textContent = form.touched() ? form.why() : ""; };
  const ask = async () => {
    const mine = count += 1;
    try { const got = await look("money_guard", form.ask()); if (still(turn) && mine === count) { now = got; form.lay(got); told(); } }
    catch (e) { if (still(turn) && mine === count) { now = null; told(); said.textContent = e.message; } }
  };
  const changed = () => { now = null; count += 1; told(); clearTimeout(timer); timer = setTimeout(ask, 300); };
  changed.quiet = told;
  const form = guardForm("guard", changed, "panel");
  ask().then(() => { if (still(turn)) box.replaceChildren(form.node, said, acts(yes, off)); });
  return box;
};

/* --- 费用估算：总额在前，已用、未结清预留、后续分开。缺价写“至少”或“无法给出”，不当零 --- */
const add = (a, b) => (nano(a) === null || nano(b) === null ? null : plain(nano(a) + nano(b)));
const rateTable = (rows) => (rows?.length ? [el("b", {}, "按哪份费率估算"), table(["模型", ...Object.values(rows[0].names).map((x) => `#${x}`), "单位和币种", "适用条件", "哪天确认的", "从哪里抄的"],
  rows.map((r) => [named(r.model), ...Object.keys(rows[0].names).map((k) => cell("n", r.prices?.[k] ?? "没填")), `${r.unit}${r.currency ? `，${r.currency}` : ""}`, r.conditions || "没写", r.checked || "没写", r.source || "没写"]))] : null);
const NOT_YET = "见下面的单子", CANNOT = "无法给出", some_ = (n) => (Number.isInteger(n) ? `${n} 项` : "");
export const costBlock = (b) => {
  const a = b.account, m = a?.money;
  if (!m) return null;
  if (!isObject(m.currencies)) return section("cost", "费用估算", p("费用这一项读不出来，金额未知。Token 用量照样作数。", { class: "bad" }));
  const per = a.per || 1, tok = (n) => (n === null || n === undefined ? "未知" : amtText(n / per, a.unit)), currencies = Object.entries(m.currencies), done = b.stage === "办完了", idle = !(a.in_flight + a.uncertain + a.estimated), lack = m.unpriced > 0;
  const least = (text, sign) => { const n = nano(text); return n === null || (lack && n === 0n) ? CANNOT : !lack ? cash(text, sign) : `至少 ${n < NANO / 100n ? worded(text, sign) : cash(text, sign)}`; };
  const kinds = idle ? "" : [`在途 ${tok(a.in_flight)}`, `结果不明 ${tok(a.uncertain)}`, a.estimated ? `按最高暂记 ${tok(a.estimated)}` : ""].filter(Boolean).join("，"), ahead = a.expect_unsent === null || a.expect_unsent === undefined ? "Token 用量也未知" : tok(a.expect_unsent);
  const missing = lack ? `不含 ${m.unpriced} 项缺少费率的请求，实际会更多` : "", why = m.expect_why ? named(m.expect_why) : "";
  const zero = !currencies.length && !lack && !a.used && idle;  // 一件都没发过：是真的零，不是不知道
  const rows = currencies.length ? currencies : [["", { recorded: zero ? "0" : null, backfilled: "0", held: idle ? "0" : null, expect: null, total: null }]];
  const lacks = (a.tariffs || []).find((r) => r.missing?.length);
  const table_ = ([sign, x]) => costTable([
    ["预计总费用（含预留）", b.sheet ? NOT_YET : Array.isArray(x.total) ? (lack ? `至少 ${cash(x.total[0], sign)}` : reach(x.total, sign)) : CANNOT, b.sheet ? "" : Array.isArray(x.total) ? missing : why],
    ["已用费用估算", least(add(x.recorded, x.backfilled), sign), [missing, nano(x.backfilled) ? `其中发出时就有价的 ${cash(x.recorded, sign)}；没填价就发了、照现在所填的价补算的 ${cash(x.backfilled, sign)}` : ""].filter(Boolean).join("。")],
    ["未结清预留", idle ? cash("0", sign) : least(x.held, sign), kinds],
    done ? null : ["后续费用估算", b.sheet ? NOT_YET : Array.isArray(x.expect) ? reach(x.expect, sign) : CANNOT, b.sheet ? "" : Array.isArray(x.expect) ? ahead : `${why ? `${why}。` : ""}${ahead}`]], `费用估算${sign ? `（${sign}）` : ""}`);
  const next = a.next;
  const node = section("cost", "费用估算",
    lack ? el("div", { class: "warnline" }, p(`${m.unpriced} 项请求缺少费率，费用未知，不等于没有花钱，没有计入下列金额。`, { class: "bad" }), acts(button("补全费率", () => toRate(lacks?.model), { "data-k": "to-rate" }))) : null,
    rows.map(table_),
    hint("按所填费率估算，实际扣费以服务商账单为准。预留不代表已扣费。", rows.length > 1 ? "几种币分别列出，没有相加。" : ""),
    a.uncertain ? hint(`${some_(m.uncertain_items)}未收到有效响应的请求，是否已计费未知，预留 ${tok(a.uncertain)}。`) : null,
    a.estimated ? hint(`${some_(m.estimated_items)}已有响应但缺少可靠用量分项的，按最高可能值计入预留 ${tok(a.estimated)}。这与未收到响应的分别统计。`) : null,
    m.odd ? hint(`有 ${m.odd} 件的计费方式和标准的不一样，按能证明的最高数记，实际费用未知。`) : null,
    next ? facts(["下一项最多预留", `${next.label ? `${next.label}，` : ""}${next.money === null ? "费率不全，金额未知" : cash(next.money, next.currency)}，${amtText(next.tokens, "Token")}`]) : null,
    a.unit === "Token" ? exactFold([["已用", a.used], ["在途", a.in_flight], ["结果不明", a.uncertain], ["按最高暂记", a.estimated], ["后续估算", a.expect_unsent], next ? ["下一项最多预留", next.tokens] : null].filter(Boolean), "cost-exact") : null,
    isText(m.words) || a.tariffs?.length ? fold("cost-words", "费用计算说明", isText(m.words) && m.words ? p(named(m.words)) : null, rateTable(a.tariffs)) : null);
  node.dataset.book = b.name;
  return node;
};
/* 有单子等着看的，在单子上一起定。办完了还能请模型查错，所以启用着保护、停在钱上的，办完也摆 */
export const guardBlock = (b) => {
  if (!b.account?.money || !b.real || unitOf(b) !== "Token" || b.sheet || (b.stage === "办完了" && !b.account.guard?.on && !(b.halted && b.account.stop?.kind === "money"))) return null;
  const mark = `${b.account.cap}|${b.halted}|${b.working}|${JSON.stringify(b.account.guard ?? null)}`;
  return panel("guard", mark, () => {
    const node = el("section", { "data-key": "guard", "data-k": "guard-panel", tabindex: "-1" }, el("h3", {}, "金额保护", el("span", { class: "state" }, guardState(b.account.guard))), guardPanel(b), fold("guard-scope", "适用范围", p(LIMITS)));
    node.dataset.code = mark;  // 前后两份长得一样，不写明就会留着旧的那一份
    return node;
  });
};
/* 停下来的那一刻：办到哪里、为什么、还占着多少、下一件差什么、要不要重新签 */
export const stopBlock = (b) => {
  const s = b.account?.stop, a = b.account;
  if (!b.halted || b.working || !s?.kind || (s.kind === "reader" && !s.needs?.length)) return null;
  const tokens = (n) => amtText(n / (a.per || 1), a.unit), sign = a.next?.currency || a.guard?.currency;
  const money = (pick) => Object.entries(isObject(a.money?.currencies) ? a.money.currencies : {}).map(([c, x]) => cash(pick(x), c)).join("，"), both = (pick, n) => [money(pick), tokens(n)].filter(Boolean).join("　");
  const enough = ["money", "token"].includes(s.kind) && !s.needs?.length && Boolean(a.next);  // 先前停在这里，后来加够了
  const node = el("section", { class: enough ? "tellme" : "warn", "data-key": "stop", "data-book": b.name }, el("h3", {}, enough ? "加够了，可以继续" : { token: "停在 Token 上限", money: "停在金额保护", capacity: "有一项装不下", unanswered: "有请求未收到有效响应", failures: "连续几项没有办成", commission: "要重新确认委托", connection: "连接现在用不了" }[s.kind] || "停在这里"),
    facts(enough ? ["先前", `停在${s.kind === "money" ? "金额保护" : "Token 上限"}。现在${s.kind === "money" ? `金额保护是 ${cash(a.guard?.cap, a.guard?.currency)}` : `上限是 ${tokens(a.cap)}`}，够发下一项`] : ["为什么停", s.words || "没有写明"], ["办到哪里", s.done || "没有写明"],
      ["已用", both((x) => add(x.recorded, x.backfilled), a.used)], ["未结清预留", both((x) => x.held, a.in_flight + a.uncertain + a.estimated)],
      s.short_tokens ? ["下一项还差", amtText(s.short_tokens, "Token")] : null, s.short_money ? ["金额还差", cash(s.short_money, sign)] : null, s.kept ? ["可以沿用的", s.kept] : null),
    s.needs?.length ? [el("b", {}, "接着办以前要"), list(s.needs)] : p(b.short_of_money && !enough ? "提高累计上限以后才能继续。" : "还没有继续。点“查看继续清单”，看过再发送。"),
    s.kind === "money" && !enough ? acts(button("更改金额保护", toGuard, { "data-k": "to-guard" })) : null,
    ["capacity", "commission"].includes(s.kind) && hooks.openReplan && unitOf(b) === "Token" && b.can.go_on && !b.moved && !b.sheet ? acts(button("更换服务或模型", hooks.openReplan, { "data-k": "stop-replan" })) : null,
    a.unit === "Token" ? exactFold([["已用", a.used], ["未结清预留", a.in_flight + a.uncertain + a.estimated], s.short_tokens ? ["下一项还差", s.short_tokens] : null].filter(Boolean), "stop-exact") : null,
    enough ? null : hint(s.resign ? "改了上限、金额保护或者范围，都要看过新的数再点一次同意；先前的同意不会自动延续。" : "不用重新签。未收到有效响应的请求不会自动重发，预留也不会自动放掉。"));
  return node;
};
