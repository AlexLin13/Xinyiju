/* 办理页：办到哪一步、能不能离开、账、要你决定的。
   动作一排固定在题目下面，位置不随后面的内容变；晚到的内容只往下添。 */
import { FAKE, TOKEN, acts, amt, amtText, at, button, capRead, capText, cell, doHere, el, facts, field, fold, fullText, go, hint, hooks, lazyFold, lib, look, lookAll,
  named, openReading, openWindow, p, panel, section, showPage, still, sums, sure, table, talk, tell, thisBook, tick, unitOf, whole } from "./workbench_base.js";
import { productBlock } from "./workbench_book.js";
import { namesPanel, dealBlocks } from "./workbench_deal.js";
import { costBlock, guardBlock, guardForm, guardResign, stopBlock } from "./workbench_money.js";
import { atOnceBox, keyGate, planFields, sendsFrom, sendsList, slowPicker, usdWords } from "./workbench_open.js";
import { idle } from "./workbench_revise.js";

/* --- 现在是什么情形 --- */
const reasonOf = (b) => b.state.split("，原因：")[1] || "";
const stuckWords = (b) => b.stuck.map((c) => `${c.kind} ${c.case}（已经用了 ${amtText(c.spent, unitOf(b))}）`).join("、");
const giveUp = (b) => b.stuck.map((c) => button(`放弃 ${c.case} 这张单子`, async () => {
  if (!await sure(`放弃${c.kind} ${c.case} 这张单子？\n\n没发出去的不再发，不花钱。${c.spent ? `已经发出去的记着 ${amtText(c.spent, unitOf(b))}，不退；没有回音的照最高的记，以后回件到了照实更正。` : "这张单子还没有花钱。"}先前交回来的建议都还在，以后可以照样再问。`, "放弃")) return;
  await idle();
  const got = await talk("/do", { action: "revise_give_up", book: at.name, book_id: at.id, case: c.case });
  tell(got.said, true);
  at.last = "";
  await hooks.refresh(true);
}));
/* 改书页签上也说一声：不收清，别的都问不了 */
export const stuckBlock = (b) => b.stuck.length && !b.working ? el("section", { class: "warn", "data-key": "stuck", "data-book": b.name }, el("h3", {}, "有一张查错的单子断在半路"),
  p(`${stuckWords(b)}还没有收清。继续办理就把它收完；不想问了可以放弃。没收清以前，别的查错和牵连都问不了；自己动手改不受影响。`),
  reasonOf(b) ? hint(`停在这里的原因：${reasonOf(b)}`) : null,
  acts(b.can.go_on && !b.moved ? button("继续办理", () => doHere("go_on"), { class: "go" }) : null, giveUp(b))) : null;
const keyTrouble = (b) => b.real && b.halted && /钥匙|状态 40[123]/.test(reasonOf(b));
export const situation = (b) => {
  const job = b.jobs[b.jobs.length - 1], busy = b.jobs.find((j) => j.running);
  return { job, busy, stopping: b.jobs.some((j) => j.running && j.action === "停止"), done: b.stage === "办完了" && !b.halted && !b.working && !b.stuck.length, unknown: b.unknown || [] };
};

