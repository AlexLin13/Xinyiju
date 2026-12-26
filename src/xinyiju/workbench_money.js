/* 花了多少、还要多少、停在哪里、金额保护，和后台交来的形状对不对。
   钱数全是后台算好的十进制字符串，这里只管怎么写；算不出的写算不出，不写成零；几种币各说各的，不相加。 */
import { acts, at, button, cell, doHere, el, facts, field, fold, fullText, hint, list, look, named, p, panel, section, still, sure, table, tell, tick, unitOf, whole } from "./workbench_base.js";

/* --- 钱怎么写 --- */
const NANO = 10n ** 9n;
/* 十进制字符串折成纳元，负的照样认；不是数的交回空 */
export const nano = (text) => { const m = typeof text === "string" && text.match(/^(-?)(\d{1,12})(?:\.(\d{1,9}))?$/), n = m && BigInt(m[2]) * NANO + BigInt((m[3] || "").padEnd(9, "0")); return m ? (m[1] ? -n : n) : null; };
const SIGNS = { USD: "$", CNY: "¥", EUR: "€", GBP: "£" };
const worded = (digits, sign) => (SIGNS[sign] ? `${SIGNS[sign]}${digits}` : `${digits} ${sign || ""}`.trim());
/* 平常看到分；不足一分的不写成零，连细数一起写 */
export const cash = (text, sign) => {
  const n = nano(text);
  if (n === null) return "算不出";
  if (n === 0n) return worded("0", sign);
  if (n < 0n) return `负 ${cash(text.slice(1), sign)}`;
  if (n < NANO / 100n) return `不到 ${worded("0.01", sign)}（${worded(text, sign)}）`;
  const cents = (n + NANO / 200n) / (NANO / 100n);
  return worded(`${(cents / 100n).toLocaleString("en-US")}.${String(cents % 100n).padStart(2, "0")}`, sign);
};
/* 还能用多少：已经过头的说过了多少 */
const room = (text, sign) => (nano(text) < 0n ? `没有了，已经超出 ${cash(text.slice(1), sign)}` : cash(text, sign));
const cashCell = (text, sign) => el("span", { class: "qty", title: nano(text) === null ? null : worded(text, sign) }, cash(text, sign));
const reach = (both, sign) => (Array.isArray(both) && both.length === 2 ? both[0] === both[1] ? cash(both[0], sign) : `${cash(both[0], sign)} 到 ${cash(both[1], sign)}` : "说不出");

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

/* --- 金额保护那一格：每一张会花钱的单子、中途单改，用同一块。
   没动过就不带，照旧；价或者型号和签的时候不一样了（resign），核过价勾上才算重签，才带。
   small 是试译、改书这些小单子：不在这里开、改，平时只说一句还剩多少，要重签才摆价和那一勾 --- */
