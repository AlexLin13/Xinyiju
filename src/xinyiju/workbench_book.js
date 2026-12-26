/* 一本书里办理以外的几样：阅读版现在怎样、带走和各版、找一找、书情和历史。 */
import { FAKE, TOKEN, act, acts, amt, at, button, cell, choose, doHere, el, facts, fail, field, filled, fold, formatWords, hint, here, lib, list, look, lookAll, learnSpots,
  openReading, p, readUrl, section, short, showPage, sure, table, talk, tell, thisBook, tick, whole } from "./workbench_base.js";
import { fillGrant, noteForm, removeRow } from "./workbench_shelf.js";
import { historyFold } from "./workbench_deal.js";
import { cash } from "./workbench_money.js";
import { takePanel } from "./workbench_takeaway.js";
import { idle, marked, remake, reviseAt, settle } from "./workbench_revise.js";

export const edition = (v) => (/^v\d+$/.test(v || "") ? `第 ${Number(v.slice(1))} 版` : v || "");

/* --- 阅读版现在怎样：好好的只有“接着读”“带走一份”，别的照后台说能做的几样给 --- */
const TITLES = { "半份": "上一次制作停在半路", "目录丢了": "阅读版的文件夹不见了", "入口丢了": "阅读版的入口文件不见了", "资源坏了": "阅读版里有文件坏了" };
export const productBlock = (b) => {
  const x = b.publish, busy = b.jobs.some((j) => j.running);
  if (b.confirm && !busy && b.asking) {
    return el("section", { class: "warn", "data-key": "ask", "data-book": b.name, "data-code": b.confirm }, el("h3", {}, "有没办成的地方，要你看过才做阅读版"),
      el("pre", { class: "said" }, b.missing.join("\n")), hint("照这样做的话，成品里会照实写明缺在哪里。"),
      acts(button("看过了，带着已列缺口做", () => (b.web.behind ? remake(null, { confirm: b.confirm }) : doHere(b.can.new_web ? "new_web" : "go_on", { confirm: b.confirm })), { class: "go" })));
  }
  if (!x || busy || ["最新", "没有做过"].includes(x.state)) return null;
  const n = x.changes.length, half = x.half?.version;
  const DO = {
    "继续制作": () => doHere("go_on"), "更新阅读版": () => remake(), "修复阅读版": () => remake(x.version), "制作阅读版": () => doHere("new_web"),
    "隔离这半份": async () => { if (await sure(`把${half ? edition(half) : "这一次"}做到一半的那份隔离开？\n\n文件只是挪到一边，不删；${half ? `${edition(half)}这个版号不再用。` : ""}先前做好的各版、书里的字、花过的钱都不受影响。`, "隔离这半份")) await doHere("drop_half_web", { version: half }); },
  };
  const does = x.can.filter((c) => DO[c]).map((c, i) => button(c === "更新阅读版" && n ? `更新阅读版（${n} 处）` : c, DO[c], { class: i ? "" : "go", "data-k": `make-${c}` }));
  const quiet = x.state === "有改动";
  return el("section", { class: quiet ? "tellme" : "warn", "data-key": "product", "data-book": b.name, "data-code": `${x.state}|${x.version}|${half}` }, quiet ? el("p", {}, el("b", {}, n ? `已存 ${n} 处，阅读版还未更新。` : "书改过，阅读版还未更新。"), "旧版一直留着，照样能读。") : el("h3", {}, TITLES[x.state]),
    quiet ? null : p(x.words), n ? fold("changes", "和手上那一版差在哪里", list(x.changes)) : null, acts(does), quiet ? null : hint("修复、制作都只在这台电脑上做，照存着的依据来，不联系任何服务，不花钱；坏的那份原样留着。"));
};

