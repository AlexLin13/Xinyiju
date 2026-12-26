/* 办一本新书的第一屏（全在本机，按下同意以前什么都不发）、示例书、服务与钥匙。 */
import { $, VIEWS, act, acts, amt, at, band, button, capRead, capText, cell, choose, draw, el, fail, facts, field, flat, fold, formatWords, fullText, go, hint, hooks, intOrNull, lib, list,
  lookAll, named, openWindow, p, parts, pretend, section, short, spans, still, sure, table, talk, tell, tick, watchWindow, whole } from "./workbench_base.js";
import { openDraft, planWords } from "./workbench_draft.js";
import { faultSpot } from "./workbench_fault.js";
import { firstTime } from "./workbench_help.js";
import { fitView, goesOut, guardForm, guardWords, sound } from "./workbench_money.js";
import { trialPicker, trialWays } from "./workbench_trial.js";

export const usdWords = (usd) => usd ? `照你填的费率折算：${usd}。只供参考，不是厂家实扣。实际扣费看你那家服务的账单` : "";

/* --- 服务和型号 --- */
export const modelList = (got) => (got?.connections || []).flatMap((c) => c.models.map((m) => ({ ...m, conn: c })));
export const modelWords = (m) => `${m.conn.label}：${m.name}${m.sees_images === null || m.sees_images === undefined ? "（不知道能不能看图）" : m.sees_images ? "" : "（不能看图）"}`;
/* 连接现在怎样、下一步能点什么，都照后台说的摆。没查过就是没查过，不当成已经能用 */
const STATES = { unchecked: "尚未检查这条连接", none: "没有填钥匙", memory: "本机已有钥匙，尚未向服务商验证", manager: "本机已有钥匙，尚未向服务商验证", refused: "钥匙失效", unreadable: "钥匙读不到", no_model: "型号没有权限" };
const keyLine = (c, again) => {
  const had = c.last_ok && c.ready, title = c.key_state === "refused" && c.expired ? "钥匙过期了" : had ? "本机已有钥匙" : STATES[c.key_state] || c.key_status;
  const run = { check_key: async () => { await talk("/do", { action: "check_key", connection: c.id }); again(); }, fill_key: () => openWindow({ action: "fill_key", connection: c.id }, again),
    choose: () => { const x = $('[data-k="plan-default"]'); if (x) { x.scrollIntoView({ block: "center" }); x.focus(); } else go("new"); } };
  return el("div", { class: `keyline${c.ready ? " fine" : ""}` }, p([el("b", {}, title), had ? `。上次用同一份配置办成是 ${c.last_ok}` : !c.ready && c.key_status && !c.key_status.startsWith(title) ? `。${c.key_status}` : ""]),
    c.ready ? hint(c.key_state === "memory" ? "仅本次使用，关掉工作台就没有了。" : "", "可以签首次委托；不做收费探测。") : null,
    acts(c.next.map((x) => button(x.words, run[x.do], { "data-k": `${x.do}-${c.id}`, "aria-label": `${x.words}：${c.label}` })), c.ready ? button("换一把钥匙", run.fill_key, { "data-k": `key-${c.id}`, class: "quiet", "aria-label": `换一把钥匙：${c.label}` }) : null),
    c.next.filter((x) => x.note).map((x) => hint(`${x.words}：${x.note}。`)));
};
/* 用到的每条连接都要确知本机有钥匙，才许点同意；没查过的不当成有。凡是会发送的单子共用这一块：写明状态，就地能查、能填。
   again 是查过以后做什么，不给就只把状态重取一遍；all 是连办好的也摆。连接表里已经没有的，由后台去说 */