const LIMITS = "按所填费率控制发送：发每一件以前，先照最坏的价占住；已花的、占着的加上这一件，超过这个数就不发。它不是平台账单的硬上限，实际扣费看你那家服务的账单。Token 上限照样另外管着，两样都要够。";
const priceTable = (rows) => table(["型号", ...Object.values(rows[0].names).map((x) => `#${x}`), "币种"], rows.map((r) => [named(r.model), ...Object.keys(rows[0].names).map((k) => cell("n", r[k] ?? "没填")), r.currency]), { "aria-label": "要锁定的五档价" });
const MONEY = /^\d{1,9}(\.\d{1,9})?$/;
export const guardForm = (key, changed, small = false) => {
  const on = tick(el("b", {}, "金额保护：按所填费率控制发送"), { "data-k": `${key}-money-on` }), cap = el("input", { type: "text", inputmode: "decimal", "data-k": `${key}-money-cap` });
  const row = field("累计最多花多少", cap), body = el("div", { "aria-live": "polite" }), read = tick("上面每一档价我都核过了，照它控制发送", { "data-k": `${key}-money-read` }), node = el("div", { class: "guard" });
  let now = null, none = true, touched = false, seen = "", mark = "";
  const told = () => { row.hidden = !on.box.checked; };
  const touch = () => { touched = true; told(); changed(); };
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
    const sign = now.currency, why = texts(now.why_not) ? now.why_not : [];
    cap.placeholder = now.suggest ? `例如 ${now.suggest}` : "例如 30";
    $row(row, sign);
    body.replaceChildren(...[
      why.length && on.box.checked && !(now.resign && now.can) ? el("div", {}, p("现在这样开不了：", { class: "bad" }), list(why.map(named))) : why.length && !now.can ? el("div", {}, hint(`现在开不了：${named(why[0])}。`), why.length > 1 ? fold(`${key}-money-why`, `另外 ${why.length - 1} 条原因`, list(why.slice(1).map(named))) : null) : null,
      small ? hint(`金额保护 ${cash(now.will_be ?? now.granted, sign)}：已花 ${cash(now.spent, sign)}，占着 ${cash(now.held, sign)}，还能用 ${room(now.left, sign)}，这一件最多占 ${cash(now.next, sign)}。`) : wanted() ? facts(["已花", cash(now.spent, sign)], ["占着", cash(now.held, sign)], ["照这个数还能用", now.left === null ? "写好金额就算" : room(now.left, sign)], ["下一件最多占", cash(now.next, sign)]) : null,
      now.backfill?.items && on.box.checked ? p(`先前有 ${now.backfill.items} 件发出时没有记全价，照现在所填的价补算约 ${cash(now.backfill.amount, sign)}，计进已花。开起来就是同意照这样补算；原来的记录不改，也不是账单实扣。`) : null,
      (small ? mustRead() : wanted() && now.prices?.length) ? el("div", {}, now.resign ? p(`价、型号或者补算的件，和签 ${cash(now.granted, sign)} 那时不一样了。金额不变，要照下面的价重新签，勾上才算。`, { class: "bad" }) : null, p("要锁定的价（每百万 Token）。以后改了价，要重新签："), priceTable(now.prices), mustRead() ? read.row : null) : null,
      !small && (now.on || now.now) ? now.words && fold(`${key}-money-words`, "这一格的细账", p(named(now.words))) : null].filter(Boolean));
    if (!node.firstChild) node.append(...(small ? [body] : [on.row, row, hint("按所填费率控制发送，不是平台账单的硬上限。"), fold(`${key}-money-limits`, "它管什么、不管什么", p(LIMITS)), body]));
    told();
  };
  const off = () => { if (!now) return false; const was = nano(now.granted), to = nano(now.will_be); return Boolean(now.now && (!now.on || (was !== null && to !== null && to > was))); };
  return {
    node, lay, touched: () => touched,
    ask: () => (touched ? { money: { on: on.box.checked, cap: on.box.checked ? cap.value.trim() : "" } } : {}),
    fields: [{ k: "money_on", name: "金额保护", on: () => touched, raw: () => on.box.checked, put: (v) => { touched = v !== undefined; on.box.checked = v ?? Boolean(now?.now); told(); }, say: (v) => (v ? "开" : "不开") },
      { k: "money_cap", name: "金额上限", on: () => touched, raw: () => cap.value, put: (v) => { cap.value = v ?? now?.granted ?? ""; } }],
    /* 还不能签的原因；能签是空的 */
    why: () => {
      if (none || (now && !wanted())) return "";
      if (!now) return "金额保护读不出来，弄清以前不能签。";
      const want = touched ? cap.value.trim() : now.granted || "", spent = nano(now.spent), held = nano(now.held);
      if (!now.can) return `金额保护现在开不了：${named(now.why_not?.[0] || "原因看上面")}。`;
      if (!want) return "先写金额保护的累计金额。";
      if (!MONEY.test(want) || !nano(want)) return "金额要写成 1000 或者 30.5 这样，不带逗号，要大于零。";
      if (spent !== null && held !== null && nano(want) < spent + held) return `金额不能低于已经花掉和占着的 ${worded(plain(spent + held), now.currency)}。`;
      if (mustRead() && !read.box.checked) return "金额保护要锁定的五档价，先核过再勾上。";
      return texts(now.why_not) && now.why_not.length ? `金额保护：${named(now.why_not[0])}。` : "";
    },
    /* 解除、提高，都另外再问一遍 */
    agree: async () => !off() || sure(now.on ? `把金额保护从 ${cash(now.granted, now.currency)} 提高到 ${cash(now.will_be, now.currency)}？\n\n提高以后可以多花 ${cash(plain(nano(now.will_be) - nano(now.granted)), now.currency)}。` : `解除金额保护（现在是 ${cash(now.granted, now.currency)}）？\n\n解除以后只剩 Token 上限管着，花多少钱不再拦。`, now.on ? "就提高到这么多" : "解除"),
  };
};
const plain = (n) => { const text = String(n).padStart(10, "0"), tail = text.slice(-9).replace(/0+$/, ""); return `${text.slice(0, -9)}${tail ? `.${tail}` : ""}`; };
const $row = (row, sign) => { row.firstElementChild.textContent = `累计最多花多少${sign ? `（${sign}，连已经花掉的）` : ""}`; };