/* 图裁坏了就放整页。改放法要另做一版，有缺项的照样先看过 */
export const figureRow = (f, short_) => {
  const other = f.mode === "整页" ? "裁图" : "整页", modes = { [f.id]: other };
  const change = async () => {
    await idle();
    const got = await look("revise_figures", { modes });
    if (!await sure(`${other === "整页" ? "这张图改放原书的整页，不再裁。" : "这张图改回只放裁下来的那一块。"}\n\n会另做一版，旧版还在，不花钱。${got.missing.length ? `\n\n书里还有没办成的地方，成品里照实写明：\n${got.missing.join("\n")}` : ""}`, "照这样另做一版")) return;
    if (await doHere("new_web", { modes, ...(got.confirm ? { confirm: got.confirm } : {}) })) tell("正在做新的一版。");
  };
  const now = f.mode === "整页" ? "现在放的是原书整页" : "现在放的是从原页上裁下来的那一块";
  const does = button(other === "整页" ? "裁坏了，改放整页" : "改回只放裁图", change, { class: "small", "aria-label": `${f.id} 改放${other}` });
  return short_ ? [f.id, `第 ${f.pages.join("、")} 页`, f.words, now, acts(button("看原页", () => showPage(thisBook(), f.pages[0]), { class: "small" }), does)] : [p(`${now}。`), acts(does)];
};
const figuresFold = () => {
  const turn = at.turn, box = el("div", {}, p("正在取……"));
  return el("details", { class: "fold", "data-k": "figures", ontoggle: (e) => { if (e.currentTarget.open) look("revise_figures").then((got) => { if (turn === at.turn) box.replaceChildren(got.figures.length ? table(["图", "在哪里", "图说", "现在怎样放", ""], got.figures.map((f) => figureRow(f, true))) : p("书里没有图。")); })
    .catch((x) => box.replaceChildren(p(x.message))); } }, el("summary", {}, "图怎样放（裁坏了可以改放整页）"), box);
};
export const versionsPanel = (b) => {
  const spot = el("div");
  const back = async (version) => {
    const got = await learnSpots(await look("revise_back", { version })), side = (x) => x ? [el("p", { class: "read" }, el("b", {}, "原文"), x.source), el("p", { class: "read" }, el("b", {}, "译文"), x.words || "（没有）")] : p("（没有这一段）");
    spot.replaceChildren(el("div", { class: "inset" }, el("h3", {}, `整本退回到${edition(got.to)}，会变这些`),
      ...[got.protected.length ? [p("其中有你先前改定的，也会一起退掉：", { class: "bad" }), list(got.protected.map((x) => `${x.id}（${x.what.join("、")}）`))] : [],
        got.others.length ? list(got.others) : [], !got.changes.length && !got.others.length ? p("和现在的一样，没有要变的。") : [],
        got.changes.map((x) => el("div", {}, el("h4", {}, x.id), !x.before || !x.after ? el("div", { class: "sbs" }, el("div", {}, el("div", { class: "tag" }, "现在"), side(x.before)), el("div", {}, el("div", { class: "tag" }, "退回以后"), side(x.after)))
          : [["原文", "source"], ["译文", "words"]].filter(([, k]) => x.before[k] !== x.after[k]).map(([name, k]) => [hint(name), marked(x.before[k], x.after[k])])))].flat(Infinity),
      hint("退回也算一次改动，会另做新的一版。后来的各版、花过的钱、问过的单子都还在，以后还能再退回来。"),
      acts(button(`退回到${edition(got.to)}，另做新的一版`, async () => { const done = await settle({ action: "revise_back", version, token: got.token }); if (done?.ok) spot.replaceChildren(); }, { class: "go" }), button("不退了", () => spot.replaceChildren()))));
    spot.scrollIntoView({ block: "nearest" });
  };
  const versions = b.web.versions;
  return [b.can.read || b.readable?.ready ? takePanel(b.web.current, edition(b.web.current)) : section("take", "带走一份", p(`正文还没有办好，现在没有可以带走的。现在办到：${b.stage}。`)),
    filled("webs", Promise.all([look("history"), versions.length ? look("revise_versions") : { versions: [] }]), ([got, more]) => {
      const webs = got.web_versions.slice().reverse(), known = Object.fromEntries(more.versions.map((v) => [v.version, v]));
      const last = b.web.current;
      return [el("h3", {}, "历史各版"), webs.length ? p("每一版都是离线网页，旧版一直留着，随时能读，也能照旧版退回。") : p("还没有做过阅读版。"),
        webs.length ? table(["版", "什么时候做的", "比前一版改了什么", ""], webs.map((w) => { const v = known[w.version], lost = w.state === "已发布" && !w.can_open; return [cell("tag", edition(w.version)), w.made,
          [w.state === "已发布" ? null : w.state, v?.back_to ? p(`退回到${edition(v.back_to)}`) : null,
            v?.restored_from ? p(`按${edition(v.restored_from)}原依据补制`) : null,
            v?.changes.filter((x) => !v?.restored_from || !x.includes("另号恢复")).map((x) => p(x)),
            lost ? p(v?.restored_as?.length ? `原来的文件夹不见了（已经补制成${v.restored_as.map(edition).join("、")}）` : "原来的文件夹不见了", { class: "bad" }) : null,
            lost && v && !v.can_restore && v.basis_error ? p(v.basis_error, { class: "hint" }) : null],
          acts(w.can_open ? [button("读", () => openReading(w.version), { class: "small", "aria-label": `读${edition(w.version)}` }),
            w.version === b.web.current ? null : button("带走", () => { spot.replaceChildren(takePanel(w.version, edition(w.version), false)); spot.scrollIntoView({ block: "nearest" }); }, { class: "small", "aria-label": `带走${edition(w.version)}` }),
            button("用浏览器打开", () => doHere("web_open", { version: w.version }), { class: "small quiet", "aria-label": `用浏览器打开${edition(w.version)}` })] : null,
          lost && (!v || v.can_restore) ? button("补制当时的版本", () => remake(w.version), { class: "small", "aria-label": `照原依据补制${edition(w.version)}` }) : null,
          v && (w.version !== last || b.web.behind) ? button("退回到这一版……", () => back(w.version), { class: "small", "aria-label": `看看退回到${edition(w.version)}会变什么` }) : null)]; })) : null,
        spot, webs.length ? figuresFold() : null, webs.length ? fold("where", "放在哪里", webs.map((w) => el("p", { class: "path" }, w.entry))) : null];
    })];
};