export const planRefs = (plan) => [...new Set([plan?.default, plan?.second, ...Object.values(plan?.processes || {})].filter(Boolean))];
export const keyGate = ({ changed = () => {}, again = null, all = false } = {}) => {
  const node = el("div", { class: "keys" }), turn = at.turn;
  let refs = [], got = lib.connections;
  const used = () => (got?.connections || []).filter((c) => c.models.some((m) => refs.includes(m.ref)));
  const take = async () => { const now = await lookAll("connections"); if (still(turn)) { got = now; draw_(); changed(); } };
  const draw_ = () => node.replaceChildren(...used().filter((c) => all || !c.ready).map((c) => el("div", {}, el("h4", {}, all ? c.label : `${c.label}的钥匙`), keyLine(c, again || (() => take().catch(fail))))));
  return { node, used, take, lay: (plan, now) => { refs = planRefs(plan); if (now) got = now; draw_(); },
    why: () => { const lacks = used().filter((c) => !c.ready); return lacks.length ? `还没有确认本机有“${lacks.map((c) => c.label).join("”“")}”的钥匙，先在${all ? "“选谁来看”那里" : "这里"}办好，办好以前不能签。` : ""; } };
};
const options = (models, now, first) => {
  const rows = models.map((m) => [m.ref, modelWords(m), { selected: m.ref === now }]);
  if (now && !models.some((m) => m.ref === now)) rows.unshift([now, `${now}（这台电脑的连接表里没有了）`, { selected: true }]);
  return first ? [["", first], ...rows] : rows;
};
/* 默认一个型号，逐工序另选折叠着；看图的工序不列看不了图的。缺什么当场写出来 */
export const planFields = (got, plan, changed) => {
  const all = modelList(got), seeing = all.filter((m) => m.sees_images !== false), steps = got.processes || [];
  const usual = choose(options(seeing, plan.default, plan.default ? null : "请选一个"), { "data-k": "plan-default" });
  const each = steps.map((s) => [s, choose(options(s.images ? seeing : all, plan.processes?.[s.name] || "", "跟上面选的一样"), { "data-k": `plan-${s.name}` })]);
  const second = choose(options(seeing, plan.second || "", "不换"), { "data-k": "plan-second" });
  const lacks = el("div", { "aria-live": "polite" });
  const value = () => ({ default: usual.value, processes: Object.fromEntries(each.filter(([, x]) => x.value).map(([s, x]) => [s.name, x.value])), second: second.value });
  const used = () => { const now = value(); return [...new Set([now.default, ...Object.values(now.processes), now.second].filter(Boolean))]; };
  const told = () => lacks.replaceChildren(...used().flatMap((ref) => {
    const m = all.find((x) => x.ref === ref);
    return m ? (m.missing || []).map((w) => p(`${modelWords(m)} 没填“${w}”，发到用它的一步会停下。`, { class: "bad" })) : [p(`${ref}：这台电脑的连接表里没有这个型号了。`, { class: "bad" })];
  }));
  for (const x of [usual, second, ...each.map(([, x]) => x)]) for (const e of ["input", "carried"]) x.addEventListener(e, () => { told(); changed(); });
  told();
  /* 摆回先前选的；连接表里已经没有的照样列着，不悄悄换成别的 */
  const set = (x, ref) => { if (ref && !Array.from(x.options).some((o) => o.value === ref)) x.append(el("option", { value: ref }, `${ref}（这台电脑的连接表里没有了）`)); x.value = ref || ""; };
  const put = (now) => { set(usual, now?.default); set(second, now?.second); for (const [s, x] of each) set(x, now?.processes?.[s.name]); told(); };
  return { value, used, put, rows: [field("用哪个服务和型号", usual, "下面没有另选的工序都用它。"),
    steps.length ? fold("steps-pick", "各道工序谁来办，逐道另选", hint("要看原页图的工序只列能看图的型号。不知道能不能看图的照样列着，用以前你要自己确认它能看。"),
      each.map(([s, x]) => field(`${s.label}${s.images ? "（要看图）" : ""}`, x)), field("复看拿不准时，换哪个型号再看一次", second)) : null, lacks] };
};
/* 同时发几件：只有花真钱的书用得着，收在折叠里。没改就不带，照书里记着的 */
export const atOnceBox = (key, now) => {
  const box = el("input", { type: "number", min: 1, max: 16, value: now ?? "", placeholder: "照默认", "data-k": key });
  return { box, value: () => (box.value.trim() && box.value !== box.defaultValue ? { at_once: Number(box.value) } : {}),
    row: fold(`${key}-fold`, "同时发几件", hint("越多越快。新开的账户每分钟额度小，写 1 或 2 不容易撞限流。"), field("同时发几件（1 到 16）", box)) };
};
export const sendsFrom = (got, plan) => {
  const by = new Map();
  for (const m of modelList(got)) {
    if (![plan.default, plan.second, ...Object.values(plan.processes || {})].includes(m.ref)) continue;
    const row = by.get(m.conn.id) || { label: m.conn.label, host: m.conn.host, protocol: m.conn.protocol, official: m.conn.official, models: [] };
    row.models.push(m.name);
    by.set(m.conn.id, row);
  }
  return [...by.values()];
};
/* 单子上写给谁，以单子里存的为准；连接表后来改过、删过也不许空着，只借它补上写法和是不是原厂 */
export const sendsOn = (got, plan, rows) => { const known = sendsFrom(got, plan); return rows.map((r) => ({ ...known.find((k) => k.host === r.host), ...r })); };
const PROTOCOLS = { anthropic: "Anthropic 写法", openai: "OpenAI 写法", gemini: "Gemini 写法", deepseek: "DeepSeek 写法" };
/* 谁会看到：第三方的把“由谁接收”写得最显眼 */
export const sendsList = (sends) => el("ul", { class: "sends-to" }, sends.map((s) => el("li", { class: s.official === false ? "third" : "" }, el("b", {}, `由 ${s.host} 接收`),
  `　${[s.label, PROTOCOLS[s.protocol] || s.protocol, `型号 ${(s.models || []).join("、")}`].filter(Boolean).join("，")}${s.official === false ? "。第三方，不是型号的原厂" : ""}`)));
export const slowPicker = () => {
  const box = choose([["0", "不等，马上回"], ["1", "每件慢 1 秒"], ["3", "每件慢 3 秒"]], { "data-k": "slow" });
  return { value: () => Number(box.value), row: field("模拟回件的快慢（想亲手试试暂停，选慢一点的）", box) };
};
/* 一项的价钱：填了价的写约多少钱；缺哪一价点名说；例价只在展开时给，不当报价 */
export const costCell = (c, unit = "Token") => (c ? el("span", { class: "cost" }, c.money?.complete ? el("b", {}, c.money.words) : null,
  el("span", {}, c.words ? c.words.replace(/^约 /, "") : `${fullText(c.low, unit)}，最多 ${fullText(c.high, unit)}`)) : "");
