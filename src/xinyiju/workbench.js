/* 工作台进门的一份：照网址走到哪一屏、书的框架和页签、每秒看一眼。各屏自己的事在 workbench_*.js。
   事实一律取后台现算的；每秒看一次，只换变了的块，正在填的不动。 */
import { $, VIEWS, acts, at, band, button, down, draw, el, fail, formatWords, go, here, hooks, lib, main, memory, notice, p, panel, parts, pretend, readUrl, remember, section,
  showPage, still, talk, thisBook, unitOf } from "./workbench_base.js";
import { loadShelf, openBook } from "./workbench_shelf.js";
import "./workbench_open.js";
import "./workbench_about.js";
import { leaveDeal } from "./workbench_deal.js";
import { drawWork, readDraft, saidBlock, stuckBlock } from "./workbench_work.js";
import { aboutPanel, grantPanel, historyPanel, productBlock, searchPanel, versionsPanel } from "./workbench_book.js";
import { leaveRevise, reviseTab } from "./workbench_revise.js";

/* --- 照网址走到那一屏。阅读页的“改这一段”带着书名、段号、版号过来 --- */
const route = () => {
  const [path, query = ""] = location.hash.replace(/^#\/?/, "").split("?");
  const bits = path.split("/").map((x) => { try { return decodeURIComponent(x); } catch { return x; } });
  if (bits[0] === "book" && bits[1]) {
    const name = bits[1], id = lib.byId[name]?.book_id, asked = new URLSearchParams(query);
    if (bits[2] === "take" && id) { memory.tabs[id] = "带走和各版"; remember(); }
    if (bits[2] !== "revise" || !bits[3] || !id) return openBook(name);
    memory.tabs[id] = "改书";
    remember();
    return go("book", name, id, "", { segment: bits[3], revise: "挑一段改", from: asked.get("from") === "read" ? { v: asked.get("v") || "", sid: bits[3] } : null });
  }
  return go(["connect", "library", "new", "about"].includes(bits[0]) ? bits[0] : "home");
};
for (const x of document.querySelectorAll("[data-go]")) x.onclick = () => go(x.dataset.go);

/* --- 一本书：框架和页签 --- */
const TABS = {
  "办理": drawWork,
  "改书": (b) => [stuckBlock(b), productBlock(b), saidBlock(b), b.web.versions.length ? reviseTab(b) : section("revise", "", p("做好阅读版以后，才在这里对照原页改译文、改注、改译名，或者请模型查一处错。"), p(`现在办到：${b.stage}。`))],
  "带走和各版": (b) => [productBlock(b), saidBlock(b), ...panel("webs", `${b.web.versions.join()}|${b.web.behind}|${b.can.read}|${b.jobs.map((j) => j.running).join()}`, () => versionsPanel(b))],
  "找一找": (b) => [panel("search", b.web.versions.join(), () => searchPanel(b))],
  "书情和历史": (b) => { const mark = `${b.stage}|${b.halted}|${b.working}`; return [panel("history", mark, () => historyPanel(b)), panel("grant", mark, grantPanel), panel("about", "", () => aboutPanel(b))]; },
};
hooks.tabNow = () => (TABS[memory.tabs[at.id]] ? memory.tabs[at.id] : "办理");
hooks.setTab = (name) => { memory.tabs[at.id] = name; remember(); if (at.book) drawBook(at.book); };
hooks.reload = () => { leaveDeal(); hooks.redraw(); };
hooks.redraw = () => { if (at.book) drawBook(at.book); };
hooks.leave = () => { leaveDeal(); leaveRevise(); };
hooks.showPage = (no) => showPage(thisBook(), no);
const drawBook = (b) => {
  if (!b.exists) {
    const job = b.jobs[b.jobs.length - 1];
    draw(section("head", "", el("h2", {}, b.name)), section("now", "", job.running ? p("正在建书，马上就好……") : [el("h3", {}, "没有建成"), el("pre", { class: "said" }, job.said || "没有建成。"), acts(button("回去重开", () => go("new")))]));
    return;
  }
  const sham = !b.real || pretend(b.sends_to);
  band(sham);
  if (!down()) notice("");
  const row = lib.byId[b.name], tab = hooks.tabNow();
  draw(el("section", { "data-key": "head", "data-book": b.name, class: "bookhead" }, el("h2", {}, row?.book ? row.title : b.title),
    el("p", { class: "about" }, [row?.book?.author, formatWords(b.format), b.pages && `${b.pages} 页`, b.name !== (row?.title || b.title) ? b.name : "", `书号尾 ${String(b.book_id).slice(-6)}`,
      sham ? "" : unitOf(b) === "Token" ? (b.sends_to || []).map((s) => `由 ${s.host} 接收`).join("、") : `连接 ${b.connector}，花的是真钱`].filter(Boolean).join(" · ")),
    (row?.notes || []).map((n) => el("p", { class: "bad" }, n))),
  parts("tabs", "这本书的各部分", Object.keys(TABS), tab, hooks.setTab), TABS[tab](b));
};

/* --- 每秒看一眼 --- */
/* 鼠标按着还没松开时不换页面：换掉了，这一下就点空 */
let pressing = false;
main.addEventListener("pointerdown", () => { pressing = true; });
for (const over of ["pointerup", "pointercancel"]) window.addEventListener(over, () => { setTimeout(() => { pressing = false; }, 0); });
/* 这一份是不是比手上的旧：同一个副本、同一次激活里，书记过的事只会多不会少 */
const older = (b) => { const was = at.book?.pulse, now = b.pulse; return Boolean(was && now && was.copy === now.copy && (now.activation < was.activation || (now.activation === was.activation && now.seen < was.seen))); };
const refresh = async (after) => {
  if (at.view !== "book") return;
  if (at.looking === at.turn) { if (after === true) at.again = true; return; }  // 刚办完一件，手上那次看的还是先前的样子，看完再看一次
  const turn = at.turn;
  at.looking = turn;
  try {
    const b = await talk(`/book?name=${encodeURIComponent(at.name)}${at.id ? `&id=${encodeURIComponent(at.id)}` : ""}`);
    if (!still(turn) || older(b)) return;
    if (down()) { at.last = ""; notice(""); }
    const now = JSON.stringify({ ...b, pulse: { ...b.pulse, now: Math.floor((b.pulse?.now || 0) / 30) } });
    if (now === at.last || (pressing && after !== true)) return;
    if (b.exists && !at.id) { at.id = b.book_id; talk("/do", { action: "shelf_open", ...here() }).catch(() => {}); }
    const last = b.jobs[b.jobs.length - 1];  // 有缺项要先看过才做阅读版：办到那一步了，或者刚才那条命令就是为这个退回来的
    b.asking = Boolean(b.confirm) && !b.working && !b.halted && (b.stage === "出网页" || last?.code === 5);
    const brief = `${b.exists}|${b.title}|${b.stage}|${b.working}|${b.halted}|${b.unknown?.length}`;
    if (at.brief !== brief) {  // 读屏只在情形变了的时候说一句，不念每一件的进度
      if (at.brief) $(".hear").textContent = !b.exists ? "" : b.stage === "办完了" && !b.working && !b.halted ? b.stage : `${b.stage}，${b.state}`;  // 办完的没有“窗口”好说
      at.brief = brief;
      await loadShelf();
      if (!still(turn)) return;
    }
    if (!b.sheet) leaveDeal();
    at.book = b;
    if (at.open_when_ready !== undefined && b.can?.read && !b.jobs.some((j) => j.running && j.action === "网页")) { at.open_when_ready = undefined; location.assign(readUrl(b.name, b.book_id, b.web.current)); return; }
    drawBook(b);
    at.last = now;
    if (at.read && b.exists) { at.read = false; if (b.readable?.ready) await readDraft(b); }
  } catch (e) {
    if (still(turn)) fail(e);
  } finally {
    if (at.looking === turn) { at.looking = null; if (at.again) { at.again = false; refresh(); } }
  }
};
hooks.refresh = refresh;
VIEWS.book = async () => {
  at.brief = "";
  at.open_when_ready = undefined;
  if (at.id) await talk("/do", { action: "shelf_open", ...here() });
  await refresh();
};
/* 在办的每秒看一次，没人在办的隔几秒看一次；页面藏在后面就不看 */
let beat = 0;
setInterval(() => {
  beat += 1;
  if (document.hidden) return;
  if (at.view === "home") {
    const turn = at.turn;
    if (beat % (lib.rows.some((r) => r.book?.working) || lib.shelf?.opening.length ? 2 : 8) === 0) loadShelf().then(() => { if (still(turn) && !pressing) hooks.drawHome(); }).catch(fail);
    return;
  }
  const b = at.book, busy = !b || !b.exists || b.working || b.jobs.some((j) => j.running);
  if (busy || beat % 4 === 0) refresh();
}, 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

/* --- 键盘：Esc 一层一层退，回到唤起它的地方。正在填字的不劫；对话框、原页窗口自己会退 --- */
const layers = () => Array.from(document.querySelectorAll("details.more[open]"));
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || $("dialog[open]") || e.isComposing) return;
  const top = layers().pop();
  if (top) { top.open = false; $("summary", top).focus(); e.preventDefault(); return; }
  const inside = document.activeElement?.closest?.("details.fold[open], details.pricebar[open]");
  if (inside && !document.activeElement.matches("input, textarea, select") && main.contains(inside) && !(inside.matches(".pricebar") && innerWidth >= 1100)) { inside.open = false; $("summary", inside).focus(); e.preventDefault(); return; }
  if (!$(".toast").hidden) $(".toast").hidden = true;
});
document.addEventListener("click", (e) => { for (const x of layers()) if (!x.contains(e.target)) x.open = false; });

window.addEventListener("popstate", () => { route(); });
draw(section("loading", "", p("正在取书目……", { class: "soft" })));
loadShelf().then(route).then(() => { $(".top > .go").dataset.k = "new"; }).catch(fail);  // 有了这个记号，就是头一屏取好了