/* --- 找一找 --- */
const KINDS = ["原文", "译文", "题名", "译名表", "原注", "AI 注", "导读", "书情"];
/* 一处命中。where 是哪本书；own 为真的能记旧案、能进改书 */
export const hitRow = (h, where, own) => {
  const seen = h.printed_on.length ? h.printed_on : h.pages;
  const spot = el("div");
  const caseForm = () => {
    if (spot.firstChild) { spot.replaceChildren(); return; }
    spot.append(noteForm({ quote: `${h.before.slice(-12)}${h.hit}${h.after.slice(0, 12)}`.replace(/…/g, "").trim() }, "记下这一案", async (given, quote) => {
      const got = await talk("/do", { action: "case_add", ...here(), object: h.object, version: h.asked, quote, ...given });
      spot.replaceChildren(p(`记下了，案号 ${got.case_id}。它在图书馆里；别的书的模型看不到，要给哪本书参考，到那本书的“书情和历史”里准。`));
    }));
    spot.querySelector("textarea").focus();
  };
  return el("li", {}, el("div", { class: "hint" }, el("b", {}, h.side && h.side !== h.kind ? `${h.kind}·${h.side}` : h.kind), `　${h.place}`),
    el("p", { class: "words" }, h.before, el("mark", {}, h.hit), h.after),
    acts(seen.slice(0, 4).map((n) => button(`看原书第 ${n} 页`, () => showPage(where, n), { class: "small" })),
      h.web_version && h.segment_id ? button(`在${edition(h.web_version)}里读这一处`, () => location.assign(readUrl(where.name, where.id, h.web_version, h.segment_id)), { class: "small" })
        : h.web_version && h.anchor ? button(`在${edition(h.web_version)}里打开这一处`, () => act({ action: "web_open", book: where.name, book_id: where.id, version: h.web_version, anchor: h.anchor }), { class: "small" }) : null,
      own && h.segment_id && at.book?.web.versions.length ? button("去改这一段", () => reviseAt(h.segment_id), { class: "small" }) : null,
      own ? button("记成旧案", caseForm, { class: "small" }) : null), spot);
};
export const tally = (got) => Object.entries(got.counts).filter(([, n]) => n).map(([k, n]) => `${k} ${n}`).join("，");
export const searchPanel = (b) => {
  const words = el("input", { type: "search", maxlength: 200, value: at.words });
  const version = choose([["", "现在这一稿"], ...b.web.versions.slice().reverse().map((v) => [v, `${edition(v)}阅读版`])]);
  const kinds = KINDS.map((k) => [k, tick(k, { checked: true })]);
  const out = el("div", { "aria-live": "polite" }), found = el("ul", { class: "hits" }), more = el("div");
  let asked = null;
  const next = async (after) => {
    const got = await look("search", { ...asked, after });
    const version_ = asked.version;
    found.append(...got.hits.map((h) => hitRow({ ...h, asked: version_ }, thisBook(), true)));
    more.replaceChildren(...(got.next ? [button(`再看后面的（已列 ${found.children.length} 处，共 ${got.total} 处）`, () => next(got.next))] : []));
    return got;
  };
  const start = async () => {
    at.words = words.value;
    const some = kinds.filter(([, t]) => t.box.checked).map(([k]) => k);
    asked = { words: words.value, version: version.value || null, ...(some.length < KINDS.length ? { kinds: some } : {}) };
    found.replaceChildren();
    more.replaceChildren();
    out.replaceChildren(p("正在找……"));
    try {
      const got = await next(undefined);
      out.replaceChildren(p(got.total ? `“${got.words}”共 ${got.total} 处（${tally(got)}）。` : `“${got.words}”一处也没有找到。`), ...got.notes.map((n) => hint(n)));
    } catch (e) { out.replaceChildren(p(e.message)); if (e.otherBook) fail(e); }
  };
  words.onkeydown = (e) => { if (e.key === "Enter" && !e.isComposing) start(); };
  if (at.words) start();  // 从图书馆带着字过来的，直接找
  return section("search", "", el("div", { class: "form" }, field("在这本书里找什么字", words), field("找哪一版", version), acts(button("找", start, { class: "go" }))),
    el("fieldset", { class: "ticks" }, el("legend", {}, "找哪几类"), kinds.map(([, t]) => t.row)),
    hint("你写的每个字都照字面找，没有通配符；全角半角、大小写、标点的不同写法不计较。只在这台电脑上找，不花钱。"), out, found, more);
};