export const exampleFold = (key, rows) => {
  const got = rows.filter(([, c]) => c?.example);
  return got.length && !got.every(([, c]) => c.money.complete) ? fold(key, "按例价算一遍", hint(`${got[0][1].example.note}。只是假定的价，不会填进你的连接，不是报价，也不承诺实际扣这么多。`), list(got.map(([name, c]) => `${name}　${c.example.words}`))) : null;
};
export const lackWords = (costs) => {
  const missing = [...new Set(costs.flatMap((c) => (c?.money && !c.money.complete ? [c.money.words] : [])))];
  const notes = missing.map((w) => p(`${named(w)}。照样可以只按 Token 同意。`, { class: "hint" }));
  if (costs.some((c) => c?.money?.complete)) notes.unshift(hint("金额按你填的费率估算，不是厂家实扣。实际扣费看你那家服务的账单。"));
  return notes;
};
const between = ([a, z]) => (a === z ? String(a) : `${a}–${z}`);
/* 各步几件、谁来办、送不送图 */
export const stepsTable = (key, steps) => (steps?.length ? fold(key, "看各步和会发的材料", table(["哪一步", "#几件", "#约几 Token", "由谁接收", "型号", "发什么", "数的依据"], steps.map((s) => [s.step, cell("n", between(s.count)), cell("n", between(s.tokens.map(short))), s.host, named(s.model), s.sends_images ? "原页图和文字" : "只有文字", s.basis]))) : null);
export const algorithmFold = (key, split, notes) => (split || notes?.length ? fold(key, "看算法和价目依据", split ? table(["哪一项", "#约几 Token"], Object.entries(split).map(([k, v]) => [k, cell("n", between(v.map(short)))])) : null, (notes || []).map((w) => hint(`${w}。`))) : null);

/* --- 服务与钥匙 --- */
const SEES = [["true", "能看图"], ["false", "不能看图"], ["", "不知道"]];
const seesWords = (v) => v === true ? "能" : v === false ? "不能" : "不知道";
const tokenCell = (n) => cell("n", n === null || n === undefined ? "没填" : amt(n, "Token"));
const plainModel = (m) => ({ name: m.name, sees_images: m.sees_images ?? null, context_tokens: m.context_tokens ?? null,
  max_output_tokens: m.max_output_tokens ?? null, image_tokens: m.image_tokens ?? null });
