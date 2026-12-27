/* 翻译新书的第一屏（全在本机，确认发送以前什么都不发）、TXT 两种读法、示例书、模型服务。 */
import { $, VIEWS, act, acts, amt, amtText, askSend, at, band, button, capCheck, capText, cell, choose, draw, el, fail, facts, field, fold, formatWords, fullText, go, hint, hooks, lib, list,
  lookAll, main, named, openWindow, p, parts, pretend, section, short, spans, still, sure, table, talk, tell, tick, watchWindow, whole, wrong, flat } from "./workbench_base.js";
import { advicePanel, cachePick, renew } from "./workbench_deal.js";
import { openDraft, planWords } from "./workbench_draft.js";
import { faultSpot } from "./workbench_fault.js";
import { firstTime } from "./workbench_help.js";
import { fitView, goesOut, guardForm, guardWords, sound } from "./workbench_money.js";
import { trialPicker, trialWays } from "./workbench_trial.js";

export const usdWords = (usd) => usd ? `按所填费率估算：${usd}。不是实际扣费，实际扣费以服务商账单为准` : "";

/* --- 服务和模型 --- */
export const modelList = (got) => (got?.connections || []).flatMap((c) => c.models.map((m) => ({ ...m, conn: c })));
export const modelWords = (m) => `${m.conn.label}：${m.name}${m.sees_images === null || m.sees_images === undefined ? "（能不能看图未知）" : m.sees_images ? "" : "（不能看图）"}`;
/* 连接现在怎样、下一步能点什么，都照后台说的摆。没查过就是没查过，不当成已经能用 */
const STATES = { unchecked: "尚未检查这条连接", none: "未填写 API 密钥", memory: "本机已有 API 密钥，尚未向服务商验证", manager: "本机已有 API 密钥，尚未向服务商验证", refused: "API 密钥失效", unreadable: "API 密钥无法读取", no_model: "模型没有权限" };
const TOLD_MORE = ["refused", "unreadable", "no_model"];  // 这几种后台另说了是谁拒的、什么时候
const keyLine = (c, again) => {
  const had = c.last_ok && c.ready, title = c.key_state === "refused" && c.expired ? "API 密钥已过期" : had ? "本机已有 API 密钥" : STATES[c.key_state] || c.key_status;
  const run = { check_key: async () => { await talk("/do", { action: "check_key", connection: c.id }); again(); }, fill_key: () => openWindow({ action: "fill_key", connection: c.id }, again),
    choose: () => { const x = $('[data-k="plan-default"]'); if (x) { x.scrollIntoView({ block: "center" }); x.focus(); } else go("new"); } };
  return el("div", { class: `keyline${c.ready ? " fine" : ""}` }, p([el("b", {}, title), had ? `。上次用同一份配置成功是 ${c.last_ok}` : TOLD_MORE.includes(c.key_state) && c.key_status ? `。${c.key_status}` : ""]),
    c.ready ? hint(c.key_state === "memory" ? "仅本次使用，关闭工作台后需要重新填写。" : "", "可以确认首次发送。这里的检查不联系服务商。") : null,
    acts(c.next.map((x) => button(x.words, run[x.do], { "data-k": `${x.do}-${c.id}`, "aria-label": `${x.words}：${c.label}` })), c.ready ? button("更换 API 密钥", run.fill_key, { "data-k": `key-${c.id}`, class: "quiet", "aria-label": `更换 API 密钥：${c.label}` }) : null),
    c.next.filter((x) => x.note).map((x) => hint(`${x.words}：${x.note}。`)));
};
/* 用到的每条连接都要确知本机有密钥，才许发送；没查过的不当成有。凡是会发送的单子共用这一块：写明状态，就地能查、能填。
   again 是查过以后做什么，不给就只把状态重取一遍；all 是连办好的也摆。连接表里已经没有的，由后台去说 */