/* --- 书情和历史 --- */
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
const comparedFold = (rows) => (rows?.length ? fold("compared", "当时估的和真用掉的", table(["哪一段", "#几页", "#当时估", "#真用掉", "差多少"], rows.map((x) => [x.stage, cell("n", String(x.pages)), cell("n", `${short(x.low)}–${short(x.high)}`), cell("n", x.actual === null ? "" : whole(x.actual)),
  !x.comparable ? `不能比：${x.why_not}` : !x.off ? "在估的范围里" : `${x.off > 0 ? "比高的一头多" : "比低的一头少"} ${whole(Math.abs(x.off))}`])), hint("单位是 Token。")) : null);
export const historyPanel = (b) => filled("history", Promise.all([look("history"), b.unit === "Token" ? look("deals") : { history: [] }]), ([got, deals]) => {
  const c = (n) => amt(n, got.unit);
  return [el("h3", {}, "书情"), got.profile.trim() ? profile(got.profile) : p("还没有。"),
    el("h3", {}, "办理史"),
    facts(["原书名", got.source_title || "没有看到"], ["作者", got.author || "还没有认出来"], ["格式", formatWords(got.format) || "没有记下"], ["连接和型号", got.connector.startsWith("fake") ? "模拟连接（离线样书）" : got.connector === "api" ? "你接的模型服务（各工序型号见单子和账目明细）" : got.connector]),
    el("h4", {}, "你授权过的"), got.granted.length ? table(["什么时候", "准办到", "#几页", "型号", "#累计上限"], got.granted.map((g) => [g.when, g.stage, cell("n", String(g.pages)), g.model, cell("n", c(g.cap))])) : p("这本是一路办到底的，没有分阶段授权。"),
    got.guards?.length ? table(["什么时候", "金额保护", "累计最多花"], got.guards.map((g) => [g.when, g.did, g.on ? cash(g.cap, g.currency) : "不再拦"])) : null,
    historyFold(deals.history), comparedFold(deals.compared),
    el("h4", {}, "用在哪几道上（共 ", c(got.spent), `，${got.unit === "Token" ? TOKEN : FAKE}）`),
    got.spent_on.length ? table(["工序", "#发出几次", "#用了和占着"], got.spent_on.map((s) => [s.name, cell("n", String(s.sent)), cell("n", c(s.cost))])) : p("还没有发过。"),
    el("h4", {}, `停过 ${got.stops.length} 次`), got.stops.length ? list(got.stops.map((s) => `${s.when}　${s.why}`)) : null];
});
export const grantPanel = () => filled("grant", Promise.all([look("case_use"), lookAll("cases")]), fillGrant);
export const aboutPanel = (b) => section("about", "这本书放在哪里", el("p", { class: "path" }, b.folder), hint(`书号 ${b.book_id}。要搬家，先停下来，再把整个文件夹一起搬走；搬完在书房里重新定位就接着用。`),
  lib.byId[b.name] ? acts(button("移出书架（不删文件）", () => removeRow(lib.byId[b.name]))) : null);