/* 型号的几项说明；缺一项、因此哪一步会停，随填随写 */
const modelBoxes = (key, processes) => {
  const name = el("input", { type: "text", maxlength: 120, "data-k": `${key}-name` });
  const sees = choose(SEES.map(([v, w]) => [v, w, { selected: v === "" }]), { "data-k": `${key}-sees` });
  const text = (k, more) => el("input", { type: "text", "data-k": `${key}-${k}`, placeholder: more });
  const context = text("context", "例如 200K，不知道就空着"), most = text("most", "例如 64K，不知道就空着"), image = text("image", "例如 4784，不知道就空着");
  const lacks = el("div", { "aria-live": "polite" });
  const images = processes.filter((s) => s.images).map((s) => s.label).join("、") || "看原页图的几步";
  const told = () => lacks.replaceChildren(...[
    sees.value === "false" ? `不能看图：${images}不能用它。` : sees.value === "" ? `能不能看图还不知道：${images}用它以前，要你自己确认它看得了图。` : "",
    intOrNull(context.value) ? "" : "没填上下文：发出以前核不了装不装得下，发到用它的一步会停下。",
    intOrNull(most.value) ? "" : "没填最多输出：算不出这一发最多用多少 Token，守不住上限，发到用它的一步会停下。",
    sees.value === "false" || intOrNull(image.value) ? "" : `没填每张图最多几 Token：带页图的${images}算不出最多用量，会停下。`,
  ].filter(Boolean).map((w) => p(w, { class: "bad hint" })));
  for (const x of [sees, context, most, image]) for (const k of ["input", "carried"]) x.addEventListener(k, told);
  told();
  return { name, sees, context, most, image, told,
    value: () => ({ name: name.value.trim(), sees_images: sees.value === "" ? null : sees.value === "true",
      context_tokens: intOrNull(context.value), max_output_tokens: intOrNull(most.value), image_tokens: intOrNull(image.value) }),
    rows: [el("div", { class: "form" }, field("型号名（照服务商写的抄）", name), field("能不能看图", sees), field("上下文（一次能装几 Token）", context),
      field("最多输出几 Token", most), field("每张图最多记几 Token", image)), lacks] };
};
/* 价由读者自己填：每百万几块、哪种币、适用什么条件、哪天从哪里抄的。空着不当零，变价只影响以后 */
const PRICE = [["input", "输入"], ["output", "输出"], ["cache_read", "缓存读"], ["cache_write", "缓存写，留五分钟的"], ["cache_write_1h", "缓存写，留一小时的"]];
const ABOUT = [["currency", "币种（空着是美元 USD）"], ["conditions", "适用条件，例如“单次不超过 20 万”"], ["checked", "哪天确认的"], ["source", "从哪里抄的"]];
const rateFold = (c, m, again) => {
  const all = [...PRICE, ...ABOUT].map(([k, w]) => [k, w, el("input", { type: "text", inputmode: PRICE.some(([x]) => x === k) ? "decimal" : "text", maxlength: 120, value: m.rates?.[k] ?? "", "data-k": `${m.ref}-${k}` })]);
  const save = async (rates) => { await talk("/do", { action: "set_rates", ref: m.ref, rates }); tell(rates ? "价存下了，只用来折算参考的钱数，只影响以后。" : "价清掉了。"); again(); };
  return fold(`rate-${m.ref}`, `${m.name} 的价：${m.rates ? "已填" : "没填（不填照样能办）"}`,
    hint("每百万 Token 几块，照服务商的价目抄。空着是没填，不当作零。程序不联网查价、不换汇，也不拿钱数倒推授权。"),
    el("div", { class: "form" }, all.map(([, w, x]) => field(w, x))),
    acts(button("存下价", () => {
      const rates = Object.fromEntries(all.filter(([, , x]) => x.value.trim()).map(([k, , x]) => [k, x.value.trim()]));
      return save(Object.keys(rates).length ? rates : null);
    }), m.rates ? button("清掉", () => save(null)) : null));
};
const saveConnection = (c, models) => talk("/do", { action: "save_connection", ...(c.id ? { id: c.id } : {}), label: c.label, protocol: c.protocol, base: c.base, models });
const connectionCard = (c, got, again) => {
  const boxes = modelBoxes(c.id, got.processes || []);
  const add = fold(`add-${c.id}`, "手填一个型号，或者补上缺的几项", hint("同名的型号照这里填的换掉。"), boxes.rows,
    acts(button("存下这个型号", async () => {
      const made = boxes.value();
      if (!made.name) { tell("先写型号名。"); return; }
      await saveConnection(c, [...c.models.filter((m) => m.name !== made.name).map(plainModel), made]);
      tell("型号存下了。");
      again();
    })));
  const edit = (m) => {
    add.open = true;
    boxes.name.value = m.name;
    boxes.sees.value = m.sees_images === null || m.sees_images === undefined ? "" : String(m.sees_images);
    for (const [x, n] of [[boxes.context, m.context_tokens], [boxes.most, m.max_output_tokens], [boxes.image, m.image_tokens]]) x.value = n ?? "";
    boxes.told();
    boxes.context.focus();
  };
  return el("section", { "data-key": `c-${c.id}` }, el("h3", {}, c.label, c.official ? null : el("span", { class: "chip" }, "第三方")),
    facts(["由谁接收", el("b", {}, c.host)], ["协议", PROTOCOLS[c.protocol] || c.protocol], c.official ? null : ["地址", c.base]), keyLine(c, again),
    acts(["memory", "manager", "refused", "no_model", "unreadable"].includes(c.key_state) ? button("删掉钥匙", async () => {
      if (!await sure(`把这台电脑上存着的 ${c.label} 的钥匙删掉？\n\n删了以后，用它的书要重新填钥匙才能接着办。服务商那边的钥匙还在，要作废请去服务商的网站。`, "删掉")) return;
      const done = await talk("/do", { action: "remove_key", connection: c.id });
      tell(done.removed ? "钥匙删掉了。" : "本来就没有存着钥匙。");
      again();
    }, { class: "quiet" }) : null,
    c.official ? null : button("删掉这条连接", async () => {
      if (!await sure(`删掉连接“${c.label}”？\n\n只删这台电脑上的这条记录。在办的书带着自己那一份服务说明，但没有钥匙就发不出去。`, "删掉")) return;
      await talk("/do", { action: "remove_connection", id: c.id });
      again();
    }, { class: "quiet" })),
    c.models.length ? table(["型号", "看图", "#上下文", "#最多输出", "#每张图最多", "能力根据", ""], c.models.map((m) => [m.name, seesWords(m.sees_images),
      tokenCell(m.context_tokens), tokenCell(m.max_output_tokens), tokenCell(m.image_tokens), m.basis || "", button("改", () => edit(m), { class: "small", "aria-label": `改 ${m.name} 的说明` })])) : p("还没有型号。在下面手填一个。"),
    c.models.flatMap((m) => (m.missing || []).map((w) => p(`${m.name} 没填“${w}”，发到用它的一步会停下。点“改”补上。`, { class: "bad hint" }))),
    add, c.models.map((m) => rateFold(c, m, again)));
};
const thirdForm = (got, again) => {
  const label = el("input", { type: "text", maxlength: 60, "data-k": "third-label" });
  const protocol = choose((got.protocols || []).map((x) => [x.id, x.label]), { "data-k": "third-protocol" });
  const base = el("input", { type: "text", maxlength: 200, "data-k": "third-base", inputmode: "url", placeholder: "照服务商给的接口地址抄全" });
  const where = el("p", { class: "sends", "aria-live": "polite" });
  const boxes = modelBoxes("third", got.processes || []);
  const told = () => {
    let host = "";
    try { host = new URL(base.value.trim()).host; } catch { /* 还没写全 */ }
    where.textContent = host ? `由 ${host} 接收：用这条连接办书，原书的页图和文字会发到那里。请确认这是你信得过的接收方。` : "写好地址以后，这里写明会发到哪个域名。地址和协议存下以后不能改，要换就另加一条。";
  };
  for (const k of ["input", "carried"]) base.addEventListener(k, told);
  told();
  return el("section", { "data-key": "third" }, el("h3", {}, "加一个第三方兼容服务"),
    p("别家提供的、兼容上面某种协议的服务。钥匙在它的卡片上另填。"),
    el("div", { class: "form" }, field("叫法", label), field("协议", protocol), field("地址", base)), where, boxes.rows,
    acts(button("存下这条连接", async () => {
      const made = boxes.value();
      if (!label.value.trim() || !base.value.trim() || !made.name) { tell("叫法、地址、型号名都要写。"); return; }
      await saveConnection({ label: label.value.trim(), protocol: protocol.value, base: base.value.trim() }, [made]);
      tell("连接存下了。接着在它的卡片上填钥匙。");
      for (const x of [label, base, boxes.name, boxes.sees, boxes.context, boxes.most, boxes.image]) x.value = "";
      again();
    }, { class: "go" })));
};
VIEWS.connect = async () => {
  const turn = at.turn, back = at.back;
  const got = await lookAll("connections");
  if (!still(turn)) return;
  band(pretend(got.default_sends));
  const again = () => { if (still(turn)) VIEWS.connect().catch(fail); };
  draw(el("section", { "data-key": "what" }, el("h2", {}, "服务与钥匙"),
    p("办你自己的书要接一家模型服务，花的是你在那家账户里的钱。示例书走模拟连接，这里什么都不用填。"),
    hint("钥匙只在另开的本机窗口里填，这个网页看不到，也不会问你要。打开这一屏不会去翻找钥匙，要查哪一条就点哪一条。"),
    back ? acts(button(back === "new" ? "回到办新书" : "回到刚才那本书", () => (back === "new" ? go("new") : hooks.openBook(back)), { class: "go", "data-k": "back" })) : null),
  got.connections.map((c) => connectionCard(c, got, again)), thirdForm(got, again));
  if (got.window?.open) watchWindow(got.window.kind, again);
};