/* --- 一排阶段 --- */
const LINE = [["识书", /识书/], ["读页", /试读|读页|重读|开工单/], ["定名", /定名|报价/], ["译校", /翻译/], ["通读", /通读/], ["可读", null], ["补注", /作注|导读/]];
const phaseNow = (b, step) => {
  if (b.stage === "办完了") return LINE.length;
  if (b.sheet === "first") return 0;
  if (/作注|导读/.test(b.stage)) return 6;
  if (b.stage === "出网页") return 5;
  if (b.stage === "翻译") return step && /通读/.test(step.name) ? 4 : 3;
  const n = LINE.findIndex(([, x]) => x && x.test(b.stage));
  return n < 0 ? 1 : n;
};
const phases = (b, step) => {
  const now = phaseNow(b, step), ready = Boolean(b.readable?.ready || b.web.versions.length), off = b.stage === "办完了" ? !b.steps.some((s) => /注|导读/.test(s.name)) : false;
  return el("ol", { class: "phases", "aria-label": "办到哪一段" }, LINE.map(([name], i) => {
    const state = name === "可读" ? (ready ? "done" : now === i ? "now" : "") : name === "补注" && off ? "skip" : i < now ? "done" : i === now ? "now" : "";
    return el("li", { class: state, "aria-current": state === "now" ? "step" : null }, name, el("small", {}, { done: "办好了", now: b.working ? "正在办" : b.sheet === "first" ? "还没开始" : "停在这里", skip: "没有选", "": "还没到" }[state]));
  }));
};
const goingStep = (b) => b.steps.find((s) => s.total === null || s.done < s.total) || null;
const DOING = { "对校": "逐页核对", "照录": "逐页照录", "看接缝": "核对页与页的接缝" };
const headline = (b, s, step) => {
  if (b.broken && !b.working) return "办理记录对不上，停在这里";
  if (s.stopping) return b.halted ? "已停发，正在收在外的件" : "正在停发，等书库确认";
  if (b.sheet) return { first: "收在书房里，什么都没有发", start: b.tried ? b.tried.headline : "试读停下了，照录和中文各到哪一步看下面", quote: "全书读完了，等你看报价" }[b.sheet];
  if (s.done) return b.can.read ? "办好了，可以读了" : "办好了";
  if (b.working) { if (/先收着/.test(b.stage)) return "正在开始"; const now = step ? step.name.split("·").pop() : b.stage; return `正在${DOING[now] || now}`; }
  if (b.halted) return b.waiting?.in_flight ? `已停发，另有 ${b.waiting.in_flight} 件在外` : "已停发";
  return `${b.stage}，现在没有窗口在办`;
};
/* 读者看得懂的数：办完、在办、待处理、没办成。发出去的不算完成 */
const tallyOf = (b, step) => {
  if (!step) return null;
  const out = b.waiting?.in_flight || 0, left = step.total === null ? null : Math.max(0, step.total - step.done - out);
  const verb = /对校|核/.test(step.name) ? ["已核", "页"] : /照录|抄/.test(step.name) ? ["已抄", "页"] : ["办完", "件"];
  return el("p", { class: "tally" }, el("b", {}, step.total === null ? `${verb[0]} ${step.done} ${verb[1]}，总数待定` : `${verb[0]} ${step.done} / ${step.total} ${verb[1]}`),
    el("span", {}, [`在办 ${out}`, left === null ? "" : `待处理 ${left}`, step.failed ? `没办成 ${step.failed}` : "", b.unknown?.length ? `没有回音 ${b.unknown.length}` : ""].filter(Boolean).join(" · ")));
};
const NEXT = { "识书": "试读挑好的几页，试完停下给你看。", "试读": "试完停下，等你看过再定要不要办整本。", "正式读页": "定中文目录和译名，再出正式报价。合你签的条件、中间又没有停发过，才接着开译，不然停下给你看。", "重读": "补定名字，再重出一次报价等你确认。",
  "定名": "出正式报价。合你签的条件、中间又没有停发过，才接着开译，不然停下给你看。", "翻译": "校对，再把中文从头通读一遍，然后就能先读。", "作注和导读": "注和导读办好以后，阅读版会补上。", "出网页": "做成阅读版。" };