export const planRefs = (plan) => [...new Set([plan?.default, plan?.second, ...Object.values(plan?.processes || {})].filter(Boolean))];
export const keyGate = ({ changed = () => {}, again = null, all = false } = {}) => {
  const node = el("div", { class: "keys" }), turn = at.turn;
  let refs = [], got = lib.connections;
  const used = () => (got?.connections || []).filter((c) => c.models.some((m) => refs.includes(m.ref)));
  const take = async () => { const now = await lookAll("connections"); if (still(turn)) { got = now; draw_(); changed(); } };
  const draw_ = () => node.replaceChildren(...used().filter((c) => all || !c.ready).map((c) => el("div", {}, el("h4", {}, all ? c.label : `${c.label}的 API 密钥`), keyLine(c, again || (() => take().catch(fail))))));
  return { node, used, take, lay: (plan, now) => { refs = planRefs(plan); if (now) got = now; draw_(); },
    why: () => { const lacks = used().filter((c) => !c.ready); return lacks.length ? `还没有确认本机有“${lacks.map((c) => c.label).join("”“")}”的 API 密钥，请先在${all ? "“使用的模型”里" : "这里"}检查或填写，完成以前不能确认发送。` : ""; } };
};
const options = (models, now, first) => {
  const rows = models.map((m) => [m.ref, modelWords(m), { selected: m.ref === now }]);
  if (now && !models.some((m) => m.ref === now)) rows.unshift([now, `${now}（本机已没有这个模型）`, { selected: true }]);
  return first ? [["", first], ...rows] : rows;
};
/* 默认一个模型，逐工序另选折叠着；看图的工序不列看不了图的。缺什么当场写出来 */
export const planFields = (got, plan, changed) => {
  const all = modelList(got), seeing = all.filter((m) => m.sees_images !== false), steps = got.processes || [];
  const usual = choose(options(seeing, plan.default, plan.default ? null : "请选一个"), { "data-k": "plan-default" });
  const each = steps.map((s) => [s, choose(options(s.images ? seeing : all, plan.processes?.[s.name] || "", "与默认相同"), { "data-k": `plan-${s.name}` })]);
  const second = choose(options(seeing, plan.second || "", "不另用"), { "data-k": "plan-second" });
  const lacks = el("div", { "aria-live": "polite" });
  const value = () => ({ default: usual.value, processes: Object.fromEntries(each.filter(([, x]) => x.value).map(([s, x]) => [s.name, x.value])), second: second.value });
  const used = () => { const now = value(); return [...new Set([now.default, ...Object.values(now.processes), now.second].filter(Boolean))]; };
  const told = () => lacks.replaceChildren(...used().flatMap((ref) => {
    const m = all.find((x) => x.ref === ref);
    return m ? (m.missing || []).map((w) => p(`${modelWords(m)} 没有填写“${w}”，办到用它的一步会停下。`, { class: "bad" })) : [p(`${ref}：本机已没有这个模型。`, { class: "bad" })];
  }));
  for (const x of [usual, second, ...each.map(([, x]) => x)]) for (const e of ["input", "carried"]) x.addEventListener(e, () => { told(); changed(); });
  told();
  /* 摆回先前选的；连接表里已经没有的照样列着，不悄悄换成别的 */
  const set = (x, ref) => { if (ref && !Array.from(x.options).some((o) => o.value === ref)) x.append(el("option", { value: ref }, `${ref}（本机已没有这个模型）`)); x.value = ref || ""; };
  const put = (now) => { set(usual, now?.default); set(second, now?.second); for (const [s, x] of each) set(x, now?.processes?.[s.name]); told(); };
  return { value, used, put, rows: [field("默认使用的模型", usual, "没有另选的工序都用它。"),
    steps.length ? fold("steps-pick", "逐道工序另选模型", hint("需要看原页图的工序不列不能看图的模型；能否看图未知的仍列出，使用前请自行确认。"),
      each.map(([s, x]) => field(`${s.label}${s.images ? "（需要看图）" : ""}`, x)), field("复看拿不准时换用的模型", second)) : null, lacks] };
};
/* 同时发几件：只有花真钱的书用得着，收在折叠里。没改就不带，照书里记着的；写错的当场说，由后台拒收 */
export const atOnceBox = (key, now) => {
  const box = el("input", { type: "number", min: 1, max: 16, value: now ?? "", placeholder: "默认", "data-k": key });
  box.addEventListener("input", () => wrong(box, box.validity.badInput || (box.value && !/^([1-9]|1[0-6])$/.test(box.value)) ? "请填写 1 到 16 的整数" : ""));
  return { box, value: () => (box.value.trim() && box.value !== box.defaultValue ? { at_once: Number(box.value) } : {}),
    row: fold(`${key}-fold`, "同时发送的请求数", hint("越多越快，停止发送时在途的请求也越多。新开的账户每分钟额度较小，填 1 或 2 不容易被限流。"), field("同时发送几项（1 到 16）", box)) };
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
const PROTOCOLS = { anthropic: "Anthropic 协议", openai: "OpenAI 协议", gemini: "Gemini 协议", deepseek: "DeepSeek 协议" };
/* 谁会看到：第三方的把“由谁接收”写得最显眼 */
export const sendsList = (sends) => el("ul", { class: "sends-to" }, sends.map((s) => el("li", { class: s.official === false ? "third" : "" }, el("b", {}, `由 ${s.host} 接收`),
  `　${[s.label, PROTOCOLS[s.protocol] || s.protocol, `模型 ${(s.models || []).join("、")}`].filter(Boolean).join("，")}${s.official === false ? "。第三方，不是原厂" : ""}`)));
export const slowPicker = () => {
  const box = choose([["0", "不等待"], ["1", "每项 1 秒"], ["3", "每项 3 秒"]], { "data-k": "slow" });
  return { value: () => Number(box.value), row: field("模拟响应的快慢", box) };
};
/* 一项的费用：填了费率的写约多少钱；缺哪一档点名说；例价只在展开时给，不当报价 */
export const costCell = (c, unit = "Token") => (c ? el("span", { class: "cost" }, c.money?.complete ? el("b", {}, c.money.words) : null,
  el("span", {}, c.words ? c.words.replace(/^约 /, "") : `${amtText(c.low, unit)}，最多 ${amtText(c.high, unit)}`)) : "");
/* 发送确认里的费用：没填全费率的写明未知和缺什么，不拿 Token 数顶 */
export const costSaid = (c) => (!c ? "未知" : c.money?.complete ? `${c.money.words}（${c.words}），按所填费率估算，实际扣费以服务商账单为准` : `未知。${c.money?.words ? `${named(c.money.words)}。` : "没有费率。"}预计用量${c.words}`);
export const exampleFold = (key, rows) => {
  const got = rows.filter(([, c]) => c?.example);
  return got.length && !got.every(([, c]) => c.money.complete) ? fold(key, "按示例费率试算", hint(`${got[0][1].example.note}。这是假定的费率，不是报价，也不代表实际扣费。`), list(got.map(([name, c]) => `${name}　${c.example.words}`))) : null;
};
export const lackWords = (costs) => {
  const missing = [...new Set(costs.flatMap((c) => (c?.money && !c.money.complete ? [c.money.words] : [])))];
  const notes = missing.map((w) => p(`费用未知：${named(w)}。可以只按 Token 上限确认。`, { class: "hint" }));
  if (costs.some((c) => c?.money?.complete)) notes.unshift(hint("金额按所填费率估算，不是实际扣费，实际扣费以服务商账单为准。"));
  return notes;
};
const between = ([a, z]) => (a === z ? String(a) : `${a}–${z}`);
/* 各步几件、谁来办、送不送图 */
export const stepsTable = (key, steps) => (steps?.length ? fold(key, "各步的请求数和发送内容", table(["工序", "#请求数", "#Token（估算）", "接收方", "模型", "发送内容", "估算依据"], steps.map((s) => [s.step, cell("n", between(s.count)), cell("n", between(s.tokens.map(short))), s.host, named(s.model), s.sends_images ? "原页图和文字" : "仅文字", s.basis]))) : null);
export const algorithmFold = (key, split, notes) => (split || notes?.length ? fold(key, "费用计算说明", split ? table(["项目", "#Token（估算）"], Object.entries(split).map(([k, v]) => [k, cell("n", between(v.map(short)))])) : null, (notes || []).map((w) => hint(`${w}。`))) : null);

/* --- 模型服务 --- */
const SEES = [["true", "能看图"], ["false", "不能看图"], ["", "未知"]];
const seesWords = (v) => v === true ? "能" : v === false ? "不能" : "未知";
const tokenCell = (n) => cell("n", n === null || n === undefined ? "未知" : amt(n, "Token"));
const plainModel = (m) => ({ name: m.name, sees_images: m.sees_images ?? null, context_tokens: m.context_tokens ?? null,
  max_output_tokens: m.max_output_tokens ?? null, image_tokens: m.image_tokens ?? null });
/* 容量那几格：空着是未知；写错的说出错在哪，不当成没填，也不替读者改数 */
const sizeCheck = (text) => {
  const got = text.trim() ? capCheck(text) : { value: null };
  return got.error ? { error: got.error.replace("上限必须", "必须") } : got.value >= 1e9 ? { error: "数值太大，要小于 1,000,000,000" } : got;
};
/* 模型的几项资料；缺一项、因此哪一步会停，随填随写 */
const modelBoxes = (key, processes) => {
  const name = el("input", { type: "text", maxlength: 120, "data-k": `${key}-name` });
  const sees = choose(SEES.map(([v, w]) => [v, w, { selected: v === "" }]), { "data-k": `${key}-sees` });
  const text = (k, more) => el("input", { type: "text", "data-k": `${key}-${k}`, placeholder: more });
  const context = text("context", "例如 200K，未知就空着"), most = text("most", "例如 64K，未知就空着"), image = text("image", "例如 4784，未知就空着"), sizes = [context, most, image];
  const lacks = el("div", { "aria-live": "polite" });
  const images = processes.filter((s) => s.images).map((s) => s.label).join("、") || "需要看原页图的工序";
  const told = () => {
    for (const x of sizes) wrong(x, sizeCheck(x.value).error || "");
    lacks.replaceChildren(...[
      sees.value === "false" ? `不能看图：${images}不能用它。` : sees.value === "" ? `能否看图未知：用于${images}以前，请自行确认。` : "",
      context.value.trim() ? "" : "没有填写上下文：无法核对能否装下，办到用它的一步会停下。",
      most.value.trim() ? "" : "没有填写最多输出：算不出最高用量，办到用它的一步会停下。",
      sees.value === "false" || image.value.trim() ? "" : `没有填写每张图最多几 Token：带页图的${images}算不出最高用量，会停下。`,
    ].filter(Boolean).map((w) => p(w, { class: "bad hint" })));
  };
  for (const x of [sees, ...sizes]) for (const k of ["input", "carried"]) x.addEventListener(k, told);
  name.addEventListener("input", () => { if (name.value.trim()) wrong(name, ""); });
  told();
  return { name, sees, context, most, image, told,
    /* 存以前核一遍：头一个不行的格子，原因写在它下面；都行是空 */
    bad: () => {
      const none = !name.value.trim();
      wrong(name, none ? "请填写模型名称" : "");
      told();
      return none ? name : sizes.find((x) => sizeCheck(x.value).error) || null;
    },
    clear: () => { for (const x of [name, sees, ...sizes]) x.value = ""; told(); },
    value: () => ({ name: name.value.trim(), sees_images: sees.value === "" ? null : sees.value === "true",
      context_tokens: sizeCheck(context.value).value, max_output_tokens: sizeCheck(most.value).value, image_tokens: sizeCheck(image.value).value }),
    rows: [el("div", { class: "form" }, field("模型名称（与服务商写的一致）", name), field("能不能看图", sees), field("上下文（一次能装几 Token）", context),
      field("最多输出几 Token", most), field("每张图最多记几 Token", image)), lacks] };
};
/* 费率由读者自己填：每百万几块、哪种币、适用什么条件、哪天从哪里抄的。空着不当零。
   费率、能力、缓存条件都记进签过的单子：以后变了，在办的书下一件发出以前会停下等重新确认 */
const PRICE = [["input", "输入价"], ["output", "输出价"], ["cache_read", "缓存读价"], ["cache_write", "缓存写价（五分钟）"], ["cache_write_1h", "缓存写价（一小时）"]];
const ABOUT = [["currency", "币种（空着是美元 USD）"], ["conditions", "适用条件，例如“单次不超过 20 万”"], ["checked", "核对日期"], ["source", "来源"]];
const bareName = (w) => w.replace(/[价（）()]/g, "");
const rateWrong = (k, text) => (!text ? "" : PRICE.some(([x]) => x === k) ? (/^\d{1,6}(\.\d{1,8})?$/.test(text) ? "" : "请填写不带符号的数字，例如 3 或 0.25")
  : k === "currency" && !/^[A-Za-z]{3}$/.test(text) ? "请填写三个字母，例如 USD、CNY" : "");
const WITH_CACHE = [["", "未知"], ["true", "能"], ["false", "不能"]];
const tri = (v) => v === true ? "true" : v === false ? "false" : "";
const untri = (v) => v === "" ? null : v === "true";
const pickOne = (rows, now, key) => choose(rows.map(([v, w]) => [v, w, { selected: v === now }]), { "data-k": key });
const priceBox = (now, key) => el("input", { type: "text", inputmode: "decimal", maxlength: 120, value: now ?? "", "data-k": key });
const watched = (boxes) => { for (const [k, x] of boxes) for (const e of ["input", "carried"]) x.addEventListener(e, () => wrong(x, rateWrong(k, x.value.trim()))); };
/* 批处理价和阶梯价：和上面几格一起由“保存费率”存。阶梯每档一组，末尾总留一组空的好再添一档 */
const moreRates = (m) => {
  const batch = PRICE.map(([k, w]) => [k, w, priceBox(m.rates?.batch?.[k], `${m.ref}-batch-${k}`)]);
  const stack = pickOne(WITH_CACHE, tri(m.rates?.batch?.with_cache), `${m.ref}-batch-cache`);
  const tiers = [...(m.rates?.tiers || []), {}].map((t, i) => ({
    above: el("input", { type: "text", inputmode: "numeric", maxlength: 12, value: t.above ?? "", "data-k": `${m.ref}-tier${i}-above` }),
    prices: PRICE.map(([k, w]) => [k, w, priceBox(t[k], `${m.ref}-tier${i}-${k}`)]) }));
  watched([...batch, ...tiers.flatMap((t) => t.prices)].map(([k, , x]) => [k, x]));
  const filled = (rows) => Object.fromEntries(rows.filter(([, , x]) => x.value.trim()).map(([k, , x]) => [k, x.value.trim()]));
  return {
    /* 头一个写错的格子和原因；都对是空 */
    bad: () => {
      for (const [k, , x] of [...batch, ...tiers.flatMap((t) => t.prices)]) if (rateWrong(k, x.value.trim())) return [x, rateWrong(k, x.value.trim())];
      if (stack.value && !Object.keys(filled(batch)).length) return [batch[0][2], "还没有填写批处理价"];
      for (const t of tiers) {
        const above = t.above.value.trim(), got = Object.keys(filled(t.prices)).length;
        if ((above || got) && !/^[1-9]\d{0,11}$/.test(above)) return [t.above, "请填写正整数：整件总输入超过多少 Token"];
        if (above && !got) return [t.prices[0][2], "这一档至少填一项价"];
      }
      return null;
    },
    value: () => {
      const price = filled(batch), steps = tiers.filter((t) => t.above.value.trim()).map((t) => ({ above: Number(t.above.value.trim()), ...filled(t.prices) }));
      /* 原来没有、现在也没填的就不带；带空是清掉原有的 */
      return { ...(Object.keys(price).length ? { batch: { ...price, with_cache: untri(stack.value) } } : m.rates?.batch ? { batch: null } : {}),
        ...(steps.length ? { tiers: steps } : m.rates?.tiers ? { tiers: null } : {}) };
    },
    zero: () => [...batch, ...tiers.flatMap((t) => t.prices)].some(([, , x]) => x.value.trim() && !Number(x.value.trim())),
    node: fold(`more-${m.ref}`, `批处理价和阶梯价：${m.rates?.batch ? "已填批处理价" : "批处理价未填"}`,
      hint("先填上面的即时价。批处理价没填就是费用未知，不会按即时价打折代替；启用金额保护时缺批处理价，不能选批处理。"),
      el("div", { class: "form" }, batch.map(([, w, x]) => field(`批处理${w}`, x)), field("批处理折扣能否与缓存叠加", stack)),
      hint("阶梯价：总输入超过某个 Token 数时，整件改用这一档的价格。从小到大填写，一组全部清空就是删除这一档。"),
      tiers.map((t, i) => el("div", { class: "form" }, field(`第 ${i + 1} 档：总输入超过几 Token`, t.above), t.prices.map(([, w, x]) => field(w, x))))),
  };
};
const CACHE_WAYS = [["", "未知"], ["marker", "需要写标记"], ["auto", "服务商自动缓存"], ["none", "没有缓存"]];
const HAS_BATCH = [["", "未知"], ["true", "有批处理"], ["false", "没有批处理"]];
const THINK = { effort_low: "按低强度", effort_minimal: "按最低强度", effort_none: "强度设为不思考", level_low: "按低档", level_minimal: "按最低档",
  between_tools: "只在调工具之间思考", disabled: "关掉", budget_0: "预算设为 0", budget_128: "预算设为 128", none: "不用发就不思考" };
const BATCH_NUMBERS = [["max_items", "一批最多几条"], ["max_bytes", "一批最多多少字节"], ["wait_hours", "几小时没办完就过期"],
  ["max_batches", "同时最多几批"], ["queue_tokens", "排队中的输入 Token 额度（随账号档位变）"], ["queue_items", "排队中的条数额度（随账号档位变）"], ["keep_days", "请求与结果在服务商处留几天"]];
const CACHE_NUMBERS = [["min_tokens", "缓存最短前缀几 Token"], ["marks", "最多几个缓存断点"]];
/* 思考、缓存、批处理：空着是不知道。存的时候连同这条连接的其他型号一起交回，它们的资料原样 */
const factsFold = (c, m, got, again) => {
  const ways = (got.protocols || []).find((x) => x.id === c.protocol)?.thinking || [];
  const think = pickOne([["", "未知"], ...ways.map((w) => [w, THINK[w] || w])], m.thinking || "", `${m.ref}-thinking`);
  const mode = pickOne(CACHE_WAYS, m.cache?.mode || "", `${m.ref}-cache-mode`);
  const ttls = [["5m", "五分钟"], ["1h", "一小时"]].map(([v, w]) => [v, tick(`缓存可以留${w}`, { value: v, checked: Boolean(m.cache?.ttls?.includes(v)), "data-k": `${m.ref}-ttl-${v}` })]);
  const can = pickOne(HAS_BATCH, tri(m.batch?.can), `${m.ref}-batch-can`);
  const stack = pickOne(WITH_CACHE, tri(m.batch?.with_cache), `${m.ref}-batch-stack`);
  const numbers = (rows, now, group) => rows.map(([k, w]) => [k, w, el("input", { type: "text", inputmode: "numeric", maxlength: 12, value: now?.[k] ?? "", placeholder: "未知", "data-k": `${m.ref}-${group}-${k}` })]);
  const cache = numbers(CACHE_NUMBERS, m.cache, "cache"), batch = numbers(BATCH_NUMBERS, m.batch, "batch");
  const number = (x) => (x.value.trim() ? Number(x.value.trim()) : null);
  const save = async () => {
    const bad = [...cache, ...batch].find(([, , x]) => x.value.trim() && !/^[1-9]\d{0,11}$/.test(x.value.trim()));
    if (bad) { wrong(bad[2], "请填写正整数，未知就空着"); bad[2].focus(); return; }
    const marks = ttls.filter(([, t]) => t.box.checked).map(([v]) => v);
    const made = { ...plainModel(m), thinking: think.value || null,
      cache: { mode: mode.value || null, ...Object.fromEntries(cache.map(([k, , x]) => [k, number(x)])), ttls: marks.length ? marks : null },
      batch: { can: untri(can.value), with_cache: untri(stack.value), ...Object.fromEntries(batch.map(([k, , x]) => [k, number(x)])) } };
    await saveConnection(c, c.models.map((x) => (x.name === m.name ? made : plainModel(x))));
    tell("资料已保存。能力变少或限制变紧的，用到它的书会在下一件发送前停下，等你重新确认。", true);
    again();
  };
  return fold(`facts-${m.ref}`, `${m.name} 的思考、缓存、批处理资料`,
    hint("按服务商的说明填写。空着是未知，不当作没有限制，也不当作零。修改留存天数和排队额度不影响正在办理的书。"),
    el("div", { class: "form" }, field("关闭思考的方式", think), field("缓存方式", mode), cache.map(([, w, x]) => field(w, x))),
    ttls.map(([, t]) => t.row),
    el("div", { class: "form" }, field("批处理", can), batch.map(([, w, x]) => field(w, x)), field("批处理折扣能否与缓存叠加", stack)),
    hint("选“没有批处理”或“没有缓存”时，同一组的其余几格要空着。"),
    acts(button("保存这几项资料", save, { "data-k": `${m.ref}-facts-save` })));
};
const rateFold = (c, m, again) => {
  const gaps = (m.price_gaps || []).map(bareName), all = [...PRICE, ...ABOUT].map(([k, w]) => [k, w, el("input", { type: "text", inputmode: PRICE.some(([x]) => x === k) ? "decimal" : "text", maxlength: 120, value: m.rates?.[k] ?? "",
    "data-k": `${m.ref}-${k}`, "data-lack": gaps.includes(bareName(w)) || gaps.includes(k) })]);
  const at_ = (k) => all.find(([x]) => x === k)[2], said = (k) => at_(k).value.trim();
  watched(all.map(([k, , x]) => [k, x]));
  const more = moreRates(m);
  const send = async (rates) => {
    await talk("/do", { action: "set_rates", ref: m.ref, rates });
    tell(rates ? "费率已保存。按旧费率确认过的书，下一件发送前会停下，等你重新确认。" : "费率已清除，以后的费用写未知。启用了金额保护的书，下一件发送前会停下；其他已确认的书仍按确认时的费率计算。", true);
    again();
  };
  const save = async () => {
    const bad = all.find(([k, , x]) => rateWrong(k, x.value.trim()));
    if (bad) { wrong(bad[2], rateWrong(bad[0], bad[2].value.trim())); bad[2].focus(); return; }
    if (!PRICE.some(([k]) => said(k))) { wrong(at_("input"), "请至少填写一档费率；要去掉已有的，点“清除费率”"); at_("input").focus(); return; }
    const off = more.bad();
    if (off) { wrong(off[0], off[1]); off[0].closest("details").open = true; off[0].focus(); return; }
    if ((PRICE.some(([k]) => said(k) && !Number(said(k))) || more.zero()) && !said("source")) { wrong(at_("source"), "费率为零的，请写明在哪里看到它不收费"); at_("source").focus(); return; }
    await send({ ...Object.fromEntries(all.filter(([k]) => said(k)).map(([k]) => [k, said(k)])), ...more.value() });
  };
  return fold(`rate-${m.ref}`, `${m.name} 的费率：${m.rates ? "已填写" : "未填写（不填也能翻译，费用写未知）"}`,
    hint("每百万 Token 的价格，按服务商的价目填写，用于费用估算、金额保护和缓存估算。空着不当作零。程序不联网查价，不换算币种。"),
    m.price_gaps?.length ? p(`还缺这几档费率：${m.price_gaps.join("、")}。`, { class: "bad hint" }) : null,
    m.rates ? hint("修改以后，按旧费率确认过的书会在下一件发送前停下，等你重新确认。") : null,
    el("div", { class: "form" }, all.map(([, w, x]) => field(w, x))),
    more.node,
    acts(button("保存费率", save, { "data-k": `${m.ref}-save` }), m.rates ? button("清除费率", () => send(null), { "data-k": `${m.ref}-drop` }) : null));
};
/* 打开一个模型的费率，焦点放在缺的头一档。别处跳来定位，认的也是 rate-模型引用 和 模型引用-哪一档 这两种 data-k */
const showRate = (ref) => {
  const box = $(`[data-k="rate-${ref}"]`, main);
  box.open = true;
  box.scrollIntoView({ block: "center" });
  ($("input[data-lack]", box) || $("input", box)).focus({ preventScroll: true });
};
const saveConnection = (c, models) => talk("/do", { action: "save_connection", ...(c.id ? { id: c.id } : {}), label: c.label, protocol: c.protocol, base: c.base, models });
/* 测试连接的结论只留在这个页面上，换过密钥或资料就去掉 */
const tested = new Map();
const testBlock = (c, again, edit) => {
  const run = async () => { tested.set(c.id, await talk("/do", { action: "test_models", connection: c.id })); again(); };
  const got = tested.get(c.id);
  const step = {
    test_models: run,
    fill_key: () => { tested.delete(c.id); return openWindow({ action: "fill_key", connection: c.id }, again); },
    edit_model: () => { const m = c.models.find((x) => got.absent.includes(x.name)) || c.models[0]; if (m) edit(m); },
  };
  return el("div", {}, acts(button("测试连接", run, { "data-k": `test-${c.id}` })),
    hint("向这个地址查询一次型号清单，只带密钥，不带书稿和书名，不计费。结果不影响能否发送。"),
    got ? el("div", { "aria-live": "polite" }, p(`${got.words}（${got.at} 测试）`, { class: got.state === "ok" ? "" : "warnline" }),
      got.next.length ? acts(got.next.map((x) => button(x.words, step[x.do], { class: "small", "data-k": `test-${c.id}-${x.do}` }))) : null) : null);
};
const connectionCard = (c, got, again) => {
  const boxes = modelBoxes(c.id, got.processes || []);
  const add = fold(`add-${c.id}`, "手动添加模型，或补全资料", hint("同名的模型会用这里的资料覆盖。"), boxes.rows,
    acts(button("保存这个模型", async () => {
      const bad = boxes.bad();
      if (bad) { bad.focus(); return; }
      const made = boxes.value();
      await saveConnection(c, [...c.models.filter((m) => m.name !== made.name).map(plainModel), made]);
      tested.delete(c.id);
      boxes.clear();
      tell("模型资料已保存。能力或容量和确认时不同的，用到它的书会在下一件发送前停下，等你重新确认。", true);
      again();
    }, { "data-k": `${c.id}-save` })));
  const edit = (m) => {
    add.open = true;
    boxes.name.value = m.name;
    boxes.sees.value = m.sees_images === null || m.sees_images === undefined ? "" : String(m.sees_images);
    for (const [x, n] of [[boxes.context, m.context_tokens], [boxes.most, m.max_output_tokens], [boxes.image, m.image_tokens]]) x.value = n ?? "";
    boxes.told();
    boxes.context.focus();
  };
  return el("section", { "data-key": `c-${c.id}` }, el("h3", {}, c.label, c.official ? null : el("span", { class: "chip" }, "第三方")),
    facts(["接收方", el("b", {}, c.host)], ["协议", PROTOCOLS[c.protocol] || c.protocol], c.official ? null : ["地址", c.base]), keyLine(c, () => { tested.delete(c.id); again(); }),
    testBlock(c, again, edit),
    acts(["memory", "manager", "refused", "no_model", "unreadable"].includes(c.key_state) ? button("删除 API 密钥", async () => {
      if (!await sure(`删除本机保存的 ${c.label} 的 API 密钥？\n\n删除以后，用它的书要重新填写密钥才能继续。密钥在服务商处仍然有效，要作废请到服务商的网站操作。`, "删除密钥")) return;
      const done = await talk("/do", { action: "remove_key", connection: c.id });
      tell(done.removed ? "API 密钥已删除。" : "本机没有保存过这个密钥。");
      again();
    }, { class: "quiet", "data-k": `drop-key-${c.id}` }) : null,
    c.official ? null : button("删除这条连接", async () => {
      if (!await sure(`删除连接“${c.label}”？\n\n只删除本机的记录。正在办理的书保留确认时的服务资料，但没有密钥不能发送。`, "删除连接")) return;
      await talk("/do", { action: "remove_connection", id: c.id });
      again();
    }, { class: "quiet", "data-k": `drop-${c.id}` })),
    c.models.length ? table(["模型", "看图", "#上下文", "#最多输出", "#每张图最多", "资料来源", ""], c.models.map((m) => [m.name, seesWords(m.sees_images),
      tokenCell(m.context_tokens), tokenCell(m.max_output_tokens), tokenCell(m.image_tokens), m.basis || "", button("修改", () => edit(m), { class: "small", "data-k": `edit-${m.ref}`, "aria-label": `修改 ${m.name} 的资料` })])) : p("还没有模型，请在下面手动添加。"),
    c.models.flatMap((m) => (m.missing || []).map((w) => p(`${m.name} 没有填写“${w}”，办到用它的一步会停下。点“修改”补全。`, { class: "bad hint" }))),
    add, c.models.map((m) => [factsFold(c, m, got, () => { tested.delete(c.id); again(); }), m.rates && m.price_gaps?.length ? el("p", { class: "bad hint" }, `${m.name} 还缺这几档费率：${m.price_gaps.join("、")}。用到它们的费用写未知，也不能启用金额保护。`, button("补全费率", () => showRate(m.ref), { class: "link", "data-k": `fill-${m.ref}`, "aria-label": `补全 ${m.name} 的费率` })) : null, rateFold(c, m, again)]));
};
/* 更新资料：选一份本机文件，先看会改什么，确认了才收 */
const updateBlock = (got, again) => {
  const u = got.update;
  const pick = async () => { await talk("/do", { action: "pick_update" }); watchWindow("选资料文件", again); };
  const drop = async () => { await talk("/do", { action: "drop_update" }); again(); };
  const apply = async () => {
    const done = await talk("/do", { action: "apply_update", token: u.token });
    tell(`资料已保存，改了 ${done.changed} 处${done.kept ? `，保留你手动填写的 ${done.kept} 处` : ""}。限制变紧或调了价的，用到它的书会在下一件发送前停下。`, true);
    again();
  };
  return el("section", { "data-key": "update", "data-code": u?.token || "" },
    fold("update", "从资料文件更新型号资料和价", hint("资料文件是本机的 JSON，程序不联网获取。先列出改动，确认以后才写入；你手动填写过的默认保留。"),
      acts(button(u ? "换一份文件" : "选资料文件", pick, { "data-k": "update-pick" })),
      !u ? null : u.problem ? [p(u.problem, { class: "bad" }), acts(button("放弃这份文件", drop, { "data-k": "update-drop" }))] : [
        p(`来源：${u.source}，${u.checked} 核对${u.effective ? `，${u.effective} 起` : ""}。`),
        u.mine ? p("这份文件会覆盖你手动填写的内容，请逐行核对。", { class: "warnline" }) : null,
        u.rows.length ? [p("将要改动："), list(u.rows)] : p("和现在的内容相同，没有改动。"),
        u.kept.length ? [p("保留不改："), list(u.kept)] : null,
        acts(u.rows.length ? button("确认收下", apply, { "data-k": "update-apply" }) : null, button("放弃", drop, { class: "quiet", "data-k": "update-drop" }))]));
};
const thirdForm = (got, again, look) => {
  const label = el("input", { type: "text", maxlength: 60, "data-k": "third-label" });
  const protocol = choose((got.protocols || []).map((x) => [x.id, x.label]), { "data-k": "third-protocol" });
  const base = el("input", { type: "text", maxlength: 200, "data-k": "third-base", inputmode: "url", placeholder: "服务商给的完整接口地址" });
  const where = el("p", { class: "sends", "aria-live": "polite" });
  const boxes = modelBoxes("third", got.processes || []);
  const host = () => { try { return new URL(base.value.trim()).host; } catch { return ""; } };
  const told = () => {
    if (host()) wrong(base, "");
    where.textContent = host() ? `由 ${host()} 接收：用这条连接翻译时，原书的页图和文字会发送到那里。请确认它可以信任。` : "填写地址以后，这里显示接收方域名。地址和协议保存以后不能修改，要换请另加一条。";
  };
  for (const k of ["input", "carried"]) base.addEventListener(k, told);
  label.addEventListener("input", () => { if (label.value.trim()) wrong(label, ""); });
  told();
  return el("section", { "data-key": "third" }, el("h3", {}, "添加第三方兼容服务"),
    p("兼容上面某种协议的其他服务。保存以后，在它的卡片上填写 API 密钥。"),
    el("div", { class: "form" }, field("名称", label), field("协议", protocol), field("地址", base)), where, boxes.rows,
    acts(button("保存连接", async () => {
      wrong(label, label.value.trim() ? "" : "请填写名称");
      wrong(base, host() ? "" : base.value.trim() ? "地址不完整，请从 https:// 开始填写" : "请填写接口地址");
      const bad = [label.value.trim() ? null : label, host() ? null : base, boxes.bad()].find(Boolean);
      if (bad) { bad.focus(); return; }
      await saveConnection({ label: label.value.trim(), protocol: protocol.value, base: base.value.trim() }, [boxes.value()]);
      tell("连接已保存。请在它的卡片上填写 API 密钥。");
      for (const x of [label, base]) x.value = "";
      boxes.clear();
      again();
    }, { class: look, "data-k": "third-save" })));
};
VIEWS.connect = async () => {
  const turn = at.turn, back = at.back;
  const got = await lookAll("connections");
  if (!still(turn)) return;
  band(pretend(got.default_sends));
  const again = () => { if (still(turn)) VIEWS.connect().catch(fail); };
  draw(el("section", { "data-key": "what" }, el("h2", {}, "模型服务"),
    p("翻译自己的书需要接入一家模型服务，费用由服务商向你收取。示例书使用模拟连接，这里不用填写。"),
    hint("API 密钥只在另开的本机窗口里填写，本页看不到。打开本页不会查找密钥，请在要用的连接上点检查。"),
    back ? acts(button(back === "new" ? "返回翻译新书" : "返回刚才那本书", () => (back === "new" ? go("new") : hooks.openBook(back)), { class: "go", "data-k": "back" })) : null),
  got.connections.map((c) => connectionCard(c, got, again)), updateBlock(got, again), thirdForm(got, again, back ? "" : "go"));
  if (got.update) $('[data-k="update"]', main).open = true;
  if (got.window?.open) watchWindow(got.window.kind === "renew" ? "选资料文件" : got.window.kind, again);
};

/* --- 翻译新书 --- */
const PROMISE = "原书仍在本机，确认以前不会发送。";
let way = "自己的书";
VIEWS.new = async () => {
  if (at.way) { way = at.way; at.way = null; }
  if (!lib.shelf) await hooks.loadShelf();
  const turn = at.turn, got = way === "示例" ? null : await lookAll("connections");
  if (!still(turn)) return;
  const head = [el("div", { "data-key": "title" }, el("h2", {}, "翻译新书"), way === "示例" ? null : el("p", { class: "promise" }, PROMISE)),
    parts("way", "翻译哪一种书", [["自己的书", "自己的书"], ["示例", "示例书"]], way, (w) => { way = w; VIEWS.new().catch(fail); }, "minor")];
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
  const title = el("input", { type: "text", placeholder: "可以空着，由程序拟定", maxlength: 200, "data-k": "sample-title" }), folder = el("input", { type: "text", maxlength: 60, "data-k": "sample-folder" });
  const trial = el("input", { type: "number", min: 1, max: 1000, value: lib.shelf.trial_pages, "data-k": "sample-trial" }), pages = el("input", { type: "text", placeholder: "空着就是全书；也可以写 1-3,5", "data-k": "sample-pages" });
  const chosen = () => lib.shelf.samples.find((s) => s.id === sample.value);
  const ask = (me) => act({ action: "open", staged: true, sample: sample.value, title: title.value, folder: folder.value, trial: Number(trial.value), pages: pages.value, slow: slow.value() }, "", me);
  const follow = () => { folder.value = freeName(chosen().name); };
  sample.onchange = follow;
  follow();
  return section("sample", "", p("示例书用来了解流程，在本机模拟，不向任何模型服务发送内容，不产生费用。译文是预先写好的。它会放进当前书架，可以移出。"),
    field("示例书", sample), slow.row, fold("sample-more", "书名、试读页数、范围", field("中文书名", title), field("放进书架，新文件夹名称", folder), field("试读几页", trial), field("办哪些页", pages)),
    acts(button("开始演示", ask, { class: "go", "data-k": "sample-go" })));
};

/* --- TXT 两种读法：两种编码都读得通、字却不同的，逐处对照着由读者选，选定以前哪里也去不了 --- */
const ENCODINGS = { "utf-8": "UTF-8", gb18030: "GB18030（中文旧编码，含 GBK、GB2312）" };
const encodingName = (x) => ENCODINGS[x] || x.toUpperCase();
/* 看不见的、不是字的写成码位，免得两边看着一样；原文不经 named，一个字也不换 */
const plainly = (text) => Array.from(text, (c) => (/[\p{C}\p{Z}\p{M}]/u.test(c) ? `［U+${c.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}］` : c)).join("") || "（没有字）";
const verbatim = (text) => document.createTextNode(text.replace(/\s+/g, " "));
const encodingForm = (x, again) => {
  const ticks = x.options.map((o) => tick(`按 ${o.label} 读`, { type: "radio", name: "encoding", value: o.value, "data-k": `encoding-${o.value}` })), chosen = () => ticks.find((t) => t.box.checked)?.box.value || "";
  const yes = button("使用选定的读法", async () => {
    if (!chosen()) return;
    try { tell((await talk("/do", { action: "choose_encoding", id: x.id, encoding: chosen() })).said); } finally { again(); }  // 对不上的，照现在的重摆
  }, { class: "go", disabled: true, "data-k": "encoding-go" });
  for (const t of ticks) for (const e of ["change", "carried"]) t.box.addEventListener(e, () => { yes.disabled = !chosen(); });
  const node = section("encoding", "请选择这份 TXT 的读法", p([el("b", {}, x.name), " 按两种编码都读得通，但读出来的字不一样。请对照下面几处，选字句通顺的一种。"]),
    p(`共 ${x.total} 处不同${x.more ? "（不止这些）" : ""}，列出前 ${x.pieces.length} 处。已标出不同的字，不可见的字写成 U+ 开头的编号。`),
    table(["第几处", ...x.options.map((o) => o.label)], x.pieces.map((one, i) => [String(i + 1), ...one.readings.map((r) => [verbatim(one.before), el("mark", {}, document.createTextNode(plainly(r))), verbatim(one.after)])]), { "aria-label": "两种读法对照" }),
    ticks.map((t) => t.row), acts(yes), hint("选定以前没有报价，也不会发送。建书以前可以更换；建书以后不能改，要改只能重新导入。"));
  node.dataset.code = x.id;
  return node;
};
const rereadFold = (file, draft, again) => {
  const to = file.encoding === "utf-8" ? "gb18030" : "utf-8";
  return fold("reread", "读错了？换一种读法", p(`改按 ${encodingName(to)} 读会在本机重新排页，页数可能改变。先前的报价和按这次排页填写的内容作废，不会发送。`), hint("建书以后不能改，要改只能重新导入。"),
    acts(button(`改按 ${encodingName(to)} 读`, async () => {
      await draft.settle();
      tell((await talk("/do", { action: "reread_source", pdf: file.id, encoding: to })).said);
      again();
    }, { "data-k": "reread-go" })));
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
  const send = button("使用这个顺序", async () => { const got = await talk("/do", { action: "reorder_source", pdf: file.id, order }); tell(got.said); again(); }, { disabled: true, "data-k": "reorder-go" });
  const lay = (focus) => {
    box.replaceChildren(...order.map((k, i) => el("li", {}, el("span", {}, `${i + 1}　${file.names[k]}`), button("↑", () => move(i, -1), { class: "small", disabled: !i, "aria-label": `${file.names[k]} 上移` }), button("↓", () => move(i, 1), { class: "small", disabled: i === order.length - 1, "aria-label": `${file.names[k]} 下移` }))));
    send.disabled = order.every((k, i) => k === i);
    if (focus !== undefined) box.children[focus]?.querySelector("button:not(:disabled)")?.focus();
  };
  const move = (i, by) => { const next = order.slice(); [next[i], next[i + by]] = [next[i + by], next[i]]; order = next; lay(i + by); };
  lay();
  return fold("order", "页序不对，重新排列这组图片", acts(button("全部倒序", () => { order = order.slice().reverse(); lay(); }, { class: "small" })), box, acts(send));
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
  const picks = (first) => acts(button(first ? "选择文件" : "换一份文件", () => pick(false), { class: first ? "go" : "", "data-k": "pick" }), button("选择一组图片", () => pick(true), { "data-k": "pick-many" }));
  if (got.encoding) return [head, faultSpot(again), encodingForm(got.encoding, again), section("other", "", picks(false))];
  if (!file) {
    return [head, faultSpot(again), section("own", "选择原书", p("一份文件（PDF、图片、TXT、DOCX、EPUB），或者一组按页扫描、拍摄的图片。先在本机查看页序和费用估算，不发送内容。"), picks(true),
      hint("有密码、有版权保护、缺图，或者有排不出来的内容，会说明原因和处理办法。")), firstTime()];
  }
  head = [head, faultSpot(again)];
  return openingForm({ ...file, ask: { pdf: file.id }, src: (no, small) => `/picked?id=${encodeURIComponent(file.id)}&no=${no}${small ? "&small=1" : ""}` }, got, {}, { again, head, picks: picks(false) });
};
/* 先收进书房的那一本：同一张第一屏，照当时选的摆；原件已经在书里，不用再点选 */
export const heldForm = async (b) => {
  const who = { book: b.name, book_id: b.book_id }, got = await lookAll("connections"), first = await lookAll("opening_deal", { ...who, plan: got.default_plan });
  const was = first.draft || {}, file = { name: b.title || first.name, generated: ["epub", "docx", "txt"].includes(first.format), pages: first.pages, format: first.format, encoding: first.encoding, ask: who, held: true, src: (no) => `/page?name=${encodeURIComponent(b.name)}&id=${encodeURIComponent(b.book_id)}&no=${no}` };
  const mine = { plan: was.plan, pages: was.pages || "", trial: was.trial_pages ? pagesOf(was.trial_pages, first.pages) : undefined, tryIt: was.try_translate };
  return openingForm(file, got, mine, { again: () => hooks.reload(), head: p(PROMISE, { class: "promise" }), picks: null });
};
/* 首次发送确认要写的：都从手上这张单子取，单子上没有的不给，由确认框写“未知” */
const firstSend = (e, pages, tryIt) => {
  const goes = e.goes_out, sent = new Set([...(goes?.transcribe || []), ...(goes?.seam || []), ...(goes?.scout_may || [])]);
  const rest = goes?.transcribe?.length ? Array.from({ length: pages }, (_, i) => i + 1).filter((n) => !sent.has(n)) : [];
  const count = e.steps?.length ? between([0, 1].map((i) => e.steps.reduce((n, s) => n + s.count[i], 0))) : null;
  return { title: "确认发送试读", yes: "确认并发送试读", count: count && `约 ${count} 次${tryIt ? "，另加中文样稿最多 1 次" : ""}`,
    to: e.sends_to?.length ? list(e.sends_to.map((s) => `${s.label}（${s.host}），模型 ${s.models.join("、")}`)) : undefined,
    what: goes?.words ? `${goes.words}。发送的是这些页的页图和识别出的文字${tryIt ? "；中文样稿另发试读页里几段完整的原文" : ""}` : undefined,
    hold: `每项发出前先预留，累计不超过上限 ${amtText(e.cap.asked, "Token")}`,
    cost: tryIt ? list([`试读：${costSaid(e.early)}`, `中文样稿，另加：${costSaid(e.try_translate?.cost)}`]) : costSaid(e.early),
    scope: `只到试读结束。整本翻译另行确认，各道工序的模型届时可以改。累计上限 ${amtText(e.cap.asked, "Token")}，金额保护：${guardWords(e.money)}`,
    not: [rest.length ? `第 ${spans(rest)} 页` : goes && !goes.transcribe?.length ? "范围以外的页，紧挨着试读页的除外" : "", "整本的照录、定名、翻译和之后的工序"].filter(Boolean).join("；") };
};
/* was 是没填过时摆的初值；读者填的由草稿记着，走开再回来照原样摆 */
const openingForm = async (file, got, was, { again, head, picks }) => {
  const turn = at.turn, draft = await openDraft("opening", file.ask, `“${file.name}”的首次报价`);
  const base = file.name.replace(/\.[^.]+$/, "").replace(/[<>:"/\\|?*]/g, " ").replace(/^[. ]+|[. ]+$/g, "").slice(0, 40) || "新书";
  const text = (k, value, props = {}) => el("input", { type: "text", value, "data-k": k, ...props });
  const title = text("title", "", { maxlength: 200, placeholder: "可以空着，读完全书再定" }), folder = text("folder", freeName(base), { maxlength: 60 });
  const pages = text("pages", was.pages || "", { placeholder: `空着就是全部 ${file.pages} 页；也可以写 1-3,5` });
  const picker = trialPicker(file, { chosen: was.trial, range: () => pages.value, changed: () => { if (!picker.touched()) draft.rebase(); changed(); } }), picked = picker.value;
  const cap = text("cap", "", { "aria-describedby": "cap-said", placeholder: "如 800K" }), capSaid = el("small", { id: "cap-said" });
  const try_ = tick([el("b", {}, "另要中文样稿"), "　另计费用，最多发送一次"], { "data-k": "try-translate", checked: Boolean(was.tryIt) });
  const once = atOnceBox("new-once");
  const lead = el("div", { class: "pricehead" }), prices = el("div"), rows = el("div", { "aria-live": "polite" }), adopt = el("span"), fit = el("div"), sends = el("div", { class: "sends" }), out = el("div"), brief = el("span", {}), warn = el("div", { "aria-live": "polite" }), sum = el("div"), advice = el("div");
  const where = () => ({ title: title.value, ...(file.held ? {} : { folder: folder.value }) });
  /* 确认框里写的、交上去的都是手上这一张；问的时候单子换过，就作罢 */
  const agree = button("确认发送试读…", (me) => draft.sign(async (more) => {
    const e = latest;
    if (!e || !await guard.agree() || !await askSend(firstSend(e, file.pages, try_.box.checked))) return null;
    if (e !== latest) { wrong(me, "报价刚刚变了，没有发送。请核对新的报价再确认。"); return null; }
    return act({ action: "sign", sheet: "opening", token: e.token, ...asked(), ...where(), ...once.value(), ...more }, "", me);
  }), { class: "go", disabled: true, "data-k": "start" });
  const keep = file.held ? null : button("先收进书房", (me) => draft.sign((more) => { const { cap: _, money: _m, ...rest } = asked(); return act({ action: "sign", sheet: "opening", hold: true, ...rest, ...where(), ...more }, "已收进书房，没有发送任何内容。", me); }), { "data-k": "hold" });
  const plan = planFields(got, was.plan || got.default_plan || { default: "", processes: {}, second: "" }, () => changed());
  const cache = cachePick(null, { now: was.plan?.cache ?? null, changed: () => changed(), key: "open-cache" });
  /* 派单连着用不用缓存；没选过就不带 */
  const planNow = () => { const use = cache.value(); return { ...plan.value(), ...(use ? { cache: use } : {}) }; };
  let aimed = "";
  const pickModel = (step, ref) => { const now = plan.value(); aimed = step; plan.put({ ...now, processes: { ...now.processes, [step]: ref } }); changed(); };
  const capNow = () => (cap.value.trim() ? capCheck(cap.value) : {});
  const asked = () => ({ ...file.ask, pages: pages.value, trial_pages: picked(), plan: planNow(), try_translate: try_.box.checked, cap: capNow().text || "", ...guard.ask() });  // 写错的上限不交，照没写的看价，改对以前不能确认
  let count = 0, timer = 0, latest = null, unfit = "", odd = [];
  const keys = keyGate({ again, all: true }), ready = () => keys.used().length > 0 && !keys.why();
  const showSends = () => { const rows_ = sendsFrom(got, plan.value()); band(pretend(rows_)); sends.replaceChildren(el("h4", {}, "接收方"), rows_.length ? sendsList(rows_) : p("还没有选择模型。"));
    keys.lay(plan.value(), got); };
  const capSays = () => {
    const mine = capNow(), e = latest, off = mine.error ? "累计上限填写有误，请先改正。" : "", why = [off, picker.why(), draft.why(), e && guard.why(), unfit].filter(Boolean);
    if (cap.isConnected || !mine.error) wrong(cap, mine.error || "");  // 还没摆上页面的，等报价回来再写
    capSaid.textContent = mine.value ? `即 ${whole(mine.value)} Token，只用于这一步，之后另行确认。` : e && !mine.error ? `建议 ${amtText(e.cap.suggest, "Token")}，确认以前不生效。` : "";
    agree.disabled = !e?.can_sign || !ready() || why.length > 0;
    if (keep) keep.disabled = ["failed", "clash", "broken"].includes(draft.mode());
    warn.replaceChildren(...[...odd, ...why, e && e.cap.asked && e.cap.asked < e.early.low ? "上限低于试读的预计用量，可能中途停下等你确认。" : "",
      e && !ready() ? `${keys.why() || "还没有选择模型。"}现在仍可以查看报价，或者先收进书房。` : "", e && !e.can_sign && !why.length && e.why_not[0] ? `${named(e.why_not[0])}。` : ""].filter(Boolean).map((w) => p(w, { class: "bad" })));
  };
  const costWords = (c) => `${c.words}${c.money.complete ? `，${c.money.words}` : ""}`;
  const told = (given) => {
    const { x: e, words, stop } = sound("opening", given);
    [latest, odd] = [stop ? null : e, words];
    if (stop) { sum.replaceChildren(); capSays(); return; }
    const extra = e.try_translate.cost, names = [["照录和核对原文", e.early], ["中文样稿", extra], ["整本粗估", e.whole]];
    lead.replaceChildren(el("b", {}, "试读报价"), el("span", {}, `${file.pages} ${file.generated ? "个生成页" : "页"} · ${e.trial.words}`));
    const ways = trialWays(e, try_.row);
    prices.replaceChildren(...flat(ways.prices));
    renew(rows, ways.words,
      fold("why-try", "正式翻译时为什么会再译一遍", list(e.try_translate.why), p("内容完全相同的才沿用，沿用的也会校对、通读。")),
      el("div", { class: "priceline total" }, el("span", {}, "整本粗估，含试读"), costCell(e.whole)),
      lackWords(names.map(([, c]) => c)), exampleFold("example-open", names), stepsTable("open-steps", e.steps),
      algorithmFold("how-open", e.early_split, e.money_notes), e.unknown.length ? fold("unknown-open", "未知的", list(e.unknown)) : null);
    renew(advice, advicePanel(e, { models: modelList(got), pick: pickModel, key: "open-advice" }));
    if (aimed && document.activeElement === document.body) $(`[data-k="open-advice-${aimed}"]`, advice)?.focus({ preventScroll: true });  // 点过的“采用”没有了，焦点留在这道工序
    aimed = "";
    cache.lay(e);
    adopt.replaceChildren(...(e.cap.asked === e.cap.suggest ? [] : [button("采用建议", () => { cap.value = capText(e.cap.suggest, "Token"); cap.dispatchEvent(new Event("input")); cap.focus(); }, { class: "small", "data-k": "adopt" })]));
    const line = (name, words, cls = "") => el("dl", { class: `signline ${cls}`.trim() }, el("dt", {}, name), el("dd", {}, words));
    const sumMoney = (c) => el("span", {}, c.money.complete ? el("b", {}, c.money.words) : null, c.money.complete ? "　" : null, c.words);
    const to = e.sends_to || [];
    sum.replaceChildren(line("接收方", to.map((s) => s.host).join("、") || "还没有选", sendsFrom(got, plan.value()).some((s) => s.official === false) ? "third" : ""), line("这一步，到试读为止", sumMoney(e.early)), ...(try_.box.checked ? [line("中文样稿，另加", sumMoney(extra))] : []), line("金额保护", el("b", {}, guardWords(e.money))), line("整本粗估，含这一步", costWords(e.whole), "whole"));
    brief.replaceChildren(`试读 ${costWords(e.early)}`);
    out.replaceChildren(...flat([goesOut(e.goes_out)]));  // 识书先看哪几页、照录哪几页、只送去看的哪几页
    guard.lay(e.money);
    draft.compare([["办哪些页", spans(e.allowed)], ["试读哪几页", picked() || "识书以后再挑"], ["中文样稿", try_.box.checked ? "要" : "不要"], ["中文书名", title.value.trim() || "没有定"], ["服务和模型", planWords(planNow())], ["试读预计", costWords(e.early)], ["整本粗估", costWords(e.whole)],
      ["Token 上限", e.cap.asked ? fullText(e.cap.asked, "Token") : "没有写"], ["金额保护", guardWords(e.money)]]);
    capSays();
  };
  const estimate = async () => {
    const mine = count;
    try {
      const e = await lookAll("opening_deal", { ...asked(), ...where() });
      if (still(turn) && mine === count) told(e);
    } catch (x) { if (still(turn) && mine === count) { latest = null; odd = [x.message]; sum.replaceChildren(); capSays(); if (x.closed) fail(x); } }
  };
  /* 能不能办完另外问：问不出来照样看价，只是弄清以前不能确认 */
  const fits = async () => {
    const mine = count, made = await lookAll("fit", { ...file.ask, pages: pages.value, plan: planNow() }).then(fitView, (x) => ({ stop: true, nodes: [p(x.message, { class: "hint" })] }));
    if (!still(turn) || mine !== count) return;
    renew(fit, made.nodes);
    unfit = made.stop ? "“能不能办完”没有算出来，算出来以前不能确认，见第三节。" : "";
    capSays();
  };
  /* 改了什么就等新的数回来才能确认；晚到的旧数不要 */
  const changed = () => {
    count += 1;
    latest = null;
    odd = [];
    sum.replaceChildren(p("计算中。计算完成前不能确认。", { class: "bad" }));  // 旧数作废，不留在确认钮旁边
    brief.replaceChildren("计算中");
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
  draft.bind([box("pages", "办哪些页", pages), { k: "trial_pages", name: "试读哪几页", raw: picker.raw, put: (v) => picker.put(v ?? ""), say: (v) => v.trim() || (picker.later() ? "识书以后再挑" : "照推荐的") }, { k: "trial_later", name: "识书以后再挑试读页", raw: picker.later, put: (v) => { if (v) picker.put("", true); } },
    { k: "try_translate", name: "中文样稿", raw: () => try_.box.checked, put: (v) => { try_.box.checked = Boolean(v); } }, box("title", "中文书名", title), ...(file.held ? [] : [box("folder", "放进哪个文件夹", folder)]),
    { k: "plan", name: "服务和模型", raw: planNow, put: (v) => { plan.put(v); cache.put(v?.cache); } }, box("cap", "累计上限（Token）", cap), box("at_once", "同时发送几项", once.box), ...guard.fields], { changed, ready: () => capSays() });
  changed();
  const gaps = missingNumbers(file.names || []), lying = file.lying || [];
  const price = el("aside", { "data-key": "price", "data-book": file.held ? null : file.ask.pdf, class: "price", "aria-label": "报价" }, el("details", { class: "pricebar", open: innerWidth >= 1100, "data-k": "pricebar" }, el("summary", {}, el("b", {}, "报价　"), brief),
    lead, prices, guard.node, sends, out, p("这一次只到试读结束，整本翻译另行确认。"), rows, el("div", { class: "payfoot" }, sum, el("label", { class: "capline" }, el("span", {}, "累计上限"), cap, adopt), capSaid, warn, acts(agree, keep))));
  return [el("div", { "data-key": "own", "data-book": file.held ? null : file.ask.pdf, class: "withside" }, el("div", { class: "steps-col", oninput: (e) => { if (e.target.dataset.k === "trial") draft.note(); } }, head, draft.node,
    section("one", "一、核对原件", facts(["文件", file.name, "big"], ["格式", formatWords(file.format)], file.other_reading || (file.held && file.encoding) ? ["读法", `按 ${encodingName(file.encoding)} 读${file.held ? "，已经收进书房，不能再改" : ""}`] : null, ["页数", file.generated ? `${file.pages} 个生成页` : `${file.pages} 页，第 1 页到第 ${file.pages} 页`]),
      file.other_reading ? rereadFold(file, draft, again) : null,
      file.generated ? p("这种文件没有固定页面，页面由程序在本机排出，译本里写作“第几个生成页”。", { class: "hint" }) : null, file.notes?.length ? list(file.notes) : null,
      gaps.length ? p(`文件名里跳过了 ${gaps.join("、")}，请核对是否缺页。`, { class: "bad" }) : null,
      lying.length ? hint(`第 ${spans(lying)} 页是横向的。方向不对请先用看图软件转正，再重新选择。`) : null,
      hint("请核对首末两页、页序和方向。缺页、倒页、重页请先处理好再选择。"), picker.node, file.names?.length > 1 ? reorderFold(file, again) : null, picks,
      el("div", { class: "form" }, field("办哪些页", pages, "没有写进来的页不照录、不翻译；紧挨着范围两头的页，核对接缝和对校时会发送页图。"))),
    section("two", "二、使用的模型", plan.rows, keys.node, advice, cache.node, once.row, acts(button("前往模型服务", () => go("connect", null, null, "", { back: "new" }), { class: "quiet", "data-k": "connect" }))),
    section("three", "三、能不能办完", fit),
    section("four", "四、书名和位置", el("div", { class: "form" }, field("中文书名", title, "填写以后一律使用它。"), file.held ? null : field("放进书架，新文件夹名称", folder)))), price)];
};
