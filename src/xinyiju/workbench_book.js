/* 一本书里进度以外的几样：阅读版现在怎样、导出与版本、搜索、书籍信息与历史。 */
import { FAKE, TOKEN, act, acts, amt, amtText, askSend, at, button, cell, choose, doHere, el, exactFold, facts, fail, field, filled, fold, formatWords, hint, here, lazyFold, lib, list, look, lookAll,
  learnSpots, makeAndOpen, making, openReading, p, perOf, readUrl, section, short, showPage, still, sure, table, tabName, talk, thisBook, tick, unitOf, whole, wrong } from "./workbench_base.js";
import { fillGrant, noteForm, removeRow } from "./workbench_shelf.js";
import { historyFold } from "./workbench_deal.js";
import { cash } from "./workbench_money.js";
import { takePanel } from "./workbench_takeaway.js";
import { idle, marked, reviseAt, settle } from "./workbench_revise.js";

export const edition = (v) => (/^v\d+$/.test(v || "") ? `第 ${Number(v.slice(1))} 版` : v || "");
/* 照现在的书另出一版，或者照原依据补制 version 那一版。只在本机做，不发送 */
const remake = (version, more, me) => doHere("revise_remake", { ...(version ? { version } : {}), ...more }, "已开始生成，做好以后列在历史版本里。", me);