/* 停发过的，贯通许可没有了：定完名一定停下等点头 */
const AFTER_STOP = { "正式读页": "定中文目录和译名，再出正式报价，等你点头才开译。", "定名": "出正式报价，等你点头才开译。" };
const clock = (t) => (t ? new Date(t * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : "");
const ago = (now, t) => { const s = Math.max(0, now - t); return s < 90 ? "刚刚" : s < 3600 ? `${Math.round(s / 60)} 分钟前` : `今天 ${clock(t)}`; };
const pulseWords = (b) => {
  const x = b.pulse || {};
  if (!b.working || !x.sent_at) return null;
  return hint([x.heard_at ? `最近一次回音 ${ago(x.now, x.heard_at)}` : "还没有收到过回音", x.retry_at ? `对方暂时不收，${clock(x.retry_at)} 再试` : "",
    b.sent.includes("每分钟额度") ? "有几件在等对方的每分钟额度，额度到了自己接着发" : ""].filter(Boolean).join("；"), "。");
};
const leaveWords = (b) => (b.working ? hint("可以离开，关窗口以后在托盘接着办；用浏览器开的，关掉页面也照样办。电脑休眠时会中断。") : null);

/* --- 动作：一排，次序固定 --- */
const nowBlock = (b, s) => {
  const step = goingStep(b), done = headline(b, s, step), readable = b.can.read || b.readable?.ready;
  const read = b.can.read ? button(lib.reading?.[b.book_id] ? "接着读" : "读正文", () => openReading(b.web.current), { class: "go", "data-k": "read" })
    : b.readable?.ready ? button("读正文", () => readDraft(b), { class: "go", "data-k": "read" }) : null;
  const go_on = b.can.go_on && !s.done && !b.moved && !b.asking && !b.sheet && !b.short_of_money ? button("继续办理", () => doHere("go_on"), { class: readable || keyTrouble(b) || s.unknown.length ? "" : "go", "data-k": "go-on" }) : null;
  const a = b.account, more = b.readable?.ready && b.lacking?.length && a?.expect_unsent ? fullText(a.expect_unsent / (a.per || 1), a.unit) : "";
  const node = el("section", { "data-key": "now", class: "nowdoing", "data-book": b.name },
    el("p", { class: "headline" }, done), s.done ? null : tallyOf(b, step),
    acts(read, go_on, b.can.stop ? button("暂停发送", () => doHere("stop"), { "data-k": "stop", disabled: s.stopping }) : null,
      readable ? button("带走一份", () => hooks.setTab("带走和各版"), { "data-k": "take-tab" }) : null,
      keyTrouble(b) && !b.working ? button("去填钥匙", () => go("connect", null, null, "", { back: b.name }), { class: "go", "data-k": "to-key" }) : null),
    go_on ? hint(b.halted ? "停发后继续，原来的一次贯通许可不再生效。到下一次确认时会停下来等你。" : "办书的窗口没有收场就没了，可能是断电、关机或者被结束。继续办理就照原来的委托接着办，办好的不会重发。") : null,
    go_on && s.unknown.length ? hint("“继续办理”只接着办别的，不会因此补发没有回音的那几件。") : null,
    go_on && more ? hint(`继续办理会接着办${b.lacking.map((x) => x.what).join("、")}，预计还要用 ${more}，在你已经准的上限里扣。正文已经能读，不办也不影响。`) : null,
    reasonOf(b) && !b.working && !(["money", "token"].includes(b.account?.stop?.kind) && !b.account.stop.needs?.length) ? p([el("b", {}, "为什么停　"), reasonOf(b)], { class: "why" }) : null,
    s.done ? null : NEXT[b.stage] && !b.sheet ? p([el("b", {}, "下一步　"), (b.halted && AFTER_STOP[b.stage]) || NEXT[b.stage]]) : null,
    b.broken && !b.working ? p("先别再办，也别改。做好的阅读版照样能读。请把下面“还有什么没到手”里写的那一句告诉帮你看程序的人。", { class: "bad" }) : null,
    leaveWords(b), pulseWords(b), s.done ? null : phases(b, step));
  return node;
};
/* 正文好了、阅读版还没做出来：先就地做一份再打开，不需要先点继续，不联系服务 */
export const readDraft = async (b) => {
  tell("正在做正文的阅读版，只在这台电脑上做……", true);
  if (await doHere("new_web", { scope: "正文" })) at.open_when_ready = b.web.versions.length;
};
/* 还有什么没到手：哪一种、哪一样、怎样了，都是后台分好的。正文能读以后只差附项的，在 lackingBlock 里说 */
const leftBlock = (b) => {
  const rows_ = (b.left || []).filter((x) => !x.annex);
  return rows_.length ? section("left", "还有什么没到手", el("ul", { class: "lists" }, rows_.map((x) => el("li", { class: ["没办成", "成品里会缺", "记录对不上"].includes(x.kind) ? "bad" : null }, el("b", {}, x.kind), `　${x.what}：${x.words}`)))) : null;
};
const kindOf = (b, x) => (b.left || []).find((y) => y.annex && y.what === x.what)?.kind;
/* 还缺哪几样附项 */
const lackingBlock = (b) => {
  if (!b.lacking?.length || b.stage === "翻译") return null;
  return el("section", { "data-key": "lacking", class: "tellme", "data-book": b.name }, el("p", {}, el("b", {}, "正文可读。"), "下面这几样是你选了、现在这份里还没有的："),
    el("ul", { class: "lists" }, b.lacking.map((x) => el("li", {}, el("b", {}, x.what), kindOf(b, x) ? el("span", { class: "chip" }, kindOf(b, x)) : null, `　${x.words || x.state}`))),
    hint("原书自己的注一直都在。补齐以后另做一版，已经带走的那份不会被换掉。"),
    acts(b.lacking.filter((x) => x.can_redo).map((x) => button(`重新补办${x.what}（先看要花多少）`, () => redo(b, x.what), { "data-k": `redo-${x.what}` }))), at.redo?.owner === b.book_id ? redoSheet(at.redo) : null);
};
/* 看着的那张单子记在手上：页面隔一会儿重画，单子也还在 */
const redo = async (b, annex) => { at.redo = { owner: b.book_id, annex, offer: await look("redo_annex", { annex }) }; hooks.redraw(); };
const redoSheet = ({ annex, offer }) => {
  const done = () => { at.redo = null; hooks.redraw(); };
  return el("div", { class: "inset", "data-key": "redo-sheet" }, el("h4", {}, `补办${annex}的单子`), p(offer.words), guardResign(offer.money),
    acts(offer.token && !offer.money?.resign ? button(`我同意再办一次${annex}`, async () => { if (await doHere("redo_annex", { annex, token: offer.token })) done(); }, { class: "pay", "data-k": "redo-go" }) : null, button("先不办", done)));
};

/* --- 没有回音的那几件：逐笔三选，默认一个也不选。“继续办理”绝不兼作补发同意 --- */
const unknownRow = (raw, unit, per) => {
  const x = { ...raw, reserved: raw.reserved / per, again: raw.again / per };
  const pick = (value, words) => tick(words, { type: "radio", name: `u-${x.attempt}`, value, "data-k": `u-${x.attempt}-${value}` });
  const keep = pick("keep", "先留着，不再发"), check = pick("check", "查这笔");
  const again = x.can_reissue ? pick("again", el("b", {}, `我同意这一次再付，补发这一件（再占 ${fullText(x.again, unit)}）`)) : null;
  const more = el("div", { class: "inset", hidden: true }, facts(["工序", x.label || x.process], ["发给", named(x.model)], ["什么时候发的", new Date(x.sent_at * 1000).toLocaleString("zh-CN")], ["发送号", el("span", { class: "path" }, x.attempt)]),
    p("去那家服务的网站，按上面的时间和型号对一对用量记录。记着收了费的，多半回件丢了；没有记录的，多半没有收到。"),
    x.detail ? hint(`当时的情形：${x.detail}`) : null,
    x.can_decline === false ? null : acts(button("不补发，这一件记作没办成", async () => {
      if (await sure(`“${x.label || x.process}”这一件不再补发，记作没有办成？\n\n先占着的 ${fullText(x.reserved, unit)} 仍然记着，以后回件到了照实更正。`, "记作没办成")) await doHere("decline_reissue", { attempt: x.attempt, token: x.token });
    })));
  const ok = button("就照选的办", async () => {
    if (keep.box.checked) { await doHere("keep_waiting", { attempt: x.attempt, token: x.token }, "留着了，不会自动再发。回件要是晚到，照实更正。"); return; }
    if (again?.box.checked && await sure(`补发“${x.label || x.process}”这一件？\n\n先前那一次占着 ${fullText(x.reserved, unit)}，对方可能已经收了费。再发一次，另占 ${fullText(x.again, unit)}，两份可能都要付。只管这一件，只这一次。`, "我同意这一次再付"))
      await doHere("reissue", { attempt: x.attempt, token: x.token });
  }, { class: "pay", disabled: true, "data-k": `u-${x.attempt}-ok` });
  const told = () => { more.hidden = !check.box.checked; ok.disabled = !(keep.box.checked || again?.box.checked); };
  for (const t of [keep, check, again].filter(Boolean)) for (const e of ["change", "carried"]) t.box.addEventListener(e, told);
  return el("li", {}, el("h4", {}, `${x.label || x.process}　${named(x.model)}`), p((x.words || "").replace(/\d{4,}/g, (n) => Number(n).toLocaleString("en-US")) || `对方可能已经收费，先保留 ${fullText(x.reserved, unit)}。不会自动再发。`),
    x.granted ? p("你已经同意这一件再付一次了；书在办就会发，停着的请点“继续办理”。") : x.ready ? el("fieldset", { class: "choices" }, el("legend", {}, "这一件怎么办"), keep.row, check.row, more, again ? again.row : p(`不能补发：${x.why_not}。`, { class: "hint" }), acts(ok))
      : hint(`从发出起要等满两分钟才好判断，还差 ${Math.max(1, Math.ceil(120 - x.age_seconds))} 秒。现在什么都不用点。`));
};
const unknownBlock = (b, s) => {
  if (!s.unknown.length) return null;
  const unit = unitOf(b), node = el("section", { class: "warn", "data-key": "unknown", "data-book": b.name, "data-code": s.unknown.map((x) => `${x.attempt}${x.ready}${x.token}`).join() },
    el("h3", {}, `${s.unknown.length} 笔没有回音`), p("发出去以后没有等到回件，说不清对方收没收到、收没收费。程序不会自己再发，每一件都要你单独定。"), el("ul", { class: "hits" }, s.unknown.map((x) => unknownRow(x, unit, b.account?.per || 1))));
  return node;
};

/* --- 账 --- */
const accountItems = (got) => {
  const n = (v) => cell("n", v === null || v === undefined ? "" : got.unit === "Token" ? whole(v) : String(v)), when = (t) => (typeof t === "number" ? new Date(t * 1000).toLocaleString("zh-CN") : t || "");
  return [got.items?.length ? table(["什么时候", "工序", "办的是", "服务和型号", "现在", "#输入", "#缓存读", "#缓存写", "#输出", "#其中思考", "#记账", "说明"], got.items.map((x) => [when(x.at), `${x.label}${x.why && x.why !== "首发" ? `（${x.why}）` : ""}`, x.units.slice(0, 3).join("、") + (x.units.length > 3 ? " 等" : ""),
    named(x.model), x.result, n(x.input), n(x.cache_read), n(x.cache_write), n(x.output), n(x.reasoning), cell("n", got.unit === "Token" ? whole(x.charged) : fullText(x.charged / got.per, got.unit)),
    [x.held_because, ...(x.corrections || []).map((c) => `回件迟到，照实更正 ${whole(c.from)} → ${whole(c.to)}`)].filter(Boolean).join("；")]), { class: "ledger", "aria-label": "逐件明细" }) : p("还没有发过。"),
    hint(`数字是原始整数（${got.unit}）。输入、缓存读、缓存写、输出四样相加是合计；思考已经算在输出里，不另加。`)];
};
const byProcess = (got) => {
  const COLS = ["input", "cache_read", "cache_write", "output", "reasoning", "total"], n = (v) => cell("n", v === null || v === undefined ? "" : got.unit === "Token" ? whole(v) : String(v));
  const row = (r, first, second) => [first, second, n(r.calls), ...COLS.map((k) => n(r[k])), cell("n", r.estimated ? String(r.estimated) : ""), cell("n", r.usd || "")];
  return [got.rows.length ? table(["工序", "型号", "#发出", "#输入", "#缓存读", "#缓存写", "#输出", "#其中思考", "#合计", "#按上界暂记的件", "#约美元"],
    [...got.rows.map((r) => row(r, r.label || r.process, named(r.model || ""))), ...(got.total ? [row(got.total, el("b", {}, "合计"), "")] : [])], { class: "ledger", "aria-label": "各工序各型号" }) : p("还没有发过。"),
    got.usd_note ? p(got.usd_note, { class: "hint" }) : null];
};
const accountBlock = (b) => {
  const a = b.account;
  if (!a) return null;
  const unit = a.unit, full = (n) => fullText(n / (a.per || 1), unit);
  const note = unit === "Token" ? (b.real ? TOKEN : FAKE) : FAKE;
  const four = [["实报已用", a.used, "回件里报的用量"], ["按上界暂记", a.estimated, "回件没有可信的用量，先照最高的记"], ["在途", a.in_flight, "发出去、还在等回件"], ["结果不明", a.uncertain, "没有回音，先照最高的占着"]];
  const node = section("account", "这本书的账",
    el("dl", { class: "four" }, el("div", { class: "cap" }, el("dt", {}, "累计上限"), el("dd", {}, full(a.cap))),
      four.map(([k, v, w]) => el("div", { class: v ? "" : "none" }, el("dt", {}, k), el("dd", {}, unit === "Token" ? whole(v) : full(v)), el("small", {}, w))),
      el("div", { class: "left" }, el("dt", {}, "还能占用"), el("dd", {}, full(Math.max(0, a.left))), a.left < 0 ? el("small", { class: "bad" }, `已经比上限多 ${full(-a.left)}`) : null),
      a.expect_unsent === null || a.expect_unsent === undefined || b.stage === "办完了" || b.sheet ? null : el("div", { class: "coming" }, el("dt", {}, "没发的，预计再用"), el("dd", {}, full(a.expect_unsent)), el("small", {}, "是估的，不占额，也没有算在上面四样里"))),
    a.usd ? hint(usdWords(a.usd)) : null, hint(`四样各记各的，相加是已经占用的 ${full(a.committed)}。${note}。`),
    lazyFold("ledger-items", "看这本书的明细（逐件）", () => look("account"), accountItems),
    lazyFold("ledger", "参考费用及依据（各工序、各型号）", () => look("ledger"), byProcess));
  node.dataset.book = b.name;
  return node;
};
/* 上限不够：建议只填进格子，再确认才变 */
export const adoptField = (suggest, unit, box, why) => (suggest ? el("p", { class: "adopt" }, `建议上限 ${fullText(suggest, unit)}`, button("采用建议", () => { box.value = capText(suggest, unit); box.dispatchEvent(new Event("input")); box.focus(); }, { class: "small", "data-k": "adopt" }), el("small", {}, `${why ? `${why}。` : ""}只填进格子，确认以前不生效。`)) : null);
const raiseBlock = (b) => {
  if (!b.short_of_money || b.working || b.moved) return null;
  const a = b.account, unit = unitOf(b), was = b.money.budget_limit_micros, suggest = a?.suggest_cap && a.suggest_cap / (a.per || 1);
  const box = el("input", { type: "text", inputmode: unit === "Token" ? "text" : "decimal", "data-k": "cap", placeholder: "写累计总数", "aria-describedby": "raise-said" });
  const said = el("p", { class: "hint", id: "raise-said", "aria-live": "polite" });
  const yes = button("同意加到这么多，继续办理", () => doHere("go_on", { cap: capRead(box.value, unit) }), { class: "pay", disabled: true, "data-k": "raise" });
  const told = () => { const n = Number(capRead(box.value, unit)), fine = box.value.trim() && Number.isFinite(n) && n > was; yes.disabled = !fine;
    said.textContent = !box.value.trim() ? "" : !Number.isFinite(n) ? "写得还不对。" : n > was ? `累计改到 ${fullText(n, unit)}，比现在多 ${fullText(n - was, unit)}。` : `要比现在的 ${fullText(was, unit)} 高才有用。`; };
  for (const e of ["input", "carried"]) box.addEventListener(e, told);
  const node = el("section", { class: "warn", "data-key": "raise", "data-book": b.name, "data-code": String(was) }, el("h3", {}, "累计上限不够再发下一件"), p(`没有超支。现在已准 ${fullText(was, unit)}；要接着办，得由你把累计总数加高。不加就停在这里，已经办好的都在。`),
    adoptField(suggest > was ? suggest : null, unit, box, "已占用加上没发的预计，留了余量"), field(`累计上限改到（${unit === "Token" ? "Token，可写 800K、1.5M" : unit}）`, box), said, acts(yes));
  return node;
};

/* --- 换服务或型号：停着才换，确认了才生效 --- */
let replanTurn = 0;
/* guard 是金额保护那一格，重算一回还用同一块，核过价的那一勾才留得住 */
const loadReplan = async (asked, guard = null) => {
  const turn = at.turn, mine = replanTurn += 1;
  const [offer, got] = await Promise.all([talk("/sheet", { kind: "replan", ...asked, book: at.name, book_id: at.id }), lookAll("connections")]);
  if (!still(turn) || mine !== replanTurn) return;
  const unit = unitOf(offer), scale = offer.per || 1, granted = (offer.granted_cap ?? 0) / scale;
  const cap = el("input", { type: "text", value: asked.cap ? capText(Number(asked.cap), unit) : capText(granted, unit), "data-k": "replan-cap" });
  let yes = null;
  const dirty = () => { fine = false; gate(); said.textContent = "改过了，要先点“照这样重新算”，看过新的数再确认。"; };
  const recount = () => { fine = false; gate(); return loadReplan({ plan: plan.value(), cap: capRead(cap.value, unit), ...guard.ask() }, guard); };
  const changed = () => at.replanDo.dirty();
  changed.now = () => at.replanDo.recount().catch(fail);
  changed.quiet = () => at.replanDo.gate();
  guard ||= guardForm("replan", changed);
  let fine = Boolean(asked.plan);
  const why = el("p", { class: "bad", "aria-live": "polite" }), keys = keyGate({ changed: () => gate() }), gate = () => { const w = guard.why() || keys.why(); yes.disabled = !fine || Boolean(w); why.textContent = w; };
  at.replanDo = { dirty, recount, gate };
  const plan = planFields(got, offer.plan, dirty);
  cap.addEventListener("input", dirty);
  const once = atOnceBox("replan-once", at.book?.at_once);
  const said = el("p", { class: "hint", "aria-live": "polite" }, asked.plan ? "" : "先改型号或上限，点“照这样重新算”，看过以后才能确认。");
  yes = button("同意换成这样", async () => {
    if (await guard.agree() && await doHere("accept_replan", { token: offer.token, ...asked, ...once.value() })) { at.replan = null; hooks.redraw(); tell("换好了，按新的继续办理。"); }
  }, { class: "pay", disabled: true, "data-k": "replan-go" });
  guard.lay(offer.money ?? undefined);
  keys.lay(offer.plan, got);
  gate();
  at.replan = el("section", { "data-key": "replan", "data-book": at.name, "data-code": offer.token }, el("h3", {}, "换服务或型号"),
    sums(["现在已准上限", amt(granted, unit)], offer.spent === undefined ? null : ["已经占用", amt(offer.spent / scale, unit)], offer.estimate ? ["本阶段从头估算", offer.estimate["低"] === undefined ? amt(offer.estimate["预计"] / scale, unit) : `${amtText(offer.estimate["低"] / scale, unit)} 至 ${amtText(offer.estimate["高"] / scale, unit)}`] : null),
    ...(offer.estimate?.words || []).map((word) => hint(word)),
    offer.usd ? p(usdWords(offer.usd), { class: "hint" }) : null,
    el("div", { class: "sends" }, el("h4", {}, "换了以后由谁接收"), sendsList(offer.sends_to?.length ? offer.sends_to : sendsFrom(got, offer.plan))),
    plan.rows, once.row, adoptField(offer.suggest_cap ? offer.suggest_cap / scale : null, unit, cap), field("累计上限（不改就照现在的）", cap), guard.node, keys.node, said, why,
    acts(button("照这样重新算", recount, { "data-k": "replan-again" }), yes,
      button("不换了", () => { at.replan = null; hooks.redraw(); })));
  hooks.redraw();
};

/* --- 细节 --- */
const stepRow = (s) => {
  const words = (s.total !== null ? `${s.done} / ${s.total} 件` : `${s.done} 件，总数待定`) + (s.failed ? `，没办成 ${s.failed} 件` : "");
  return [s.name, el("progress", { max: s.total || Math.max(s.sent, 1), value: s.done, "aria-label": s.name }), words];
};
const pageRow = (b) => {
  if (b.pages <= 60) return el("div", { class: "pages" }, Array.from({ length: b.pages }, (_, i) => button(String(i + 1), () => showPage(thisBook(), i + 1), { "aria-label": `看原书第 ${i + 1} 页` })));
  const no = el("input", { type: "number", min: 1, max: b.pages, value: 1, "aria-label": "原书第几页", "data-k": "page" });
  return el("div", { class: "pages" }, "第", no, `页，共 ${b.pages} 页`, button("看这一页", () => showPage(thisBook(), Math.min(b.pages, Math.max(1, Number(no.value) || 1)))));
};
/* 上一条命令没办成时说的话 */
export const saidBlock = (b) => {
  const s = situation(b);
  const sayings = b.jobs.filter((j) => !j.running && j.said && ![0, 7].includes(j.code) &&
    !(j.code === 5 && b.asking && !j.action.startsWith("确认")) && !(j.code === 3 && b.halted && j.action !== "停止"));
  return sayings.slice(-1).map((j) => el("section", { class: j.code === 3 ? null : "warn", "data-key": "said" }, el("h3", {}, `“${j.action}”那一次说`), el("pre", { class: "said" }, j.said)));
};
const movedBlock = (b) => (b.moved && !b.working ? el("section", { class: "warn", "data-key": "moved", "data-book": b.name }, el("h3", {}, "这本书换了地方"), p(`${b.moved}。`), p("自己动手改书、更新阅读版不用等；要接着花钱办，先认这里。"),
  acts(button("旧处不再办，就在这里接着办", async () => { if (await doHere("confirm_place")) tell("记下了，以后就在这里办。旧处要是还留着一份，那边不要再办。要往下办请点“继续办理”。", true); }, { class: "go" }))) : null);
const ledgerElsewhere = (b) => (b.ledger_notice ? el("section", { class: "warn", "data-key": "elsewhere" }, el("h3", {}, "样书的收件记录在别处"), p(b.ledger_notice),
  acts(button("指出收件记录", () => openWindow({ action: "pick_ledger", book: at.name, book_id: at.id }, () => { at.last = ""; hooks.refresh(); }), { class: "go" }))) : null);
export const drawWork = (b) => {
  const s = situation(b), unit = unitOf(b), step = goingStep(b);
  const finished = b.steps.filter((x) => x.total !== null && x.done >= x.total), going = b.steps.filter((x) => !finished.includes(x));
  const steps = (rows_) => table(null, rows_.map(stepRow), { class: "steps", "aria-label": "各步进度" });
  const naming = !b.sheet && b.connector !== "fake_main" && ["翻译", "作注和导读", "出网页"].includes(b.stage);
  const replan = unit === "Token" && b.halted && !b.working && !b.moved && b.can.go_on && !b.sheet;
  const slow = !b.real && b.can.go_on && !b.moved && !b.asking ? slowPicker() : null;
  return [nowBlock(b, s), movedBlock(b), ledgerElsewhere(b), unknownBlock(b, s), stopBlock(b), raiseBlock(b), costBlock(b), stuckBlock(b), productBlock(b), lackingBlock(b), saidBlock(b),
    b.sheet && !b.moved ? dealBlocks(b) : null,
    b.halted && !b.working && at.replan ? at.replan : null,
    b.asking ? null : leftBlock(b), accountBlock(b), guardBlock(b),
    b.new_names.length ? section("new-names", "译者新报的名字", p(b.new_names.map((n) => `${n.source} → ${n.translation}`).join("；")), hint(`${b.new_names_note}。`)) : null,
    naming ? panel("names", "", () => namesPanel()) : null,
    section("details", "细节",
      b.steps.length ? fold("steps", `各步进度（办完 ${finished.length} / ${b.steps.length} 步）`, going.length ? steps(going) : null, finished.length ? steps(finished) : null) : null,
      b.sent ? fold("sent", "发送记录", p(b.sent)) : null,
      b.pages ? fold("pages", `原书页（${b.pages} 页）`, pageRow(b)) : null,
      replan ? fold("replan-fold", "换服务、换型号、同时发几件", p("办好的都留用，往后的用新的。换了要重新看一次数，你同意了才生效。"), acts(button("看看换了要多少", () => loadReplan({}), { "data-k": "replan" }))) : null,
      slow ? fold("slow", "演示选项", slow.row, acts(button("照这个快慢继续办理", () => doHere("go_on", { slow: slow.value() })))) : null)];
};