/* 补办附项那张单子不带金额：要重签的，先去保护那一块签好再回来 */
const toGuard = () => { const x = document.querySelector('[data-k="guard-panel"]'); if (!x) { tell("金额保护现在不能改，等它停下再点。"); return; } x.open = true; x.scrollIntoView({ block: "start" }); };
export const guardResign = (m) => (m?.resign ? el("div", {}, p("价、型号或者补算的件和签金额保护的时候不一样了。先在“开、改、解除金额保护”里把五档价核过、重新签好，再回来看这张单子。", { class: "bad" }), acts(button("去改金额保护", toGuard, { "data-k": "resign-to-guard" }))) : null);
/* 办到哪里停，金额各算各的 */
/* 签字的地方都写：保护开没开，开的是多少 */
export const guardWords = (m) => (m?.on ? cash(m.will_be, m.currency) : "没有开");
export const guardTotal = (m) => (m?.on && m.expected_total ? ["钱预计累计", reach(m.expected_total, m.currency)] : null);

/* 中途启用、改高、改低、解除：停着才改，看过照码点，只记决定，不发 */
const guardPanel = (b) => {
  const box = el("div", {}, p("正在取……", { class: "soft" })), turn = at.turn, said = p("", { class: "bad", "aria-live": "polite" });
  let count = 0, timer = 0, now = null;
  const yes = button("就照这样改", async () => {
    if (!await form.agree()) return;
    const got = await doHere("set_money_guard", { ...form.ask().money, token: now.token });
    if (got) tell(got.changed ? "金额保护记下了，没有发送。" : "这一张早就点过，没有再改。");
  }, { class: "pay", disabled: true, "data-k": "guard-go" });
  const told = () => { yes.disabled = !now?.token || Boolean(form.why()) || b.working; said.textContent = b.working ? "正在办着，先点“暂停发送”再改。" : form.touched() ? form.why() : ""; };
  const ask = async () => {
    const mine = count += 1;
    try { const got = await look("money_guard", form.ask()); if (still(turn) && mine === count) { now = got; form.lay(got); told(); } }
    catch (e) { if (still(turn) && mine === count) { now = null; told(); said.textContent = e.message; } }
  };
  const changed = () => { now = null; count += 1; told(); clearTimeout(timer); timer = setTimeout(ask, 300); };
  changed.quiet = told;
  const form = guardForm("guard", changed);
  ask().then(() => { if (still(turn)) box.replaceChildren(form.node, said, acts(yes)); });
  return box;
};