/* --- 阅读版现在怎样：好好的不出这一块，别的照后台说能做的几样给。键是后台的叫法 --- */
const TITLES = { "半份": "上一次制作停在半路", "目录丢了": "阅读版的文件夹不见了", "入口丢了": "阅读版的入口文件不见了", "资源坏了": "阅读版里有文件坏了" };
/* 半份的依据后来变了，只有“继续”认得回它，而“继续”会把没办完的也接着发出去：先列清单，点了头才照清单的码办 */
const finishHalf = async (b, me) => {
  const got = await learnSpots(await look("go_on_list")), { ordinary: plain, reissue: again } = got.counts, unit = unitOf(b), sums = Object.entries(got.money).map(([sign, n]) => cash(n, sign));
  const says = { title: "继续办理，并做完停在半路的那一版", count: `现在能列出 ${plain + again} 项：普通 ${plain} 项，补发 ${again} 项。之后照委托还会新增几项，未知`,
    items: [...got.ordinary, ...got.reissue].map((x) => [`${x.label} · ${x.units.join("、")}`, Boolean(x.attempt)]), to: (b.sends_to || []).map((s) => `${s.label}（${s.host}）`).join("、") || "未知",
    what: "上面各项要处理的原文、译文和说明", hold: amtText(got.hold / perOf(unit), unit), cost: !(plain + again) ? "现在没有要发送的请求" : `${sums.length ? `按所填费率最多 ${sums.join("、")}` : "未知"}${got.money_unknown ? `，另有 ${got.money_unknown} 项没有填齐费率，费用未知` : ""}`,
    scope: "你已经批准的阶段和累计上限以内", not: got.waiting.length ? `${got.waiting.length} 项未收到有效响应的请求` : "没有", yes: "确认继续" };
  if (await askSend({ plain, again, ...says })) await doHere("go_on", { list: got.token }, "已开始继续办理。", me);
};
export const productBlock = (b) => {
  const x = b.publish, busy = b.jobs.some((j) => j.running), stale = x?.state === "半份" && x.half && !x.half.same;
  /* 有缺项没看过：办到头的照 confirm；只差附项、一版也打不开的照 readable.confirm，后台任务还在办也能先看 */
  const early = !b.can.read && b.readable?.ready && !making(b) ? b.readable.confirm : null, code = !busy && b.asking ? b.confirm : early;
  if (code && !stale) {
    const make = (me) => (b.web.behind ? remake(null, { confirm: code }, me)
      : makeAndOpen({ confirm: code, ...(b.readable?.scope === "正文" ? { scope: "正文" } : {}) }, "正在生成阅读版，只在这台电脑上进行。", me));
    return el("section", { class: "warn", "data-key": "ask", "data-book": b.name, "data-code": code }, el("h3", {}, "有缺项，请先看过再生成阅读版"),
      el("pre", { class: "said" }, b.missing.join("\n")), hint("照这样生成，阅读版里会写明缺在哪里。只在这台电脑上进行，不发送任何内容，不产生费用。"),
      acts(button(b.web.behind ? "已看过缺项，更新阅读版" : "已看过缺项，生成并打开阅读版", make, { class: "go", "data-k": "make-anyway" })));
  }
  if (!x || busy || ["最新", "没有做过"].includes(x.state)) return null;
  const n = x.changes.length, half = x.half?.version, older = x.healthy ? null : x.others?.[x.others.length - 1];
  const DO = {
    "继续制作": (me) => (stale ? finishHalf(b, me) : doHere("new_web", b.readable?.scope === "正文" ? { scope: "正文" } : {}, "正在接着做，只在这台电脑上进行。", me)),
    "更新阅读版": (me) => remake(null, {}, me), "修复阅读版": (me) => remake(x.version, {}, me), "制作阅读版": (me) => doHere("new_web", {}, "正在生成阅读版，只在这台电脑上进行。", me),
    "隔离这半份": async (me) => { if (await sure(`隔离${half ? edition(half) : "这一次"}没做完的文件？\n\n文件只挪到一边，不删除。${half ? `${edition(half)}这个版号以后不再用。` : ""}已经做好的各版、书稿和费用记录都不受影响。`, "隔离这半份")) await doHere("drop_half_web", { version: half }, "已隔离。", me); },
  };
  const quiet = x.state === "有改动", names = { "更新阅读版": n ? `更新阅读版（${n} 处）` : "更新阅读版", "制作阅读版": "生成阅读版", "继续制作": stale ? "查看继续清单" : "继续制作" };
  const does = x.can.filter((c) => DO[c]).map((c, i) => button(names[c] || c, DO[c], { class: i || quiet ? "" : "go", "data-k": `make-${c}` }));
  if (older) does.push(button(`阅读旧版（${edition(older)}）`, () => openReading(older), { "data-k": "read-older" }));
  return el("section", { class: quiet ? "tellme" : "warn", "data-key": "product", "data-book": b.name, "data-code": `${x.state}|${x.version}|${half}` }, quiet ? el("p", {}, el("b", {}, n ? `已保存 ${n} 处修改，阅读版还没有更新。` : "书稿有改动，阅读版还没有更新。"), "旧版一直保留，仍可阅读。") : el("h3", {}, TITLES[x.state]),
    quiet ? null : p(x.words), n ? fold("changes", "和现有阅读版差在哪里", list(x.changes)) : null, does.length ? acts(does) : null,
    quiet ? null : hint(stale ? "书稿在那一次制作以后又变过。继续以前会先列出要发送的内容，你确认以后才发送。隔离只在这台电脑上进行。" : "只在这台电脑上进行，不发送任何内容，不产生费用。坏了的文件原样保留。"));
};

/* 图裁坏了就放整页。改放法要另做一版，有缺项的照样先看过 */
export const figureRow = (f, short_) => {
  const full = f.mode === "整页", other = full ? "裁图" : "整页", modes = { [f.id]: other };
  const change = async (me) => {
    await idle();
    const got = await look("revise_figures", { modes });
    if (!await sure(`${full ? "这张图改回只放裁下的部分？" : "这张图改放原书整页？"}\n\n会另外生成一版，旧版保留。只在这台电脑上进行，不发送，不产生费用。${got.missing.length ? `\n\n书里还有这些缺项，阅读版里会写明：\n${got.missing.join("\n")}` : ""}`, "另外生成一版")) return;
    await doHere("new_web", { modes, ...(got.confirm ? { confirm: got.confirm } : {}) }, "正在生成新的一版。", me);
  };
  const now = full ? "现在放的是原书整页" : "现在放的是从原页裁下的部分";
  const does = button(full ? "改回裁图" : "裁图不完整，改放整页", change, { class: "small", "data-k": `figure-${f.id}`, "aria-label": `${f.id} 改放${other}` });
  return short_ ? [f.id, `第 ${f.pages.join("、")} 页`, f.words, now, acts(button("查看原页", () => showPage(thisBook(), f.pages[0]), { class: "small", "data-k": `figure-page-${f.id}` }), does)] : [p(`${now}。`), acts(does)];
};
const figuresFold = () => lazyFold("figures", "图片的放法（裁图不完整时可以改放整页）", () => look("revise_figures"),
  (got) => (got.figures.length ? table(["图", "在哪里", "图说", "现在怎样放", ""], got.figures.map((f) => figureRow(f, true))) : p("书里没有图。")));
