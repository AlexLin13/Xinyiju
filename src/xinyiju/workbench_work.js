/* 翻译进度页：现在怎样、有什么风险、下一步点什么；费用、上限、保护在右边一列。
   事实和能做什么都照后台交来的摆，这里不推断；花钱的都先列清单、再确认，才交出去。 */
import { $, FAKE, TOKEN, acts, amt, amtText, askSend, at, button, capCheck, capRead, capText, cell, cols, copyRaw, costTable, doHere, el, exactFold, facts, fail, field, fold, fullText, go, hint, hooks, itemList, itemRow, lazyFold, learnSpots, list,
  look, lookAll, makeAndOpen, making, named, openReading, openWindow, p, panel, section, showPage, spans, still, sums, sure, table, tabName, talk, tell, thisBook, unitOf, whole, wrong } from "./workbench_base.js";
import { productBlock } from "./workbench_book.js";
import { advicePanel, batchTold, cachePick, dealBlocks, namesPanel, wayPick } from "./workbench_deal.js";
import { cash, costBlock, guardBlock, guardForm, guardResign, stopBlock } from "./workbench_money.js";
import { atOnceBox, keyGate, modelList, planFields, sendsFrom, sendsList, slowPicker, usdWords } from "./workbench_open.js";
import { idle } from "./workbench_revise.js";

/* --- 现在是什么情形 --- */
const reasonOf = (b) => b.state.split("，原因：")[1] || "";
const perOf_ = (b) => b.account?.per || 1;
const stuckWords = (b) => b.stuck.map((c) => `${c.kind} ${c.case}（已使用 ${amtText(c.spent, unitOf(b))}）`).join("、");
const giveUp = (b) => b.stuck.map((c) => button(`放弃核对 ${c.case}`, async (me) => {
  if (!await sure(`放弃${c.kind} ${c.case}？\n\n没有发送的不再发送，不产生费用。${c.spent ? `已经发送的记有 ${amtText(c.spent, unitOf(b))}，不会退回；未收到有效响应的按最高值计入预留，以后收到响应再按实际更正。` : "还没有产生用量。"}已经收到的建议都保留。`, "放弃")) return;
  await idle();
  const got = await talk("/do", { action: "revise_give_up", book: at.name, book_id: at.id, case: c.case });
  tell(got.said, true);
  at.last = "";
  await hooks.refresh(true);
}, { "data-k": `give-up-${c.case}` }));
/* 请模型复看的单子断在半路：不收清，别的都问不了 */
export const stuckBlock = (b) => b.stuck.length && !b.working ? el("section", { class: "warn", "data-key": "stuck", "data-book": b.name }, el("h3", {}, "有一次核对没有完成"),
  p(`${stuckWords(b)}还没有完成。可以继续办理，也可以放弃。完成或放弃以前不能再请模型核对别处，自己改译文不受影响。`),
  reasonOf(b) ? hint(`停止原因：${reasonOf(b)}`) : null,
  acts(b.can.go_on && !b.moved ? button("查看继续清单", (me) => goOn(me), { class: "go", "data-k": "stuck-go-on" }) : null, giveUp(b))) : null;
const keyTrouble = (b) => b.real && b.halted && /钥匙|密钥|状态 40[123]/.test(reasonOf(b));
export const situation = (b) => {
  const job = b.jobs[b.jobs.length - 1], busy = b.jobs.find((j) => j.running);
  return { job, busy, stopping: b.jobs.some((j) => j.running && j.action === "停止"), done: b.stage === "办完了" && !b.halted && !b.working && !b.stuck.length, unknown: solo(b) };
};
/* 整批没有回音的，在整批的单子上一次定，不再逐件列 */
const solo = (b) => { const whole_ = new Set((b.batches?.lost || []).flatMap((x) => x.attempts)); return (b.unknown || []).filter((x) => !whole_.has(x.attempt)); };
const prompts = (b) => solo(b).filter((x) => x.prompt), approved = (b) => solo(b).filter((x) => x.choice === "approved");
const sheets = (b) => [...(b.batches?.undone || []), ...(b.batches?.lost || [])], awaiting = (b) => b.waiting?.awaiting_batch || 0;
/* 阅读版的文件不完整，或者有缺项还没有确认：先修好、先确认，不拿“阅读正文”当主按钮 */
const gaps = (b) => Boolean(!b.can.read && b.readable?.ready && b.readable.confirm);  // 只差附项、一版也打不开的：后台还在办，也要先看过缺项
const needsFix = (b) => Boolean(b.asking || gaps(b) || ["半份", "目录丢了", "入口丢了", "资源坏了"].includes(b.publish?.state));
const lost = (b) => Boolean(b.web.versions.length && !b.can.read);  // 做过，现在找不到能打开的文件

/* --- 阶段：只突出当前这一段 --- */
const STAGES = ["识别原书", "通读原文", "定名", "译校", "通读译文", "生成阅读版", "注释与导读"];
const PHASES = [/识书/, /试读|读页|重读|开工单/, /定名|报价/, /翻译/, /通读/, /出网页/, /作注|导读/];
const phaseNow = (b, step) => {
  if (b.stage === "办完了") return STAGES.length;
  if (b.sheet === "first") return 0;
  if (b.stage === "翻译") return step && /通读/.test(step.name) ? 4 : 3;
  const n = PHASES.findIndex((x) => x.test(b.stage));
  return n < 0 ? 1 : n;
};
/* 两样附项里选了哪几样；还没有签过的说不出，当两样都可能有 */
const CALLED = { "AI 注": "注释", "导读": "导读" };
const chosen = (b) => Object.keys(CALLED).filter((x) => !(b.left || []).some((y) => y.what === x && y.kind === "你选了不办"));
const phases = (b, step) => {
  const now = phaseNow(b, step), names = [...STAGES.slice(0, 6), chosen(b).map((x) => CALLED[x]).join("与")].filter(Boolean);
  return now >= names.length ? null : el("ol", { class: "phases", "aria-label": "阶段" }, names.map((name, i) => el("li", { class: i === now ? "now" : null, "aria-current": i === now ? "step" : null }, i === now ? `当前阶段：${name}` : name)));
};

/* --- 件数：一张单只在一格，加起来就是总数 --- */
const goingStep = (b) => b.steps.find((s) => s.total === null || s.done < s.total) || null;
const TASKS = { "识书": "识别原书", "照录": "照录原文", "对校": "逐页核对", "看接缝": "核对页间接缝", "通书": "通读原文", "译文校对": "校对译文", "写注": "生成注释", "写导读": "生成导读" };
const STAGE_TASKS = { "正式读页": "通读原文", "重读": "重读原书页", "出网页": "生成阅读版", "作注和导读": "生成注释与导读" };
const taskName = (name) => { const last = name.split("·").pop(); return TASKS[last] || last; };
const OPEN = ["out", "ready", "approved", "to_decide", "kept", "waiting"];
const roundOf = (b) => {
  const rows = b.tally || [];
  return rows.find((t) => t.round === b.pulse?.task?.round) || rows.find((t) => OPEN.some((k) => t.counts[k])) || null;
};
/* 总数照这一步的；已经安排的不到总数，差的另列一格，不混进别的格 */
const countsOf = (b) => {
  const t = roundOf(b);
  if (!t) return null;
  const step = b.steps.filter((s) => s.name === t.name || s.name.endsWith(`·${t.name}`)).pop(), more = step && step.total !== null ? Math.max(0, step.total - t.total) : 0;
  return { name: t.name, ...t.counts, total: t.total + more, more, open: Boolean(step && step.total === null) };
};
const flying = (b, n) => Math.max(b.waiting?.in_flight || 0, (n?.out || 0) - awaiting(b));  // 交给批处理的另说，不算在途
const tallyOf = (n, away) => (n ? el("p", { class: "tally" }, [["在途", Math.max(0, n.out - away)], ["批处理等取回", away], ["可继续", n.ready], ["已批准补发", n.approved], ["待处理", n.to_decide], ["已暂留", n.kept], ["等待结果", n.waiting], ["未办成", n.failed], ["尚未安排", n.more]]
  .filter(([name, count]) => count || name === "在途" || name === "待处理").map(([name, count]) => el("span", {}, `${name} `, el("b", {}, String(count))))) : null);