/* --- 主要办理处：花了多少、占着多少、还要多少、现在准到哪里 --- */
const each = (currencies, say) => Object.entries(currencies).map(([sign, row]) => el("div", {}, say(row, sign)));
const add = (a, b) => (nano(a) === null || nano(b) === null ? null : plain(nano(a) + nano(b)));
const rateTable = (rows) => (rows?.length ? fold("tariffs", "照哪份价折算：型号、单位、来源、条件、日期", table(["型号", ...Object.values(rows[0].names).map((x) => `#${x}`), "单位和币种", "适用条件", "哪天确认的", "从哪里抄的"],
  rows.map((r) => [named(r.model), ...Object.keys(rows[0].names).map((k) => cell("n", r.prices?.[k] ?? "没填")), `${r.unit}${r.currency ? `，${r.currency}` : ""}`, r.conditions || "没写", r.checked || "没写", r.source || "没写"]))) : null);
export const costBlock = (b) => {
  const a = b.account, m = a?.money;
  if (!m) return null;
  if (!isObject(m.currencies)) return section("cost", "花了多少，还要多少", p("钱数这一项读不出来。下面的 Token 账照样作数。", { class: "bad" }));
  const some = Object.keys(m.currencies).length > 0, tokens = (n) => fullText(n / (a.per || 1), a.unit), done = b.stage === "办完了", g = a.guard, idle = !(a.in_flight + a.uncertain + a.estimated);
  const cellOf = (name, main, ...more) => el("div", {}, el("dt", {}, name), el("dd", {}, main), more.filter(Boolean).map((w) => el("small", {}, w)));
  const node = section("cost", "花了多少，还要多少", el("dl", { class: "four money" },
    cellOf("本册累计已用", !some && !a.used && idle ? "0" : some ? each(m.currencies, (x, s) => cashCell(add(x.recorded, x.backfilled), s)) : "金额说不出", tokens(a.used),
      ...Object.entries(m.currencies).filter(([, x]) => nano(x.backfilled)).map(([s, x]) => `其中发出时就有价的 ${cash(x.recorded, s)}；没填价就发了、照现在所填的价补算的 ${cash(x.backfilled, s)}`), m.odd ? `有 ${m.odd} 件的计费方式和标准的不一样，按能证明的最高数记着，说不准` : ""),
    cellOf("占着，还没结清", idle ? "0" : some ? each(m.currencies, (x, s) => cashCell(x.held, s)) : "金额说不出", `在途 ${tokens(a.in_flight)}`, `结果不明 ${tokens(a.uncertain)}`, a.estimated ? `按上界暂记 ${tokens(a.estimated)}` : "", m.no_split ? `其中 ${m.no_split} 件没有可信的分项，照最坏的算，说不准` : ""),
    cellOf("还没定价", `${m.unpriced} 件`, m.unpriced ? "没有价，没算进这里的钱里，不等于没花钱" : "每一件都有价"),
    done || b.sheet ? null : cellOf("往下预计", some ? each(m.currencies, (x, s) => reach(x.expect, s)) : "说不出", a.expect_unsent === null || a.expect_unsent === undefined ? "Token 也说不出" : `约 ${tokens(a.expect_unsent)}`, m.expect_why),
    b.sheet ? cellOf("往下预计、预计累计", "看单子", b.sheet === "start" ? "等你定办到哪里，两种办法各算各的，在下面" : "在下面那张单子上") : done ? null : cellOf("预计累计", some ? each(m.currencies, (x, s) => reach(x.total, s)) : "说不出", "连已用的和占着的", m.partial_words || (m.unpriced ? `不含没定价的 ${m.unpriced} 件，实际会更多` : "")),
    cellOf("现在的 Token 上限", tokens(a.cap), `还能占用 ${tokens(Math.max(0, a.left))}`),
    cellOf("现在的金额保护", g === undefined ? "在下面看" : g?.on ? cash(g.cap, g.currency) : "没有开", g?.on ? "按所填费率控制发送" : ""),
    a.next ? cellOf("接着办，下一件最多占", a.next.money === null ? `${whole(a.next.tokens)} Token` : cashCell(a.next.money, a.next.currency), a.next.money === null ? "价没填齐，钱数说不出" : `${whole(a.next.tokens)} Token`, a.next.label) : null),
    hint("钱数照你填的费率折算，不是平台账单，也不是实扣；补算的没有改原来的记录。", Object.keys(m.currencies).length > 1 ? "几种币各算各的，没有相加。" : ""),
    isText(m.words) ? fold("cost-words", "这几个数怎么来的", p(m.words)) : null, rateTable(a.tariffs));
  node.dataset.book = b.name;
  return node;
};
/* 有单子等着看的，在单子上一起定。办完了还能请模型查错，所以开着保护、停在钱上的，办完也摆。展开了才去取 */
export const guardBlock = (b) => {
  if (!b.account?.money || !b.real || unitOf(b) !== "Token" || b.sheet || (b.stage === "办完了" && !b.account.guard?.on && !(b.halted && b.account.stop?.kind === "money"))) return null;
  const mark = `${b.account.cap}|${b.halted}|${b.working}|${JSON.stringify(b.account.guard ?? null)}`;
  return panel("guard", mark, () => {
    const box = el("div"), node = section("guard", "", el("details", { class: "fold", "data-k": "guard-panel", ontoggle: (e) => { if (e.currentTarget.open && !box.firstChild) box.append(guardPanel(b)); } }, el("summary", {}, "开、改、解除金额保护"), box));
    node.dataset.code = mark;  // 收着的时候前后两份长得一样，不写明就会留着旧的那一份
    return node;
  });
};
/* 停下来的那一刻：办到哪里、为什么、还占着多少、下一件差什么、要不要重新签 */
export const stopBlock = (b) => {
  const s = b.account?.stop, a = b.account;
  if (!b.halted || b.working || !s?.kind || (s.kind === "reader" && !s.needs?.length)) return null;
  const tokens = (n) => fullText(n / (a.per || 1), a.unit), sign = a.next?.currency || a.guard?.currency;
  const money = (pick) => Object.entries(isObject(a.money?.currencies) ? a.money.currencies : {}).map(([c, x]) => cash(pick(x), c)).join("，"), both = (pick, n) => [money(pick), tokens(n)].filter(Boolean).join("　");
  const enough = ["money", "token"].includes(s.kind) && !s.needs?.length;  // 先前停在这里，后来加够了
  const node = el("section", { class: enough ? "tellme" : "warn", "data-key": "stop", "data-book": b.name }, el("h3", {}, enough ? "加够了，可以接着办" : { token: "停在 Token 上限", money: "停在金额保护", capacity: "有一件装不下", unanswered: "有件没有回音", failures: "连着几件没办成", commission: "要重新确认委托", connection: "连接现在用不了" }[s.kind] || "停在这里"),
    facts(enough ? ["先前", `停在${s.kind === "money" ? "金额保护" : "Token 上限"}。现在${s.kind === "money" ? `金额保护是 ${cash(a.guard?.cap, a.guard?.currency)}` : `上限是 ${tokens(a.cap)}`}，够发下一件`] : ["为什么停", s.words || "没有写明"], ["办到哪里", s.done || "没有写明"],
      ["已用", both((x) => add(x.recorded, x.backfilled), a.used)], ["还占着", both((x) => x.held, a.in_flight + a.uncertain + a.estimated)],
      s.short_tokens ? ["下一件还差", `${whole(s.short_tokens)} Token`] : null, s.short_money ? ["金额还差", cash(s.short_money, sign)] : null, s.kept ? ["可以沿用的", s.kept] : null),
    s.needs?.length ? [el("b", {}, "接着办以前要"), list(s.needs)] : p("还没有接着办，点上面的“继续办理”。"),
    s.kind === "money" && !enough ? acts(button("去改金额保护", toGuard, { "data-k": "to-guard" })) : null,
    enough ? null : hint(s.resign ? "改了上限、金额保护或者范围，都要看过新的数再点一次同意；先前的同意不会自动延续。" : "不用重新签。没有回音的那几件不会自己再发，占着的额度也不会自己放掉。"));
  return node;
};