export const versionsPanel = (b) => {
  const spot = el("div");
  const back = async (version, me) => {
    const got = await learnSpots(await look("revise_back", { version })), side = (x) => x ? [el("p", { class: "read" }, el("b", {}, "原文"), x.source), el("p", { class: "read" }, el("b", {}, "译文"), x.words || "（没有）")] : p("（没有这一段）");
    spot.replaceChildren(el("div", { class: "inset", tabindex: "-1" }, el("h3", {}, `整本退回到${edition(got.to)}，会有这些变化`),
      ...[got.protected.length ? [p("其中有你先前改定的内容，也会一起退回：", { class: "bad" }), list(got.protected.map((x) => `${x.id}（${x.what.join("、")}）`))] : [],
        got.others.length ? list(got.others) : [], !got.changes.length && !got.others.length ? p("和现在的内容一样，没有变化。") : [],
        got.changes.map((x) => el("div", {}, el("h4", {}, x.id), !x.before || !x.after ? el("div", { class: "sbs" }, el("div", {}, el("div", { class: "tag" }, "现在"), side(x.before)), el("div", {}, el("div", { class: "tag" }, "退回以后"), side(x.after)))
          : [["原文", "source"], ["译文", "words"]].filter(([, k]) => x.before[k] !== x.after[k]).map(([name, k]) => [hint(name), marked(x.before[k], x.after[k])])))].flat(Infinity),
      hint("退回也算一次修改，会另外生成一版。后来的各版、费用和发送记录都保留，以后还能再退回来。"),
      acts(button(`退回到${edition(got.to)}，另外生成一版`, async () => { const done = await settle({ action: "revise_back", version, token: got.token }); if (done?.ok) spot.replaceChildren(); }, { class: "go", "data-k": "back-go" }), button("取消", () => { spot.replaceChildren(); if (me.isConnected) me.focus(); }, { "data-k": "back-no" }))));
    spot.scrollIntoView({ block: "nearest" });
    spot.firstChild.focus({ preventScroll: true });
  };
  const versions = b.web.versions;
  return [b.can.read || b.readable?.ready ? takePanel(b.web.current, edition(b.web.current)) : section("take", "导出", p(`正文还没有完成，现在没有可以导出的内容。当前阶段：${b.stage}。`)),
    filled("webs", Promise.all([look("history"), versions.length ? look("revise_versions") : { versions: [] }]), ([got, more]) => {
      const webs = got.web_versions.slice().reverse(), known = Object.fromEntries(more.versions.map((v) => [v.version, v]));
      const last = b.web.current;
      return [el("h3", {}, "历史版本"), webs.length ? p("每一版都是离线网页。旧版一直保留，可以阅读，也可以把书稿退回到那一版。") : p("还没有生成过阅读版。"),
        webs.length ? table(["版本", "生成时间", "和前一版相比", ""], webs.map((w) => { const v = known[w.version], lost = w.state === "已发布" && !w.can_open; return [cell("tag", edition(w.version)), w.made,
          [w.state === "已发布" ? null : w.state, v?.back_to ? p(`退回到${edition(v.back_to)}`) : null,
            v?.restored_from ? p(`按${edition(v.restored_from)}原依据补制`) : null,
            v?.changes.filter((x) => !v?.restored_from || !x.includes("另号恢复")).map((x) => p(x)),
            lost ? p(v?.restored_as?.length ? `原来的文件夹不见了（已经补制成${v.restored_as.map(edition).join("、")}）` : "原来的文件夹不见了", { class: "bad" }) : null,
            lost && v && !v.can_restore && v.basis_error ? p(v.basis_error, { class: "hint" }) : null],
          acts(w.can_open ? [button("阅读", () => openReading(w.version), { class: "small", "data-k": `read-${w.version}`, "aria-label": `阅读${edition(w.version)}` }),
            w.version === b.web.current ? null : button("导出", () => { spot.replaceChildren(takePanel(w.version, edition(w.version), false)); spot.scrollIntoView({ block: "nearest" }); }, { class: "small", "data-k": `take-${w.version}`, "aria-label": `导出${edition(w.version)}` }),
            button("用浏览器打开", (me) => doHere("web_open", { version: w.version }, undefined, me), { class: "small quiet", "data-k": `out-${w.version}`, "aria-label": `用浏览器打开${edition(w.version)}` })] : null,
          lost && (!v || v.can_restore) ? button("补制当时的版本", (me) => remake(w.version, {}, me), { class: "small", "data-k": `again-${w.version}`, "aria-label": `照原依据补制${edition(w.version)}` }) : null,
          v && (w.version !== last || b.web.behind) ? button("退回到这一版……", (me) => back(w.version, me), { class: "small", "data-k": `back-${w.version}`, "aria-label": `查看退回到${edition(w.version)}会有哪些变化` }) : null)]; })) : null,
        spot, webs.length ? figuresFold() : null, webs.length ? fold("where", "存储位置", webs.map((w) => el("p", { class: "path" }, w.entry))) : null];
    })];
};