/* --- 办一本新书 --- */
const PROMISE = "原书仍在本机。按下同意发送以前，不会把书交出去。";
let way = "自己的书";
VIEWS.new = async () => {
  if (at.way) { way = at.way; at.way = null; }
  if (!lib.shelf) await hooks.loadShelf();
  const turn = at.turn, got = way === "示例" ? null : await lookAll("connections");
  if (!still(turn)) return;
  const head = [el("div", { "data-key": "title" }, el("h2", {}, "办一本新书"), way === "示例" ? null : el("p", { class: "promise" }, PROMISE)),
    parts("way", "办哪一种书", ["自己的书", "示例"], way, (w) => { way = w; VIEWS.new().catch(fail); }, "minor")];
  band(way === "示例" || pretend(sendsFrom(got, got.default_plan || {})));
  const form = way === "示例" ? [head, sampleForm()] : await ownForm(got, head);
  if (still(turn)) draw(form);
};
const freeName = (base) => {
  const taken = new Set([...lib.rows.map((r) => r.name), ...lib.shelf.opening]);
  let name = base;
  for (let n = 2; taken.has(name); n += 1) name = `${base}${n}`;
  return name;
};
const sampleForm = () => {
  const sample = choose(lib.shelf.samples.map((s) => [s.id, `${s.name}（${s.pages} 页）`]), { "data-k": "sample" }), slow = slowPicker();
  const title = el("input", { type: "text", placeholder: "可以空着，定名时再拟", maxlength: 200 }), folder = el("input", { type: "text", maxlength: 60 });
  const trial = el("input", { type: "number", min: 1, max: 1000, value: lib.shelf.trial_pages }), pages = el("input", { type: "text", placeholder: "空着就是全书；也可以写 1-3,5" });
  const chosen = () => lib.shelf.samples.find((s) => s.id === sample.value);
  const ask = () => act({ action: "open", staged: true, sample: sample.value, title: title.value, folder: folder.value, trial: Number(trial.value), pages: pages.value, slow: slow.value() });
  const follow = () => { folder.value = freeName(chosen().name); };
  sample.onchange = follow;
  follow();
  return section("sample", "", p("示例书用来看怎么办书：离线样书，回件和费用都是模拟的，不联网，不花钱。译文是写好的假译文，不是模型译的。它放进当前书库，和你自己的书一样能移出。"),
    field("看哪一本", sample), slow.row, fold("sample-more", "书名、试读几页、范围", field("中文书名", title), field("放进书架，新文件夹叫什么", folder), field("先试读几页", trial), field("准翻看的范围", pages)),
    acts(button("先试读，再看单子", ask, { class: "go" })));
};