const NEXT = { "识书": "试读选定的几页，完成后停下等待确认。", "试读": "试读完成后停下，由你决定是否翻译整书。", "正式读页": "确定中文目录和译名，再给出正式报价。符合已签条件、中间又没有停止过，才会继续翻译，否则停下等待确认。", "重读": "补充定名，再给出一次报价等待确认。",
  "定名": "给出正式报价。符合已签条件、中间又没有停止过，才会继续翻译，否则停下等待确认。", "翻译": "校对，再通读一遍译文，然后就可以阅读正文。", "出网页": "生成阅读版。" };
/* 停过的，一次签到底的授权没有了：定完名一定停下等确认 */
const AFTER_STOP = { "正式读页": "确定中文目录和译名，给出正式报价，确认以后才开译。", "定名": "给出正式报价，确认以后才开译。" };
const progress = (n, step) => (n ? ` · 已完成 ${n.done} / ${n.total} 项${n.open ? "，总数待定" : ""}` : step ? step.total === null ? ` · 已完成 ${step.done} 项，总数待定` : ` · 已完成 ${step.done} / ${step.total} 项` : "");
const headline = (b, s, step, n) => {
  const task = n ? taskName(n.name) : step ? taskName(step.name) : STAGE_TASKS[b.stage] || b.stage, ready = b.can.read || b.readable?.ready;
  if (b.broken && !b.working) return "办理记录不一致，已停在这里";
  if (s.stopping) return b.halted ? "已停止发送，正在等在途请求返回" : "正在停止发送";
  if (b.sheet) return { first: "尚未开始", start: b.tried ? b.tried.headline : "试读已停下，等待确认", quote: "全书读完，等待确认报价" }[b.sheet];
  if (making(b) && !b.can.read) return "正在生成阅读版";
  if (b.asking || (gaps(b) && !b.halted)) return "正文已完成，有缺项等待确认";
  if (s.done && needsFix(b)) return b.publish.state === "半份" ? "已完成，阅读版没有制作完" : "已完成，阅读版需要先修复";
  if (s.done) return b.can.read ? "已完成，可以阅读" : "已完成";
  if (ready && !needsFix(b) && !lost(b)) return "正文已可阅读";
  if (b.working) return /先收着/.test(b.stage) ? "正在开始" : `${task}进行中${progress(n, step)}`;
  return `${task}${b.halted ? "已停止发送" : "没有在办理"}${progress(n, step)}`;
};
/* 正文能读以后后台还在做什么：只说选了、还没到手的那几样 */
const beside = (b, n) => {
  if (b.stage !== "作注和导读") return !b.working ? null : n ? `正在后台${taskName(n.name)}${progress(n)}。` : b.stage === "出网页" ? "正在生成新的一版阅读版。" : null;
  const rows = b.lacking || [], names = (rows.length ? rows.map((x) => CALLED[x.what] || x.what) : chosen(b).map((x) => CALLED[x])).join("、"), off = Object.keys(CALLED).filter((x) => !chosen(b).includes(x)).map((x) => CALLED[x]);
  if (!names) return null;
  return [b.working ? `正在生成${names}，完成后补入阅读版。` : `${names}还没有完成${b.halted ? "，已停止发送" : ""}。`, rows.filter((x) => x.total).map((x) => `${CALLED[x.what] || x.what} ${x.done} / ${x.total} 项。`).join(""), off.length ? `未选${off.join("、")}。` : ""].join("");
};