/* --- 搜索 --- */
const KINDS = ["原文", "译文", "题名", "译名表", "原注", "AI 注", "导读", "书情"];
/* 后台有一类叫“书情”，页上写书籍信息 */
const said = (words) => words.replaceAll("书情", "书籍信息");
/* 搜索框，本书的和跨书的共用。去掉前后空白再数，照 Unicode 的字数，和后台一样；空的和太长的各说各的，写在框下，不替读者剪短。清空就叫 clear */
const MOST = 200;
const tooLong = (box) => { const n = [...box.value.trim()].length; return n > MOST ? `关键词最多 ${MOST} 个字，现在是 ${n} 个，请删短一些。` : ""; };
export const wordsBox = (key, value, find, clear) => el("input", { type: "search", value, "data-k": key, onkeydown: (e) => { if (e.key === "Enter" && !e.isComposing) find(); },
  oninput: (e) => { const box = e.currentTarget; wrong(box, tooLong(box)); if (!box.value.trim()) clear(); } });
export const goodWords = (box) => { const no = box.value.trim() ? tooLong(box) : "请输入关键词。"; wrong(box, no); if (no) box.focus(); return !no; };
/* 没搜成的写在结果那里，就地重试 */
export const searchFailed = (e, key, again) => { if (e.otherBook || e.closed) fail(e); return [p(`没有搜索成功：${e.message}`, { class: "bad" }), acts(button("重试", () => { again(); }, { "data-k": key }))]; };