const missingNumbers = (names) => {
  const nums = names.map((n) => Number((n.replace(/\.[^.]+$/, "").match(/(\d+)(?!.*\d)/) || [])[1])).filter(Number.isFinite);
  if (nums.length !== names.length || nums.length < 3) return [];
  const have = new Set(nums), out = [];
  for (let n = Math.min(...nums); n < Math.max(...nums) && out.length < 20; n += 1) if (!have.has(n)) out.push(n);
  return out;
};
const reorderFold = (file, again) => {
  let order = file.names.map((_, k) => k);
  const box = el("ol", { class: "order" });
  const send = button("照这个次序排", async () => { const got = await talk("/do", { action: "reorder_source", pdf: file.id, order }); tell(got.said); again(); }, { class: "go", disabled: true });
  const lay = (focus) => {
    box.replaceChildren(...order.map((k, i) => el("li", {}, el("span", {}, `${i + 1}　${file.names[k]}`), button("↑", () => move(i, -1), { class: "small", disabled: !i, "aria-label": `${file.names[k]} 往前挪` }), button("↓", () => move(i, 1), { class: "small", disabled: i === order.length - 1, "aria-label": `${file.names[k]} 往后挪` }))));
    send.disabled = order.every((k, i) => k === i);
    if (focus !== undefined) box.children[focus]?.querySelector("button:not(:disabled)")?.focus();
  };
  const move = (i, by) => { const next = order.slice(); [next[i], next[i + by]] = [next[i + by], next[i]]; order = next; lay(i + by); };
  lay();
  return fold("order", "页序不对，重排这组图片", acts(button("整组倒过来", () => { order = order.slice().reverse(); lay(); }, { class: "small" })), box, acts(send));
};
const pagesOf = (text, count) => {
  const out = new Set();
  for (const part of text.replace(/，/g, ",").split(",").map((x) => x.trim()).filter(Boolean)) {
    const m = part.match(/^(\d+)(?:-(\d+))?$/);
    if (!m) return null;
    for (let n = Number(m[1]); n <= Number(m[2] || m[1]) && n <= count + 1; n += 1) out.add(n);
  }
  return [...out].sort((a, b) => a - b);
};
const ownForm = async (got, head) => {
  const file = got.picked, turn = at.turn;
  const again = () => { if (still(turn)) VIEWS.new().catch(fail); };
  if (got.window?.open) watchWindow(got.window.kind, again);
  const pick = (many) => openWindow({ action: "pick_source", many }, again);
  const picks = (first) => acts(button(file ? "换一份文件" : "选一份文件", () => pick(false), { class: first ? "go" : "", "data-k": "pick" }), button("选一组图片", () => pick(true), { "data-k": "pick-many" }));
  if (!file) {
    return [head, faultSpot(again), section("own", "一、放进来", p("一份文件（PDF、图片、TXT、DOCX、EPUB），或者一组按页拍扫的图片。选好以后先在这台电脑上看页序和价钱，不联网。"), picks(true),
      hint("有密码的、带版权保护的、缺图的、里面有排不出来的东西的，会当场说明为什么办不了，下一步怎么办。")), firstTime()];
  }
  head = [head, faultSpot(again)];
  return openingForm({ ...file, ask: { pdf: file.id }, src: (no, small) => `/picked?id=${encodeURIComponent(file.id)}&no=${no}${small ? "&small=1" : ""}` }, got, {}, { again, head, picks: picks(false) });
};
/* 先收进书房的那一本：同一张第一屏，照当时选的摆；原件已经在书里，不用再点选 */
export const heldForm = async (b) => {
  const who = { book: b.name, book_id: b.book_id }, got = await lookAll("connections"), first = await lookAll("opening_deal", { ...who, plan: got.default_plan });
  const was = first.draft || {}, file = { name: b.title || first.name, generated: ["epub", "docx", "txt"].includes(first.format), pages: first.pages, format: first.format, ask: who, held: true, src: (no) => `/page?name=${encodeURIComponent(b.name)}&id=${encodeURIComponent(b.book_id)}&no=${no}` };
  const mine = { plan: was.plan, pages: was.pages || "", trial: was.trial_pages ? pagesOf(was.trial_pages, first.pages) : undefined, tryIt: was.try_translate };
  return openingForm(file, got, mine, { again: () => hooks.reload(), head: p(PROMISE, { class: "promise" }), picks: null });
};
/* was 是没填过时摆的初值；读者填的由草稿记着，走开再回来照原样摆 */
const openingForm = async (file, got, was, { again, head, picks }) => {
  const turn = at.turn, draft = await openDraft("opening", file.ask, `“${file.name}”的首次委托`);
  const base = file.name.replace(/\.[^.]+$/, "").replace(/[<>:"/\\|?*]/g, " ").replace(/^[. ]+|[. ]+$/g, "").slice(0, 40) || "新书";
  const text = (k, value, props = {}) => el("input", { type: "text", value, "data-k": k, ...props });
  const title = text("title", "", { maxlength: 200, placeholder: "可以空着，读完书再定" }), folder = text("folder", freeName(base), { maxlength: 60 });
  const pages = text("pages", was.pages || "", { placeholder: `空着就是全部 ${file.pages} 页；也可以写 1-3,5` });
  const picker = trialPicker(file, { chosen: was.trial, range: () => pages.value, changed: () => { if (!picker.touched()) draft.rebase(); changed(); } }), picked = picker.value;
  const cap = text("cap", "", { "aria-describedby": "cap-said", placeholder: "如 800K" }), capSaid = el("small", { id: "cap-said" });
  const try_ = tick([el("b", {}, "再给我中文样稿"), "　另计，最多发一次"], { "data-k": "try-translate", checked: Boolean(was.tryIt) });
  const once = atOnceBox("new-once");
  const lead = el("div", { class: "pricehead" }), prices = el("div"), rows = el("div", { "aria-live": "polite" }), adopt = el("span"), fit = el("div"), sends = el("div", { class: "sends" }), out = el("div"), brief = el("span", {}), warn = el("div", { "aria-live": "polite" }), sum = el("div");
  const where = () => ({ title: title.value, ...(file.held ? {} : { folder: folder.value }) });
  const agree = button("同意发送，办到试读为止", () => draft.sign(async (more) => await guard.agree() && act({ action: "sign", sheet: "opening", token: latest.token, ...asked(), ...where(), ...once.value(), ...more })), { class: "pay", disabled: true, "data-k": "start" });
  const keep = file.held ? null : button("先收进书房", () => draft.sign((more) => { const { cap: _, money: _m, ...rest } = asked(); return act({ action: "sign", sheet: "opening", hold: true, ...rest, ...where(), ...more }, "收进书房了，什么都没有发。"); }), { "data-k": "hold" });
  const plan = planFields(got, was.plan || got.default_plan || { default: "", processes: {}, second: "" }, () => changed());
  const asked = () => ({ ...file.ask, pages: pages.value, trial_pages: picked(), plan: plan.value(), try_translate: try_.box.checked, cap: cap.value.trim() ? capRead(cap.value, "Token") : "", ...guard.ask() });
  let count = 0, timer = 0, latest = null, unfit = "", odd = [];
  const keys = keyGate({ again, all: true }), ready = () => keys.used().length > 0 && !keys.why();
  const showSends = () => { const rows_ = sendsFrom(got, plan.value()); band(pretend(rows_)); sends.replaceChildren(el("h4", {}, "发给谁"), rows_.length ? sendsList(rows_) : p("还没有选服务。"));
    keys.lay(plan.value(), got); };
  const capSays = () => {
    const most = capRead(cap.value, "Token"), fine = /^\d+$/.test(most) && Number(most) > 0, e = latest, why = [picker.why(), draft.why(), e && guard.why(), unfit].filter(Boolean);
    capSaid.textContent = !cap.value.trim() ? (e ? `建议 ${fullText(e.cap.suggest, "Token")}，确认以前不生效。` : "") : fine ? `就是 ${whole(Number(most))} Token，只管这一步，后面另定。` : "写得还不对，要写一个整数。";
    agree.disabled = !e?.can_sign || !ready() || why.length > 0;
    if (keep) keep.disabled = ["failed", "clash", "broken"].includes(draft.mode());
    warn.replaceChildren(...[...odd, ...why, e && e.cap.asked && e.cap.asked < e.early.low ? "写的比前期约要用的还低，多半办到一半就停下问你。" : "",
      e && !ready() ? `${keys.why() || "还没有选服务。"}照样能看价、先收进书房。` : "", e && !e.can_sign && !why.length && e.why_not[0] ? `${named(e.why_not[0])}。` : ""].filter(Boolean).map((w) => p(w, { class: "bad" })));
  };
  const costWords = (c) => `${c.words.replace(/^约 /, "")}${c.money.complete ? `，${c.money.words}` : ""}`;
  const told = (given) => {
    const { x: e, words, stop } = sound("opening", given);
    [latest, odd] = [stop ? null : e, words];
    if (stop) { capSays(); return; }
    const extra = e.try_translate.cost, names = [["照录和核对原文", e.early], ["试译", extra], ["整本办完粗估", e.whole]];
    lead.replaceChildren(el("b", {}, "先看看这本书"), el("span", {}, `${file.pages} ${file.generated ? "个生成页" : "页"} · ${e.trial.words}`));
    const ways = trialWays(e, try_.row);
    prices.replaceChildren(...flat(ways.prices));
    rows.replaceChildren(...flat([ways.words,
      fold("why-try", "为什么会再译", list(e.try_translate.why), p("一模一样的才沿用，沿用的也照样校对、通读。")),
      el("div", { class: "priceline total" }, el("span", {}, "整本办完粗估，含前面这一步"), costCell(e.whole)),
      lackWords(names.map(([, c]) => c)), exampleFold("example-open", names), stepsTable("open-steps", e.steps),
      algorithmFold("how-open", e.early_split, e.money_notes), e.unknown.length ? fold("unknown-open", "现在还不知道的", list(e.unknown)) : null]));
    adopt.replaceChildren(...(e.cap.asked === e.cap.suggest ? [] : [button("采用建议", () => { cap.value = capText(e.cap.suggest, "Token"); cap.dispatchEvent(new Event("input")); cap.focus(); }, { class: "small", "data-k": "adopt" })]));
    const line = (name, words, cls = "") => el("dl", { class: `signline ${cls}`.trim() }, el("dt", {}, name), el("dd", {}, words));
    const sumMoney = (c) => el("span", {}, c.money.complete ? el("b", {}, c.money.words) : null, c.money.complete ? "　" : null, c.words.replace(/^约 /, ""));
    const to = e.sends_to || [];
    sum.replaceChildren(line("发给", to.map((s) => s.host).join("、") || "还没有选", sendsFrom(got, plan.value()).some((s) => s.official === false) ? "third" : ""), line("这一步，到试读为止", sumMoney(e.early)), ...(try_.box.checked ? [line("中文样稿，另加", sumMoney(extra))] : []), line("金额保护", el("b", {}, guardWords(e.money))), line("整本粗估，含这一步", costWords(e.whole), "whole"));
    brief.replaceChildren(`前期约 ${costWords(e.early)}`);
    out.replaceChildren(...flat([goesOut(e.goes_out)]));  // 识书先看哪几页、照录哪几页、只送去看的哪几页
    guard.lay(e.money);
    draft.compare([["办哪些页", spans(e.allowed)], ["试读哪几页", picked() || "识书以后再挑"], ["试译", try_.box.checked ? "要" : "不要"], ["中文书名", title.value.trim() || "没有定"], ["服务和型号", planWords(plan.value())], ["前期预计", costWords(e.early)], ["整本粗估", costWords(e.whole)],
      ["Token 上限", e.cap.asked ? fullText(e.cap.asked, "Token") : "没有写"], ["金额保护", guardWords(e.money)]]);
    capSays();
  };
  const estimate = async () => {
    const mine = count;
    try {
      const e = await lookAll("opening_deal", { ...asked(), ...where() });
      if (still(turn) && mine === count) told(e);
    } catch (x) { if (still(turn) && mine === count) { latest = null; odd = [x.message]; capSays(); if (x.closed) fail(x); } }
  };
  /* 能不能办完另外问：问不出来照样看价，只是弄清以前不能签 */
  const fits = async () => {
    const mine = count, made = await lookAll("fit", { ...file.ask, pages: pages.value, plan: plan.value() }).then(fitView, (x) => ({ stop: true, nodes: [p(x.message, { class: "hint" })] }));
    if (!still(turn) || mine !== count) return;
    fit.replaceChildren(...flat(made.nodes));
    unfit = made.stop ? "“能不能办完”没有算出来，看第三节。算出来以前不能签。" : "";
    capSays();
  };
  /* 改了什么就等新的数回来才能同意；晚到的旧数不要 */
  const changed = () => {
    count += 1;
    latest = null;
    odd = [];
    draft.note();
    capSays();
    showSends();
    clearTimeout(timer);
    timer = setTimeout(() => { if (still(turn)) { fits(); estimate(); } }, 300);
  };
  const guard = guardForm("open", changed);
  changed.quiet = () => capSays();
  pages.addEventListener("change", picker.rescan);  // 范围改了，推荐的跟着换；读者自己挑过的不动
  for (const e of ["input", "carried"]) {
    for (const x of [pages, folder, title, cap, once.box]) x.addEventListener(e, () => changed());
  }
  for (const e of ["change", "carried"]) try_.box.addEventListener(e, () => changed());
  const box = (k, name, x) => ({ k, name, raw: () => x.value, put: (v) => { x.value = v ?? ""; } });
  draft.bind([box("pages", "可以给它翻看的页", pages), { k: "trial_pages", name: "试读哪几页", raw: picker.raw, put: (v) => picker.put(v ?? ""), say: (v) => v.trim() || (picker.later() ? "识书以后再挑" : "照推荐的") }, { k: "trial_later", name: "识书以后再挑试读页", raw: picker.later, put: (v) => { if (v) picker.put("", true); } },
    { k: "try_translate", name: "试译", raw: () => try_.box.checked, put: (v) => { try_.box.checked = Boolean(v); } }, box("title", "中文书名", title), ...(file.held ? [] : [box("folder", "放进哪个文件夹", folder)]),
    { k: "plan", name: "服务和型号", raw: plan.value, put: plan.put }, box("cap", "累计最多用（Token）", cap), box("at_once", "同时发几件", once.box), ...guard.fields], { changed, ready: () => capSays() });
  changed();
  const gaps = missingNumbers(file.names || []), lying = file.lying || [];
  const price = el("aside", { "data-key": "price", "data-book": file.held ? null : file.ask.pdf, class: "price", "aria-label": "价钱单" }, el("details", { class: "pricebar", open: innerWidth >= 1100, "data-k": "pricebar" }, el("summary", {}, el("b", {}, "价钱单　"), brief),
    lead, prices, guard.node, sends, out, p("本次只准办到试读结束。往下办多少，看过再另定。"), rows, el("div", { class: "payfoot" }, sum, el("label", { class: "capline" }, el("span", {}, "最多用 Token"), cap, adopt), capSaid, warn, acts(agree, keep))));
  return [el("div", { "data-key": "own", "data-book": file.held ? null : file.ask.pdf, class: "withside" }, el("div", { class: "steps-col", oninput: (e) => { if (e.target.dataset.k === "trial") draft.note(); } }, head, draft.node,
    section("one", "一、看清原件", facts(["哪一份", file.name, "big"], ["格式", formatWords(file.format)], ["共", file.generated ? `${file.pages} 个生成页` : `${file.pages} 页，第 1 页到第 ${file.pages} 页`]),
      file.generated ? p("这种文件原本没有固定页面，页面是程序在本机排出来的，成品里写“第几个生成页”。", { class: "hint" }) : null, file.notes?.length ? list(file.notes) : null,
      gaps.length ? p(`文件名里跳过了 ${gaps.join("、")}，看看是不是缺页。`, { class: "bad" }) : null,
      lying.length ? hint(`第 ${spans(lying)} 页是横着的。方向不对请先在看图软件里转正，再选一次。`) : null,
      hint("对一对首末两页、页序和方向。缺页、倒页、重页请先补好再选。"), picker.node, file.names?.length > 1 ? reorderFold(file, again) : null, picks,
      el("div", { class: "form" }, field("可以给它翻看的页", pages, "没有写进来的页不抄不译；范围两头紧挨着的页，核对接缝和对校时会把页图发去看。"))),
    section("two", "二、选谁来看", plan.rows, keys.node, once.row, acts(button("去“服务与钥匙”", () => go("connect", null, null, "", { back: "new" }), { class: "quiet", "data-k": "connect" }))),
    section("three", "三、能不能办完", fit),
    section("four", "四、书名和放处", el("div", { class: "form" }, field("中文书名", title, "你给了就照用。"), file.held ? null : field("放进书架，新文件夹叫什么", folder)))), price)];
};