const clock = (t) => new Date(t * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
const moment = (t) => (typeof t === "number" ? new Date(t * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "未知");
const ago = (now, t) => { const s = Math.max(0, now - t); return s < 90 ? "刚刚" : s < 3600 ? `${Math.round(s / 60)} 分钟前` : moment(t); };
/* 只说正在办的这一项的响应；整书最近一次是别的任务的，不拿来充当 */
const pulseWords = (b) => {
  const x = b.pulse || {}, t = x.task;
  if (!b.working) return null;
  const said = [t ? `${taskName(t.name)}：${t.heard_at ? `最近一次响应 ${ago(x.now, t.heard_at)}` : t.sent_at ? `还没有收到响应，最近一次发送 ${ago(x.now, t.sent_at)}` : "还没有发送"}` : "", x.retry_at ? `服务商暂时不受理，${clock(x.retry_at)} 重试` : "",
    b.sent.includes("每分钟额度") ? "有几项在等服务商的每分钟额度，额度恢复后自动发送" : ""].filter(Boolean);
  return said.length ? hint(said.join("；"), "。") : null;
};

/* --- 继续：先取清单、逐项列给读者看，确认的是哪一张就交哪一张的码 --- */
const placeOf = (units = []) => {
  const pages = units.flatMap((u) => { const m = named(u).match(/第 (\d+) 页/); return m ? [Number(m[1])] : /^(?:p\d+\W?)+$/.test(u) ? (u.match(/\d+/g) || []).map(Number) : [NaN]; });
  return !pages.length || pages.some(Number.isNaN) ? "" : `第 ${spans([...new Set(pages)].sort((a, z) => a - z)).replaceAll("-", "–").replaceAll(",", "、")} 页`;
};
const titleOf = (x) => [taskName(x.label || x.process), placeOf(x.units)].filter(Boolean).join(" · ");
/* 由谁接收：只算用得到的那几个型号；认不出的把这本书的全列上，不少说 */
const whoGets = (b, refs) => {
  const rows = b.sends_to || [], used = refs ? rows.filter((s) => (s.models || []).some((m) => refs.some((r) => r.endsWith(`/${m}`)))) : rows;
  return (used.length ? used : rows).map((s) => `${s.label}（${s.host}）`).join("、") || (b.real ? undefined : "模拟服务，不向外发送");
};
const costSays = (b, offer) => {
  if (!b.real) return "模拟，不产生费用";
  const most = Object.entries(offer.money || {}).map(([sign, x]) => `最多约 ${cash(x, sign)}`), blank = offer.money_unknown;
  if (!most.length) return blank ? `未知，${blank} 项缺少完整费率` : undefined;
  return `${most.join("，")}。按所填费率和最高用量估算，不是实际扣费${blank ? `。另有 ${blank} 项缺少完整费率，费用未知` : ""}`;
};
const notSent = (b, offer) => {
  const off = new Set(offer.waiting || []), of = (choice) => (b.unknown || []).filter((x) => off.has(x.attempt) && choice(x)).length, ask = of((x) => x.prompt), kept = of((x) => x.choice === "kept");
  return off.size ? `${off.size} 项未收到有效响应的请求${ask || kept ? `（${[ask ? `待处理 ${ask}` : "", kept ? `已暂留 ${kept}` : ""].filter(Boolean).join("，")}）` : ""}` : null;
};
/* 凡是“继续”都走这里，交出去的总带着看过的那张清单的码。me 是按下的钮；more 里 cap 是一起提到的上限，slow 是样书的快慢。
   取消、没有办成交回空，办成交回后台的回话 */
export const goOn = async (me, more = {}) => {
  const b = at.book, turn = at.turn, offer = await look("go_on_list", more.cap ? { cap: more.cap } : {});
  await learnSpots([offer.ordinary, offer.reissue]).catch(() => {});  // 认不出是第几页的，只少写页码
  if (!still(turn)) return null;
  if (offer.working) { wrong(me, "这本书正在办理。"); return null; }
  const { ordinary, reissue } = offer, lines = [...ordinary, ...reissue], unit = unitOf(offer), per = offer.per || 1, held = (n) => amtText(n / per, unit);
  const raise = more.cap ? `累计上限同时提高到 ${amtText(capCheck(more.cap, unit).value, unit)}。` : "", stop = offer.blocked ? `到这里会停下：${named(offer.blocked)}。` : "";
  if (!lines.length && stop) {
    if (!await sure(`现在没有可以发送的请求\n\n${raise}${stop}\n\n仍然继续也不会发送，这本书会停下并列出要先解决的事项。`, "仍然继续")) return null;
  } else {
    const yes = await askSend({
      ...(lines.length ? { plain: ordinary.length, again: reissue.length } : { title: "继续办理，后续请求数量未知", count: "没有已经安排好的请求，后续数量未知", yes: "确认继续" }),
      items: [...ordinary.map((x) => [titleOf(x)]), ...reissue.map((x) => [titleOf(x), true])],
      to: whoGets(b, lines.length ? lines.map((x) => x.model) : null), what: lines.length ? `${[...new Set(lines.map((x) => taskName(x.label || x.process)))].join("、")}所需的原书页图、原文或译文` : "按已确认的授权，后续任务所需的原书页图、原文或译文",
      hold: lines.length ? `${held(offer.hold)}${reissue.length ? `。原请求的 ${held(offer.old_reserved)} 仍预留` : ""}${offer.may_run_short ? "。超过剩余额度，可能发送一部分后停下" : ""}` : undefined,
      cost: costSays(b, offer), not: notSent(b, offer),
      scope: `${raise}按原来的授权继续。${offer.later ? `另有 ${offer.later} 项已经安排、还没有轮到。` : ""}之后还会生成的任务数量未知，到上限、金额保护或下一次确认时停下。${stop}` });
    if (!yes) return null;
  }
  return still(turn) ? doHere("go_on", { ...more, list: offer.token }, "", me) : null;
};
hooks.goOn = goOn;  // 别的页里要接着办的，也走同一张清单

/* --- 现在怎样，加一排动作 --- */
const toItem = (id) => { const x = $(`[data-k="item-${id}"]`); if (x) { x.scrollIntoView({ block: "center" }); x.focus({ preventScroll: true }); } };
/* 只剩等读者定的、暂留的，点继续也没有可办的，就不给这个钮 */
/* 停在上限以后又腾出了额度的，不再要他加上限 */
const shortNow = (b) => b.short_of_money && !(b.account?.next && !b.account.stop?.needs?.length);
const maySend = (b, s, n) => !b.broken && b.can.go_on && !b.moved && !b.asking && !b.sheet && !shortNow(b) && (!s.done || approved(b).length > 0) &&
  Boolean((n?.ready || 0) > (b.batches?.undone || []).reduce((sum, x) => sum + x.items, 0) || approved(b).length || (!sheets(b).length && (!s.unknown.length || s.unknown.some((x) => !x.prompt && x.choice === "none"))));
const mayReplan = (b) => unitOf(b) === "Token" && b.halted && !b.working && !b.moved && b.can.go_on && !b.sheet;
const changesOf = (b) => (b.changes?.length && !b.sheet ? el("div", { class: "warnline" }, p("模型服务的资料在确认以后变过，继续前要重新确认："), list(b.changes.map((x) => `${named(x.model)}：${x.words.join("；")}`)),
  mayReplan(b) ? acts(button("更换服务或模型", openReplan, { class: "go", "data-k": "changes-replan" })) : hint("停止发送以后，在“更换服务或模型”里按现在的资料重新确认。")) : null);
const nowBlock = (b, s) => {
  const step = goingStep(b), n = countsOf(b), fix = needsFix(b), ready = !fix && b.readable?.ready && !lost(b), readable = b.can.read || ready, wait = prompts(b), out = flying(b, n), yes = n?.approved ?? approved(b).length;
  const read = b.can.read ? button("阅读正文", () => openReading(b.web.current), { class: fix ? "" : "go", "data-k": "read" })
    : ready ? button(making(b) ? "正在生成阅读版…" : "生成并打开阅读版", (me) => readDraft(b, me), { class: "go", "data-k": "read", disabled: making(b) }) : null;
  const go_on = maySend(b, s, n) ? button("查看继续清单", (me) => goOn(me), { class: readable || keyTrouble(b) || wait.length || b.changes?.length ? "" : "go", "data-k": "go-on" }) : null;
  const a = b.account, more = b.readable?.ready && b.lacking?.length && a?.expect_unsent ? amtText(a.expect_unsent / perOf_(b), a.unit) : "", background = readable && !s.done ? beside(b, n) : null;
  return el("section", { "data-key": "now", class: "nowdoing", "data-book": b.name }, phases(b, step),
    el("h3", { class: "headline" }, headline(b, s, step, n)),
    out ? p(`在途 ${out} 项，不能撤回，可能仍会上传、返回并计费。`, { class: b.halted || s.stopping ? "warnline" : "hint" }) : null,
    b.sheet === "first" ? p("原书保存在本机，没有发送过任何内容。") : null,
    b.broken && !b.working ? p("请不要继续办理，也不要改译文。已生成的阅读版仍可阅读。求助时请提供下面“尚未完成”里的说明。", { class: "bad" }) : null,
    background ? p(background) : null,
    lost(b) && b.working ? p("阅读版的文件找不到了，停止发送以后可以修复。", { class: "bad" }) : null,
    wait.length ? p(`${wait.length} 项请求未收到有效响应。无法确认服务商是否已处理或计费，不会自动重发。`, { class: "warnline" }) : null,
    s.done || b.sheet ? null : tallyOf(n, awaiting(b)),
    acts(read, wait.length ? button("查看并逐项处理", () => toItem(wait[0].attempt), { class: readable ? "" : "go", "data-k": "handle" }) : null, go_on,
      b.can.stop ? button("停止发送", (me) => doHere("stop", {}, "", me), { "data-k": "stop", disabled: s.stopping }) : null,
      b.can.read && !fix ? button(tabName("带走和各版"), () => hooks.setTab("带走和各版"), { "data-k": "take-tab" }) : null,
      keyTrouble(b) && !b.working ? button("填写 API 密钥", () => go("connect", null, null, "", { back: b.name }), { class: "go", "data-k": "to-key" }) : null),
    b.can.stop ? hint("停止以后不再开始新请求。") : null,
    changesOf(b),
    go_on && yes ? p(`可继续的普通任务 ${n?.ready || 0} 项，已批准补发 ${yes} 项。确认清单以后才发送，补发可能重复计费。`, { class: "bad" }) : go_on && wait.length ? hint(`继续不会发送待处理的 ${wait.length} 项。`) : null,
    go_on && !b.stuck.length ? hint(b.halted ? "停止以后再继续，原来“办到成书”的确认不再生效，到下一次确认时会停下。" : awaiting(b) ? "上次离开时有任务交给了批处理。继续会先取回，再按原来的授权办理。" : "上次办理没有正常结束，可能是断电、关机或被关闭。继续会按原来的授权办理，已完成的不会重发。") : null,
    go_on && more ? hint(`继续会接着生成${b.lacking.map((x) => CALLED[x.what] || x.what).join("、")}，预计再用 ${more}，算在现有上限里。不继续也不影响阅读正文。`) : null,
    !go_on && b.can.go_on && s.unknown.length && s.unknown.every((x) => x.choice === "kept") && !b.sheet && !b.moved && !b.asking ? hint(`剩下的 ${s.unknown.length} 项都已暂留。要继续，请在“已暂留”里选不再补发或批准补发。`) : null,
    reasonOf(b) && !b.working && !(["money", "token"].includes(a?.stop?.kind) && !a.stop.needs?.length) ? p([el("b", {}, "停止原因　"), reasonOf(b)], { class: "why" }) : null,
    s.done || b.sheet || !NEXT[b.stage] ? null : p([el("b", {}, "下一步　"), (b.halted && AFTER_STOP[b.stage]) || NEXT[b.stage]]),
    b.working ? hint("可以离开。关闭窗口或浏览器页面以后仍在后台办理，电脑休眠时会中断。") : null, pulseWords(b));
};
/* 正文好了、阅读版还没做出来：先就地做一份，做好就打开，不需要先点继续，不联系服务 */
export const readDraft = (b, me) => (gaps(b) ? toFix() : makeAndOpen({ scope: "正文" }, "正在本机生成正文的阅读版。", me));
/* 有缺项还没有看过的，不替读者做：把那一块摆到眼前 */
const toFix = () => { $('[data-key="ask"]')?.scrollIntoView({ block: "center" }); return null; };

/* 还有什么没完成：哪一种、哪一样、怎样了，都是后台分好的。正文能读以后只差附项的，在 lackingBlock 里说；等逐件定的上面已经列了 */
const leftBlock = (b) => {
  const rows_ = (b.left || []).filter((x) => !x.annex && !/回音|未收到/.test(x.what));
  return rows_.length ? section("left", "尚未完成", el("ul", { class: "lists" }, rows_.map((x) => el("li", { class: ["没办成", "成品里会缺", "记录对不上"].includes(x.kind) ? "bad" : null }, el("b", {}, x.kind), `　${x.what}：${x.words}`)))) : null;
};
const kindOf = (b, x) => (b.left || []).find((y) => y.annex && y.what === x.what)?.kind;
/* 还缺哪几样附项 */
const lackingBlock = (b) => {
  if (!b.lacking?.length || b.stage === "翻译") return null;
  return el("section", { "data-key": "lacking", class: "tellme", "data-book": b.name }, el("p", {}, el("b", {}, "正文已可阅读。"), "这一版里还缺："),
    el("ul", { class: "lists" }, b.lacking.map((x) => el("li", {}, el("b", {}, x.what), kindOf(b, x) ? el("span", { class: "chip" }, kindOf(b, x)) : null, `　${x.words || x.state}`))),
    hint("原书自带的注释不受影响。补齐以后另出一版，已经导出的不会改变。"),
    acts(b.lacking.filter((x) => x.can_redo && !b.working).map((x) => button(`重新补办${x.what}…`, () => redo(b, x.what), { "data-k": `redo-${x.what}` }))), at.redo?.owner === b.book_id ? redoSheet(b, at.redo) : null);
};
/* 看着的那张单子记在手上：页面隔一会儿重画，单子也还在 */
const redo = async (b, annex) => { at.redo = { owner: b.book_id, annex, offer: await look("redo_annex", { annex }) }; hooks.redraw(); };
const redoSheet = (b, { annex, offer }) => {
  const done = () => { at.redo = null; hooks.redraw(); }, rows = offer.items || [], count = rows.reduce((n, x) => n + x.units.length, 0);
  return el("div", { class: "inset", "data-key": "redo-sheet", "data-code": offer.token }, el("h4", {}, `补办${annex}的报价`), p(offer.words), guardResign(offer.money),
    acts(offer.token && !offer.money?.resign ? button(`确认补办${annex}…`, async (me) => {
      const yes = await askSend({ title: `确认补办${annex}`, count: count ? `${count} 项，另有复审，次数未知` : undefined, items: rows.map((x) => [`${x.step} ${x.units.length} 项`]), yes: "确认并补办",
        to: whoGets(b), what: "要补办的几处对应的原文和译文", hold: Number.isFinite(offer.most) ? `这几项最多 ${amtText(offer.most / perOf_(b), unitOf(b))}，复审另计` : undefined,
        cost: `未知，没有按费率给出金额${Number.isFinite(offer.estimate) ? `。预计用量 ${amtText(offer.estimate / perOf_(b), unitOf(b))}` : ""}`,
        scope: `补办${annex}。${offer.ready ? `另有 ${offer.ready} 项已经安排、还没有发送，会一起发送。` : ""}这本书停着时会一起继续：${(b.lacking || []).filter((x) => x.what !== annex).map((x) => x.what).join("、") || "其他还没有完成的任务"}也可能发送，数量未知。都算在现有的累计上限里，到上限、金额保护或下一次确认时停下`, not: "正文和已经完成的部分" });
      if (yes && await doHere("redo_annex", { annex, token: offer.token }, "", me)) done();
    }, { class: "go", "data-k": "redo-go" }) : null, button("取消", done, { "data-k": "redo-no" })));
};

/* --- 未收到有效响应的：逐项各办各的，能点哪几个照后台给的 actions --- */
const AT = { connect: "建立连接", begin: "开始发送", write: "上传内容", head: "等待响应", body: "接收响应", check: "核对响应", done: "接收完成" };
const KIND = { truncated: "响应不完整", timeout: "等待超时", reset: "连接中断", aborted: "连接中断", no_reply: "未收到响应", refused: "无法连接", name: "无法连接", network: "无法连接", tls: "安全连接失败", certificate: "安全连接失败",
  odd_length: "响应格式异常", protocol: "响应格式异常", bad_reply: "响应格式异常", too_long: "响应过大", http_error: "服务返回错误", other: "原因未知" };
const brokeAt = (f) => [AT[f.stage], f.kind === "ok" ? "" : f.kind ? `${KIND[f.kind] || "原因未知"}${f.kind === "http_error" && f.status ? `（状态 ${f.status}）` : ""}` : f.stage ? "原因未知" : ""].filter(Boolean).join("，") || "未知";
const tookOf = (ms) => (typeof ms !== "number" ? "耗时未知" : ms < 1000 ? "不到 1 秒后中断" : `约 ${Math.round(ms / 1000)} 秒后中断`);
const bytesOf = (f) => (typeof f.received !== "number" ? "未知" : `${typeof f.declared === "number" ? `声明 ${f.declared} B，` : ""}收到 ${f.received} B${typeof f.declared === "number" ? "" : "，声明长度未知"}`);
const factRows = (b, x) => { const f = x.facts || {}; return [["中断于", brokeAt(f)], ["发送时间", `${moment(x.sent_at)}，${tookOf(f.elapsed_ms)}`], ["已收数据", bytesOf(f)], ["预留", `${amtText(x.reserved / perOf_(b), unitOf(b))}，不代表已扣费`]]; };
const clueFold = (b, x) => {
  const raw = x.copy || x.facts?.copy, line = raw ? el("p", { class: "path" }, raw) : null;
  return fold(`clue-${x.attempt}`, "对账线索", facts(["模型", named(x.model)], ["服务商请求号", x.facts?.service_id || "未知"], ["本地编号", el("span", { class: "path" }, x.attempt)], ["精确预留", fullText(x.reserved / perOf_(b), unitOf(b))]),
    line, line ? acts(button("复制线索", () => copyRaw(raw, line, "已复制对账线索。"), { class: "small", "data-k": `copy-${x.attempt}` })) : null, hint("可以在服务商网站按发送时间和模型核对用量。有计费记录的，多半是响应丢失；没有记录的，多半是没有收到。"));
};
/* 正在办、会自己接着发：停着的、只在做阅读版或收场的不算 */
const sending = (b) => { const on = (b?.jobs || []).filter((j) => j.running); return Boolean(b?.working && !b.halted && (!on.length || on.some((j) => !["停止", "网页", "取回"].includes(j.action)))); };
const deeds = (b, x) => {
  const held = amtText(x.reserved / perOf_(b), unitOf(b)), again = amtText(x.again / perOf_(b), unitOf(b)), title = named(titleOf(x)), who = { attempt: x.attempt, token: x.token }, may = (name) => (x.actions || []).includes(name);
  const approve = async (me) => {
    const going = sending(at.book), twice = "原请求可能已经计费，两次可能都收费。";
    const yes = going ? await askSend({ again: 1, title: "正在办理，批准后会随即补发这一项", count: "1 次", items: [[title, true]], yes: "批准并补发一次", to: whoGets(b, [x.model]), what: `${title}所需的原书页图、原文或译文`,
      hold: `${again}。原请求的 ${held} 仍预留`, cost: "未知，实际扣费以服务商账单为准", scope: "只这一项，只补发一次", not: "其他未收到有效响应的请求" })
      : await sure(`批准补发这一项？\n\n${title}，由 ${whoGets(b, [x.model]) || "未知"} 接收。\n${twice}\n\n新增预留：${again}\n原预留：${held}，仍保留\n范围：只这一项，只补发一次\n\n现在只记录批准，不会发送。确认继续清单以后才发送。`, "批准补发一次", "again");
    if (!yes) return;
    const got = await doHere("reissue", { ...who, now: going }, "", me);
    if (got) tell(got.sends === "now" ? "已批准，会随即补发。" : "已批准，尚未发送。确认继续清单以后才发送。");
  };
  return {
    keep: may("keep_waiting") ? (me) => doHere("keep_waiting", who, "已暂留，预留保留。以后可以在“已暂留”里改选。", me) : null,
    decline: may("decline_reissue") ? async (me) => {
      if (await sure(`不再补发这一项？\n\n${title}\n\n这一项按未完成结束，译文会缺少对应的结果。\n原请求的 ${held} 仍预留，实际费用未知；以后收到响应，按实际更正。\n不会发送新请求。`, "确认不再补发")) await doHere("decline_reissue", who, "已记为不再补发。原请求的费用仍未知。", me);
    } : null,
    approve: may("reissue") ? approve : null };
};
const lostRow = (b, x, words, more = null) => itemRow({ id: x.attempt, title: named(titleOf(x)), words, rows: factRows(b, x), ...deeds(b, x), more: [more, clueFold(b, x)] });
const unknownBlock = (b, s) => {
  if (!s.unknown.length) return null;
  const wait = prompts(b), kept = s.unknown.filter((x) => x.choice === "kept"), yes = approved(b), rest = s.unknown.filter((x) => !wait.includes(x) && !kept.includes(x) && !yes.includes(x));
  const why = (x) => (!(x.actions || []).includes("reissue") && x.why_not ? hint(`暂时不能批准补发：${named(x.why_not)}。`) : null);
  return el("section", { "data-key": "unknown", "data-book": b.name, "data-code": s.unknown.map((x) => `${x.attempt}${x.choice}${x.prompt}${x.token}`).join() }, wait.length ? [el("h3", {}, `待处理 ${wait.length} 项`),
    itemList(wait.map((x) => lostRow(b, x, x.choice === "stale" ? "先前的批准已经失效，没有发送。要补发，请重新批准。" : "未收到有效响应，服务商是否已处理或计费未知。", why(x))), "待处理")] : null,
    rest.length ? [el("h3", {}, `等待结果 ${rest.length} 项`), itemList(rest.map((x) => lostRow(b, x, x.ready ? "未收到有效响应，由程序继续核对，不需要处理。" : `未收到有效响应。发送满两分钟以后才能处理，还差约 ${Math.max(1, Math.ceil(120 - x.age_seconds))} 秒。`)), "等待结果")] : null,
    yes.length ? fold("approved", `已批准 ${yes.length} 项`, p(sending(b) ? "正在办理，会随即补发。" : "还没有发送。确认继续清单以后才发送。"), itemList(yes.map((x) => lostRow(b, x, `补发一次，新增预留 ${amtText(x.again / perOf_(b), unitOf(b))}。`)), "已批准")) : null,
    kept.length ? fold("kept", `已暂留 ${kept.length} 项`, p("不会自动发送。预留保留，费用未知。"), itemList(kept.map((x) => lostRow(b, x, null, why(x))), "已暂留")) : null);
};
/* --- 交给批处理的：每一批现在怎样、查一次、取消；整批没有结果、没有回音的，对着一张单子定一次 --- */
const batchSheet = (b, x, lost_) => {
  const settle = (choice, more = {}) => (me) => doHere("batch_settle", { batch: x.batch, token: x.token, choice, ...more }, "", me), k = (name) => ({ "data-k": `batch-${name}-${x.batch}` });
  const sorry = async (title, words, yes, choice, me, more) => { if (await sure(`${title}\n\n${words}`, yes, choice === "批准补发" ? "again" : undefined)) await settle(choice, more)(me); };
  const twice = `原来那一批可能已经计费，补发可能重复收费，最多 ${x.items} 项。\n新增预留：${amtText(x.again / perOf_(b), unitOf(b))}\n原预留：${amtText(x.reserved / perOf_(b), unitOf(b))}，仍保留`;
  const later = sending(b) ? "书正在办理，批准后会随即发送。" : "现在只记录批准，不会发送。确认继续清单以后才发送。";
  return el("div", { class: "inset", "data-code": x.token }, el("h4", {}, lost_ ? `整批未收到有效响应，${x.items} 项` : `整批没有结果，${x.items} 项`), p(named(x.words)), lost_ && x.choice === "kept" ? hint("已暂留。以后找到结果照常取回，现在也可以改选。") : null,
    acts(...(lost_ ? [x.choice === "kept" ? null : button("暂留", settle("先留着"), k("keep")),
      button("不再补发…", (me) => sorry(`这 ${x.items} 项都不再补发？`, "这几项按未完成结束，译文会缺少对应的结果。原预留仍保留，实际费用未知。不会发送新请求。", "确认不再补发", "不再补发", me), k("no")),
      ...(x.can_reissue ? [button("批准补发，仍走批处理…", (me) => sorry(`批准这 ${x.items} 项再交一批？`, `${twice}\n\n${later}`, "批准补发一次", "批准补发", me), { class: "again", ...k("again") }),
        button("批准补发，改即时…", (me) => sorry(`批准这 ${x.items} 项即时补发？`, `${twice}\n\n${later}`, "批准补发一次", "批准补发", me, { now: true }), { class: "again", ...k("again-now") })] : [])]
      : [button("再交一批", settle("再交一批"), k("again")), button("改成即时办理", settle("即时办理"), k("now")), button("暂不办", settle("暂不办"), k("leave"))])));
};
const batchBlock = (b) => {
  const x = b.batches;
  if (!x?.batches?.length) return null;
  const away = x.batches.filter((y) => y.state !== "fetched"), back = x.batches.filter((y) => y.state === "fetched"), out = b.moved ? [] : away.filter((y) => ["submitted", "unsure"].includes(y.state) || (y.state === "lost" && !b.working)), waits = away.filter((y) => y.state !== "lost");
  const row = (y) => [y.name, named(y.model), cell("n", String(y.items)), [y.said, y.remote_state && y.state === "submitted" ? `，服务商状态 ${y.remote_state}` : "", y.cancel_asked_at ? y.cancel_sent_at ? "，已请求取消" : "，取消请求尚未确认" : "", y.words ? `。${y.words}` : ""],
    moment(y.submitted_at), y.state === "fetched" ? moment(y.ended_at) : y.keep_until ? moment(y.keep_until) : "未知",
    y.state === "submitted" && !y.cancel_asked_at && !b.moved ? button("取消这一批…", async (me) => {
      if (await sure(`取消这一批？\n\n${y.name}，${y.items} 项，${named(y.model)}。\n已经办完的照样收费，也照样取回。没有办到的不会自动重办，由你决定。`, "确认取消")) await doHere("batch_cancel", { batch: y.batch }, "", me);
    }, { class: "small", "data-k": `batch-cancel-${y.batch}` }) : ""];
  const seen = (rows, last) => table(["轮次", "模型", "#项数", "状态", "提交", last, ""], rows.map(row), { "aria-label": "批处理" });
  return section("batches", "批处理", waits.length ? p(`${waits.reduce((n, y) => n + y.items, 0)} 项已交给批处理，等待取回。可以关闭程序，以后再取。`) : null,
    away.length ? seen(away, "取回期限") : null, sheets(b).length ? [(x.undone || []).map((y) => batchSheet(b, y, false)), (x.lost || []).map((y) => batchSheet(b, y, true))] : null,
    out.length ? acts(button("现在查一次", (me) => doHere("batch_ask", {}, "", me), { "data-k": "batch-ask" })) : null, out.length ? hint("只取回结果并记账，不发送新请求；停着的书取回以后仍停着。") : null,
    back.length ? fold("batches-back", `已取回 ${back.length} 批`, seen(back, "取回")) : null);
};
/* 已经了结的：只能看 */
const closedWords = (x) => (x.account === "settled" ? `${x.choice === "used" ? "已补发一次。" : x.choice === "declined" ? "已选择不再补发。" : ""}原请求的响应后来收到，已按实际用量结清。`
  : x.account === "released" ? "已确认原请求没有受理，预留已释放。" : x.choice === "declined" ? "已选择不再补发。原请求的费用仍未知，预留保留。" : x.choice === "used" ? "已补发一次。原请求的费用仍未知，预留保留。" : "已结束。原请求的费用仍未知，预留保留。");
const closedRows = (b, got) => (got.closed?.length ? itemList(got.closed.map((x) => itemRow({ id: `closed-${x.attempt}`, title: named(titleOf(x)), words: closedWords(x), rows: factRows(b, x), more: clueFold(b, x) })), "处理记录") : p("没有处理过的请求。"));
/* 段号换成第几页：头一回见到的先问，问到了再画一次 */
let asked = { turn: -1, ids: new Set() };
const learnUnits = (b) => {
  if (asked.turn !== at.turn) asked = { turn: at.turn, ids: new Set() };
  const turn = at.turn, ids = (b.unknown || []).flatMap((x) => x.units || []).filter((u) => /^U\d{4,}$/.test(u) && !asked.ids.has(u));
  if (!ids.length) return;
  for (const u of ids) asked.ids.add(u);
  learnSpots(ids).then(() => { if (still(turn)) hooks.redraw(); }).catch(() => {});  // 问不到就只写工序名
};

/* --- Token 上限和逐件明细 --- */
const accountItems = (got) => {
  const n = (v) => cell("n", v === null || v === undefined ? "" : got.unit === "Token" ? whole(v) : String(v)), when = (t) => (typeof t === "number" ? new Date(t * 1000).toLocaleString("zh-CN") : t || "");
  return [got.items?.length ? table(["发送时间", "工序", "办理方式", "对象", "服务和模型", "状态", "#输入", "#缓存读", "#缓存写", "#输出", "#其中思考", "#计入", "说明"], got.items.map((x) => [when(x.at), `${x.label}${x.why && x.why !== "首发" ? `（${x.why}）` : ""}`, x.way || "", x.units.slice(0, 3).join("、") + (x.units.length > 3 ? " 等" : ""),
    named(x.model), x.result, n(x.input), n(x.cache_read), n(x.cache_write), n(x.output), n(x.reasoning), cell("n", got.unit === "Token" ? whole(x.charged) : fullText(x.charged / got.per, got.unit)),
    [x.held_because, ...(x.corrections || []).map((c) => `响应迟到，按实际更正 ${whole(c.from)} → ${whole(c.to)}`)].filter(Boolean).join("；")]), { class: "ledger", "aria-label": "逐件明细" }) : p("还没有发送过。"),
    hint(`单位是${got.unit}，未取整。合计是输入、缓存读、缓存写、输出四项之和，思考已算在输出里。`)];
};
const byProcess = (got) => {
  const COLS = ["input", "cache_read", "cache_write", "output", "reasoning", "total"], n = (v) => cell("n", v === null || v === undefined ? "" : got.unit === "Token" ? whole(v) : String(v));
  const row = (r, first, second) => [first, second, n(r.calls), ...COLS.map((k) => n(r[k])), cell("n", r.estimated ? String(r.estimated) : ""), cell("n", r.usd || "")];
  return [got.rows.length ? table(["工序", "模型", "#发送", "#输入", "#缓存读", "#缓存写", "#输出", "#其中思考", "#合计", "#按最高值计入的项", "#约美元"],
    [...got.rows.map((r) => row(r, r.label || r.process, named(r.model || ""))), ...(got.total ? [row(got.total, el("b", {}, "合计"), "")] : [])], { class: "ledger", "aria-label": "各工序各模型" }) : p("还没有发送过。"),
    got.usd_note ? p(got.usd_note, { class: "hint" }) : null];
};
const accountBlock = (b) => {
  const a = b.account;
  if (!a) return null;
  const unit = a.unit, said = (n) => amtText(n / perOf_(b), unit), held = a.in_flight + a.uncertain + a.estimated, over = a.left < 0;
  const ahead = !(a.expect_unsent === null || a.expect_unsent === undefined || b.stage === "办完了" || b.sheet);
  const node = section("account", unit === "Token" ? "Token 上限" : "用量上限",
    costTable([["剩余额度", over ? el("span", { class: "bad" }, `超出 ${said(-a.left)}`) : said(a.left)], ["累计上限", said(a.cap)], ["已用", said(a.used), "按响应报告的用量"],
      ["未结清预留", said(held), held ? `在途 ${said(a.in_flight)}，结果不明 ${said(a.uncertain)}${a.estimated ? `，缺少可靠用量、按最高值计入 ${said(a.estimated)}` : ""}` : null], ahead ? ["后续预计", said(a.expect_unsent), "估算，不占额度"] : null], unit === "Token" ? "Token 上限" : "用量上限"),
    a.usd && !a.money ? hint(usdWords(a.usd)) : null, hint(`${unit === "Token" && b.real ? TOKEN : FAKE}。`),
    unit === "Token" ? exactFold([over ? ["超出额度", -a.left] : ["剩余额度", a.left], ["累计上限", a.cap], ["已用", a.used], ["在途", a.in_flight], ["结果不明", a.uncertain], ["按最高值计入", a.estimated], ...(ahead ? [["后续预计", a.expect_unsent]] : [])], "exact-cap") : null);
  node.dataset.book = b.name;
  return node;
};
/* 逐件的宽表和处理记录放在两列下面；数没变就是同一块，展开着的不闪 */
const recordsBlock = (b) => (b.account ? panel("records", `${b.account.committed}|${b.account.used}|${(b.unknown || []).map((x) => `${x.attempt}${x.choice}`).join()}`, () => {
  const node = section("records", "记录",
    lazyFold("ledger-items", "用量明细（逐件）", () => look("account"), accountItems), lazyFold("ledger", "参考费用及依据（各工序、各模型）", () => look("ledger"), byProcess),
    b.real ? lazyFold("closed", "未收到响应的处理记录", async () => { const got = await look("unknown"); await learnSpots(got.closed || []).catch(() => {}); return got; }, (got) => [closedRows(b, got)]) : null);
  node.dataset.book = b.name;
  return node;
}) : null);
/* 上限不够：建议只填进格子，看过清单、确认了才变 */
export const adoptField = (suggest, unit, box, why) => (suggest ? el("p", { class: "adopt" }, `建议上限 ${amtText(suggest, unit)}`, button("采用建议", () => { box.value = capText(suggest, unit); box.dispatchEvent(new Event("input")); box.focus(); }, { class: "small", "data-k": "adopt" }), el("small", {}, `${why ? `${why}。` : ""}只填入格子，确认以后生效。`)) : null);
const raiseBlock = (b) => {
  if (!b.short_of_money || b.working || b.moved) return null;
  const a = b.account, unit = unitOf(b), was = b.money.budget_limit_micros, suggest = a?.suggest_cap && a.suggest_cap / perOf_(b);
  const box = el("input", { type: "text", inputmode: unit === "Token" ? "text" : "decimal", "data-k": "cap", placeholder: "填写累计总数", "aria-describedby": "raise-said" });
  const said = el("p", { class: "hint", id: "raise-said", "aria-live": "polite" });
  const yes = button("查看提高后的继续清单", (me) => goOn(me, { cap: capCheck(box.value, unit).text }), { class: "go", disabled: true, "data-k": "raise" });
  const told = () => {
    const got = capCheck(box.value, unit), low = got.value && got.value <= was;
    wrong(box, !box.value.trim() ? "" : got.error || (low ? `要高于现在的 ${amtText(was, unit)}` : ""));
    yes.disabled = !got.value || low;
    said.textContent = yes.disabled ? "" : `累计上限改为 ${amtText(got.value, unit)}，比现在多 ${amtText(unit === "Token" ? got.value - was : Number((got.value - was).toFixed(6)), unit)}。`;
  };
  for (const e of ["input", "carried"]) box.addEventListener(e, told);
  return el("section", { class: "warn", "data-key": "raise", "data-book": b.name, "data-code": String(was) }, el("h3", {}, "累计上限不够发送下一项"), p(`没有超支。现在的累计上限是 ${amtText(was, unit)}，提高以后才能继续。已完成的都保留。`),
    adoptField(suggest > was ? suggest : null, unit, box, "按已占用和后续预计，留有余量"), field(`累计上限改为（${unit === "Token" ? "Token，可填 800K、1.5M、80万" : unit}）`, box), said, acts(yes));
};

/* --- 更换服务或模型：停着才换，确认了才生效 --- */
let replanTurn = 0;
/* guard 是金额保护那一格，重算一回还用同一块，核过价的那一勾才留得住 */
const loadReplan = async (asked_, guard = null) => {
  const turn = at.turn, mine = replanTurn += 1, first = !at.replan;
  const [offer, got] = await Promise.all([talk("/sheet", { kind: "replan", ...asked_, book: at.name, book_id: at.id }), lookAll("connections")]);
  if (!still(turn) || mine !== replanTurn) return;
  const b = at.book, unit = unitOf(offer), scale = offer.per || 1, granted = (offer.granted_cap ?? 0) / scale, est = offer.estimate;
  const cap = el("input", { type: "text", value: asked_.cap ? capText(capCheck(asked_.cap, unit).value, unit) || asked_.cap : capText(granted, unit), "data-k": "replan-cap" });
  let yes = null;
  const dirty = () => { if (!yes) return; fine = false; gate(); said.textContent = "选择已改变，请重新计算以后再确认。"; };
  const planNow = () => { const keep = cache?.value(), by = way?.value(); return { ...plan.value(), ...(keep ? { cache: keep } : {}), ...(by ? { "批处理": by } : {}) }; };
  const again = (chosen_) => { fine = false; gate(); return loadReplan({ plan: chosen_, cap: capRead(cap.value, unit), ...guard.ask() }, guard); };
  const recount = () => { const why_ = capCheck(cap.value, unit).error; wrong(cap, why_ || ""); return why_ ? undefined : again(planNow()); };
  const changed = () => at.replanDo.dirty();
  changed.now = () => Promise.resolve(at.replanDo.recount()).catch(fail);
  changed.quiet = () => at.replanDo.gate();
  guard ||= guardForm("replan", changed);
  let fine = Boolean(asked_.plan);
  const why = el("p", { class: "bad", "aria-live": "polite" }), keys = keyGate({ changed: () => gate() }), gate = () => { const w = guard.why() || keys.why(); yes.disabled = !fine || Boolean(w); why.textContent = w; };
  at.replanDo = { dirty, recount, gate };
  const plan = planFields(got, offer.plan, dirty);
  const cache = offer.cache ? cachePick(offer, { now: (asked_.plan ? asked_.plan.cache : offer.plan?.cache) ?? null, changed: dirty, key: "replan-cache" }) : null;
  const way = offer.batch ? wayPick(offer, { now: offer.batch.chosen, changed: dirty, key: "replan-way" }) : null;
  const advice = advicePanel(offer, { models: modelList(got), key: "replan-advice", pick: (step, ref) => { const now = planNow(); return again({ ...now, processes: { ...now.processes, [step]: ref } }).catch(fail); } });
  cap.addEventListener("input", dirty);
  const once = atOnceBox("replan-once", b?.at_once), sends = offer.sends_to?.length ? offer.sends_to : sendsFrom(got, offer.plan);
  const said = el("p", { class: "hint", "aria-live": "polite" }, asked_.plan ? "" : "改好以后点“重新计算”，才能确认。");
  yes = button("确认更换并继续…", async (me) => {
    if (!await guard.agree()) return;
    const range = !est ? undefined : est["低"] === undefined ? amtText(est["预计"] / scale, unit) : `${amtText(est["低"] / scale, unit)} 至 ${amtText(est["高"] / scale, unit)}`, given = new Set(offer.agreed || []), twice = approved(b).filter((x) => given.has(x.attempt)), yes_ = approved(b).length - twice.length;
    const go_ = await askSend({ title: "确认更换服务或模型，并继续办理", count: "未知，按剩余的任务发送", yes: "确认更换并继续", again: twice.length, items: twice.map((x) => [titleOf(x), true]), to: sends.map((s) => `${s.label}（${s.host}）`).join("、") || undefined, what: "剩余任务所需的原书页图、原文和译文",
      hold: `逐项预留，合计不超过累计上限 ${amtText(asked_.cap ? capCheck(asked_.cap, unit).value : granted, unit)}${range ? `。本阶段从头估算 ${range}` : ""}`, cost: offer.usd ? usdWords(offer.usd) : "未知，所选模型没有填写完整的费率",
      scope: "按原来的授权继续，之后的任务使用新的选择。到上限、金额保护或下一次确认时停下", not: `已完成的部分${prompts(b).length ? `；待处理的 ${prompts(b).length} 项` : ""}${yes_ ? `；已批准的 ${yes_} 项补发会失效，需要重新批准` : ""}` });
    if (go_ && await doHere("accept_replan", { token: offer.token, ...asked_, ...once.value() }, "", me)) { at.replan = null; hooks.redraw(); tell("正在按新的选择继续。"); }
  }, { class: "go", disabled: true, "data-k": "replan-go" });
  guard.lay(offer.money ?? undefined);
  keys.lay(offer.plan, got);
  gate();
  at.replan = el("section", { "data-key": "replan", "data-book": at.name, "data-code": offer.token }, el("h3", {}, "更换服务或模型"),
    sums(["现在的累计上限", amt(granted, unit)], offer.spent === undefined ? null : ["已占用", amt(offer.spent / scale, unit)], est ? ["本阶段从头估算", est["低"] === undefined ? amt(est["预计"] / scale, unit) : `${amtText(est["低"] / scale, unit)} 至 ${amtText(est["高"] / scale, unit)}`] : null),
    ...(est?.words || []).map((word) => hint(word)),
    p(offer.usd ? usdWords(offer.usd) : "费用未知：所选模型没有填写完整的费率。", { class: "hint" }),
    el("div", { class: "sends" }, el("h4", {}, "更换以后的接收方"), sendsList(sends)),
    advice, plan.rows, way?.node, batchTold(offer), cache?.node, once.row, adoptField(offer.suggest_cap > (offer.granted_cap ?? 0) ? offer.suggest_cap / scale : null, unit, cap), field("累计上限", cap), guard.node, keys.node, said, why,
    acts(button("重新计算", recount, { "data-k": "replan-again" }), yes,
      button("取消更换", () => { at.replan = null; hooks.redraw(); }, { "data-k": "replan-no" })));
  hooks.redraw();
  if (first) at.replan.scrollIntoView({ block: "start" });
};
const openReplan = () => loadReplan({});
hooks.openReplan = openReplan;  // 金额保护那里“更换该工序模型”也到这一张

/* --- 细节 --- */
const stepRow = (s) => {
  const words = (s.total !== null ? `${s.done} / ${s.total} 项` : `${s.done} 项，总数待定`) + (s.failed ? `，未办成 ${s.failed} 项` : "");
  return [s.name, el("progress", { max: s.total || Math.max(s.sent, 1), value: s.done, "aria-label": s.name }), words];
};
const pageRow = (b) => {
  if (b.pages <= 60) return el("div", { class: "pages" }, Array.from({ length: b.pages }, (_, i) => button(String(i + 1), () => showPage(thisBook(), i + 1), { "aria-label": `查看原书第 ${i + 1} 页` })));
  const no = el("input", { type: "number", min: 1, max: b.pages, value: 1, "aria-label": "原书第几页", "data-k": "page" });
  return el("div", { class: "pages" }, "第", no, `页，共 ${b.pages} 页`, button("查看这一页", () => showPage(thisBook(), Math.min(b.pages, Math.max(1, Number(no.value) || 1))), { "data-k": "page-go" }));
};
/* 上一条命令没办成时说的话。清单对不上的一件没有发，要照实说；它和缺项待确认是同一个退出码，靠 why 分开。同一种命令后来又办过的，旧话不再摆 */
const JOB_NAMES = { "继续": "继续发送", "委托": "确认发送试读", "首次委托": "确认发送试读", "试译": "发送中文样稿", "确认开工": "确认试读后的报价", "确认报价": "确认正式报价", "确认换服务": "更换服务或模型", "确认补办": "补办附项",
  "网页": "生成阅读版", "取回": "取回批处理结果", "重制": "更新阅读版", "先收着": "收进书房", "停止": "停止发送", "查错": "模型检查", "牵连": "相关改动检查" };
export const saidBlock = (b) => {
  const sayings = b.jobs.filter((j, i) => !j.running && ![0, 7].includes(j.code) && (j.said || j.why === "list") && !b.jobs.slice(i + 1).some((x) => x.action === j.action) &&
    (j.why === "list" || (!(j.code === 5 && b.asking && !j.action.startsWith("确认")) && !(j.code === 3 && b.halted && j.action !== "停止"))));
  return sayings.slice(-1).map((j) => (j.why === "list" ? el("section", { class: "warn", "data-key": "said", "data-book": b.name }, el("h3", {}, "清单已变化，没有发送"), p(`确认以后情况又有变化，没有发送${/什么都没有动/.test(j.said || "") ? "，累计上限也没有改动" : ""}。请重新查看继续清单。`),
    j.said ? fold("said-more", "详细说明", el("pre", { class: "said" }, j.said)) : null)
    : el("section", { class: j.code === 3 ? null : "warn", "data-key": "said", "data-book": b.name }, el("h3", {}, `“${JOB_NAMES[j.action] || j.action}”没有完成`), el("pre", { class: "said" }, j.said))));
};
const movedBlock = (b) => (b.moved && !b.working ? el("section", { class: "warn", "data-key": "moved", "data-book": b.name }, el("h3", {}, "这本书换了位置"), p(`${b.moved}。`), p("继续发送以前要确认在这里办理。自己改译文和更新阅读版不受影响。"),
  acts(button("原位置不再办理，在这里继续", async (me) => { if (await doHere("confirm_place", {}, "", me)) tell("已记录，以后在这里办理。原位置如果还留有一份，请不要在那边继续，否则两处会各自计费。", true); }, { class: "go", "data-k": "place" }))) : null);
const ledgerElsewhere = (b) => (b.ledger_notice ? el("section", { class: "warn", "data-key": "elsewhere" }, el("h3", {}, "样书的收件记录在别处"), p(b.ledger_notice),
  acts(button("指定收件记录", () => openWindow({ action: "pick_ledger", book: at.name, book_id: at.id }, () => { at.last = ""; hooks.refresh(); }), { class: "go", "data-k": "ledger-file" }))) : null);
/* 一屏只留头一个实心的钮。只动每回新造的块，单子和常驻的那几块自己管 */
const oneSolid = (blocks) => {
  let seen = false;
  for (const x of blocks.filter(Boolean)) for (const y of x.querySelectorAll("button.go")) { if (seen) y.classList.remove("go"); seen = true; }
  return blocks;
};
export const drawWork = (b) => {
  learnUnits(b);
  const s = situation(b), fix = needsFix(b), product = productBlock(b);
  const finished = b.steps.filter((x) => x.total !== null && x.done >= x.total), going = b.steps.filter((x) => !finished.includes(x));
  const steps = (rows_) => table(null, rows_.map(stepRow), { class: "steps", "aria-label": "各步进度" });
  const naming = !b.sheet && b.connector !== "fake_main" && ["翻译", "作注和导读", "出网页"].includes(b.stage);
  const slow = !b.real && b.can.go_on && !b.moved && !b.asking ? slowPicker() : null;
  const left = [...oneSolid([fix ? product : null, nowBlock(b, s), ...saidBlock(b), stopBlock(b), movedBlock(b), ledgerElsewhere(b), batchBlock(b), unknownBlock(b, s), raiseBlock(b), stuckBlock(b), fix ? null : product, lackingBlock(b)]), b.asking ? null : leftBlock(b)];
  const money = [costBlock(b), accountBlock(b), guardBlock(b)];
  return [...(b.sheet ? [...left, b.moved ? null : dealBlocks(b), ...money] : [cols(left, money)]),
    mayReplan(b) && at.replan ? at.replan : null,
    b.new_names.length ? section("new-names", "译者新报的名字", p(b.new_names.map((n) => `${n.source} → ${n.translation}`).join("；")), hint(`${b.new_names_note}。`)) : null,
    naming ? panel("names", "", () => namesPanel()) : null,
    recordsBlock(b),
    section("details", "细节",
      b.steps.length ? fold("steps", `各步进度（完成 ${finished.length} / ${b.steps.length} 步）`, going.length ? steps(going) : null, finished.length ? steps(finished) : null) : null,
      b.sent ? fold("sent", "发送记录", p(b.sent)) : null,
      b.pages ? fold("pages", `原书页（${b.pages} 页）`, pageRow(b)) : null,
      mayReplan(b) ? fold("replan-fold", "更换服务或模型", p("也可以改同时发送的请求数。已完成的都保留，之后的任务使用新的选择。"), acts(button("查看更换后的报价", openReplan, { "data-k": "replan" }))) : null,
      slow ? fold("slow", "演示选项", slow.row, acts(button("按这个速度继续…", (me) => goOn(me, { slow: slow.value() }), { "data-k": "slow-go" }))) : null)];
};