/* 一处命中。where 是哪本书；own 为真的能存案例、能去修订 */
export const hitRow = (h, where, own) => {
  const seen = h.printed_on.length ? h.printed_on : h.pages;
  const spot = el("div");
  const caseForm = () => {
    if (spot.firstChild) { spot.replaceChildren(); return; }
    spot.append(noteForm({ quote: `${h.before.slice(-12)}${h.hit}${h.after.slice(0, 12)}`.replace(/…/g, "").trim() }, "保存案例", async (given, quote) => {
      const got = await talk("/do", { action: "case_add", ...here(), object: h.object, version: h.asked, quote, ...given });
      spot.replaceChildren(p(`已保存，案号 ${got.case_id}。它在图书馆的翻译案例里，别的书的模型看不到。要给哪本书参考，到那本书的“${tabName("书情和历史")}”里准许。`));
    }));
    spot.querySelector("textarea").focus();
  };
  return el("li", {}, el("div", { class: "hint" }, el("b", {}, said(h.side && h.side !== h.kind ? `${h.kind}·${h.side}` : h.kind)), `　${said(h.place)}`),
    el("p", { class: "words" }, h.before, el("mark", {}, h.hit), h.after),
    acts(seen.slice(0, 4).map((n) => button(`查看原书第 ${n} 页`, () => showPage(where, n), { class: "small" })),
      h.web_version && h.segment_id ? button(`在${edition(h.web_version)}里阅读这一处`, () => location.assign(readUrl(where.name, where.id, h.web_version, h.segment_id)), { class: "small" })
        : h.web_version && h.anchor ? button(`用浏览器打开${edition(h.web_version)}的这一处`, (me) => act({ action: "web_open", book: where.name, book_id: where.id, version: h.web_version, anchor: h.anchor }, undefined, me), { class: "small" }) : null,
      own && h.segment_id && at.book?.web.versions.length ? button("修订这一段", () => reviseAt(h.segment_id), { class: "small" }) : null,
      own ? button("存为翻译案例", caseForm, { class: "small" }) : null), spot);
};
export const tally = (got) => Object.entries(got.counts).filter(([, n]) => n).map(([k, n]) => `${said(k)} ${n}`).join("，");
/* 进这本书只造一次：出了新版只添版次，框里的字、勾和结果都不动。no 是第几次搜，晚到的旧结果凭它作废 */
export const searchPanel = (b) => {
  if (at.search?.turn === at.turn) { at.search.fit(b); return at.search.node; }
  const rows = (x) => [["", "当前书稿"], ...x.web.versions.slice().reverse().map((v) => [v, `${edition(v)}阅读版`])];
  const version = choose(rows(b), { "data-k": "search-version" }), kinds = KINDS.map((k) => [k, tick(said(k), { checked: true, "data-k": `search-${k}` })]);
  const out = el("div", { "aria-live": "polite" }), found = el("ul", { class: "hits" }), more = el("div");
  const turn = at.turn;
  let no = 0, asked = null, waiting = false;
  const wipe = () => { no += 1; waiting = false; for (const x of [out, found, more]) x.replaceChildren(); };
  /* 取一批接在后面；这中间另搜过、清空了、离开了这本书的，交回空 */
  const next = async (mine, after) => {
    const ask = asked, got = await look("search", { ...ask, after });
    if (mine !== no || !still(turn)) return null;
    found.append(...got.hits.map((h) => hitRow({ ...h, asked: ask.version }, thisBook(), true)));
    more.replaceChildren(...(got.next ? [button(`查看更多（已列 ${found.children.length} 处，共 ${got.total} 处）`, () => next(mine, got.next), { "data-k": "search-more" })] : []));
    return got;
  };
  const start = async () => {
    if (!goodWords(words)) return;
    const some = kinds.filter(([, t]) => t.box.checked).map(([k]) => k), want = { words: words.value.trim(), version: version.value || null, ...(some.length < KINDS.length ? { kinds: some } : {}) };
    if (waiting && JSON.stringify(want) === JSON.stringify(asked)) return;  // 连点两下只搜一次
    wipe();
    if (!some.length) { out.replaceChildren(p("请至少勾选一类内容。", { class: "bad" })); return; }
    const mine = no;
    asked = want;
    waiting = true;
    out.replaceChildren(p("正在搜索……"));
    try {
      const got = await next(mine);
      if (!got) return;
      out.replaceChildren(p(got.total ? `“${got.words}”共 ${got.total} 处（${tally(got)}）。` : `没有找到“${got.words}”。`), ...got.notes.map((n) => hint(said(n))));
    } catch (e) { if (mine !== no || !still(turn)) return; out.replaceChildren(...searchFailed(e, "search-again", start)); }
    waiting = false;
  };
  const words = wordsBox("search-words", at.words, start, wipe);
  const node = section("search", "", el("div", { class: "form" }, field("在这本书里搜索", words), field("搜索哪一版", version), acts(button("搜索", () => { start(); }, { class: "go", "data-k": "search-go" }))),
    el("fieldset", { class: "ticks" }, el("legend", {}, "搜索哪几类内容"), kinds.map(([, t]) => t.row)),
    hint("按字面查找，没有通配符；全角半角、大小写、标点的不同写法都算同一个字。只在这台电脑上搜索，不发送，不产生费用。"), out, found, more);
  at.search = { turn, node, fit: (now) => { const kept = version.value; version.replaceChildren(...choose(rows(now)).children); version.value = kept; } };
  if (at.words) start();  // 从图书馆带着词过来的，直接搜
  return node;
};

/* --- 书籍信息与历史 --- */
const profile = (text) => {
  const out = [];
  let items = null;
  for (const line of text.split("\n")) {
    const head = line.match(/^(#{1,4}) (.*)/), item = line.match(/^- (.*)/);
    if (item) { if (!items) out.push(items = el("ul", { class: "lists" })); items.append(el("li", {}, item[1])); continue; }
    items = null;
    if (head) { if (head[1].length > 1) out.push(el("h4", {}, head[2])); } else if (line.trim()) out.push(p(line.replace(/^> (状态：现行。)?/, ""), { class: "hint" }));
  }
  return out;
};
/* 估的和真用掉的：同一段、都结清了才说差多少，别的写明为什么不能相减 */
const comparedFold = (rows) => (rows?.length ? fold("compared", "估算和实际用量", table(["阶段", "#页数", "#当时估算", "#实际用量", "相差"], rows.map((x) => [x.stage, cell("n", String(x.pages)), cell("n", `${short(x.low)}–${short(x.high)}`), cell("n", whole(x.actual)),
  !x.comparable ? `不能比较：${x.why_not}` : !x.off ? "在估算范围内" : `${x.off > 0 ? "比估算上限多" : "比估算下限少"} ${whole(Math.abs(x.off))}`])), hint("单位是 Token。")) : null);
export const historyPanel = (b) => filled("history", Promise.all([look("history"), b.unit === "Token" ? look("deals") : { history: [] }]), ([got, deals]) => {
  const c = (n) => amt(n, got.unit), exact = got.unit === "Token" ? exactFold([["合计", got.spent], ...got.spent_on.map((s) => [s.name, s.cost]), ...got.granted.map((g, i) => [`第 ${i + 1} 次授权的上限`, g.cap])], "history-exact") : null;
  return [el("h3", {}, "书籍信息"), got.profile.trim() ? profile(got.profile) : p("还没有。"),
    facts(["原书名", got.source_title || "未知"], ["作者", got.author || "未知"], ["格式", formatWords(got.format) || "未知"], ["服务和模型", got.connector.startsWith("fake") ? "模拟服务（离线样书）" : got.connector === "api" ? `你设置的模型服务，各工序的模型见“${tabName("办理")}”里的报价和费用明细` : got.connector]),
    el("h3", {}, "历史"),
    el("h4", {}, "授权记录"), got.granted.length ? table(["时间", "授权到", "#页数", "模型", "#累计上限"], got.granted.map((g) => [g.when, g.stage, cell("n", String(g.pages)), g.model, cell("n", c(g.cap))])) : p("这本样书一次办完，没有分阶段授权。"),
    got.guards?.length ? table(["时间", "金额保护", "保护金额"], got.guards.map((g) => [g.when, g.did, g.on ? cash(g.cap, g.currency) : "不再限制"])) : null,
    historyFold(deals.history), comparedFold(deals.compared),
    el("h4", {}, "各工序用量"), p(["合计 ", c(got.spent), "，含未结清预留。"]), hint(`${got.unit === "Token" ? TOKEN : FAKE}。`),
    got.spent_on.length ? table(["工序", "#发送次数", "#已用和未结清预留"], got.spent_on.map((s) => [s.name, cell("n", String(s.sent)), cell("n", c(s.cost))])) : p("还没有发送过。"), exact,
    el("h4", {}, `停止过 ${got.stops.length} 次`), got.stops.length ? list(got.stops.map((s) => `${s.when}　${s.why}`)) : null];
});
export const grantPanel = () => filled("grant", Promise.all([look("case_use"), lookAll("cases")]), fillGrant);
export const aboutPanel = (b) => section("about", "存储位置", el("p", { class: "path" }, b.folder), hint(`书号 ${b.book_id}。要换位置，请先停止发送，再把整个文件夹一起移走，然后在书房里重新定位。`),
  lib.byId[b.name] ? acts(button("移出书架（不删文件）", () => removeRow(lib.byId[b.name]), { "data-k": "drop-this" })) : null);
