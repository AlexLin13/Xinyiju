/* 三张单子上没签字的草稿：改一格就存一版，走开、刷新、关掉再开都从上次存下的接着填。
   存在这台电脑上，由后台按书、按阶段认；这里只管什么时候存、存没存上、两个窗口改得不一样时怎么选。取出来、存下去、恢复默认都不会发送。 */
import { acts, button, el, fold, fullText, hint, hooks, list, named, p, spans, sure, table, talk, tell } from "./workbench_base.js";

const WAIT = 350;  // 停手这么久才写一次盘
const clock = (t) => (t ? new Date(t * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
const alike = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const sameRows = (a, b) => [...new Set([...Object.keys(a), ...Object.keys(b)])].every((k) => alike(a[k], b[k]));
const raws = (rows) => Object.fromEntries(Object.entries(rows || {}).map(([k, x]) => [k, x.raw]));
const yesNo = (v) => (v ? "要" : "不要");
export const planWords = (v) => (v ? named([v.default || "没有选", ...Object.entries(v.processes || {}).map(([k, x]) => `${k} 用 ${x}`), v.second ? `再看一次用 ${v.second}` : ""].filter(Boolean).join("；")) : "没有另选");
const sayRaw = (f, v) => (v === undefined ? "没有另定" : f.say ? f.say(v) : typeof v === "boolean" ? yesNo(v) : f.k === "plan" ? planWords(v) : typeof v === "object" ? Object.entries(v).map(([k, x]) => `${k} ${x || "空着"}`).join("；") : v.trim() ? v : "空着");

let live = null, turns = 0, left = Promise.resolve(null);
/* 没存上的字不因为单子重画就丢：同一张再打开时接着摆，接着存 */
export const leaveDraft = () => { if (live) { const was = live; live = null; left = was.settle().then((ok) => (ok || was.dropped() ? null : was.orphan())); } };
export const openDraft = async (stage, who, called) => {
  leaveDraft();
  const mine = turns += 1, orphan = await left, id = JSON.stringify([stage, who.book_id || who.pdf]);
  let got, broken = "";
  try { got = await talk("/ask", { what: "draft", stage, ...who }); } catch (e) { if (!e.broken) throw e; broken = e.message; got = { rev: 0, saved_at: null, fields: null, stale: [], carried: null, seen: null, now: null }; }
  const made = keeper(stage, who, id, called, got, broken, orphan?.id === id ? orphan : null);
  if (mine === turns) live = made;
  return made;
};

const keeper = (stage, who, id, called, got, broken, orphan) => {
  let fields = [], first = {}, relay = () => {}, quiet = () => {};
  let rev = got.rev, savedAt = got.saved_at, saved = got.fields ? raws(got.fields) : null, stale = got.stale || [], bad = Object.fromEntries(Object.entries(got.fields || {}).filter(([, x]) => x.bad).map(([k, x]) => [k, x.bad]));
  let mode = "clean", why = "", theirs = null, marks = null, busy = null, timer = 0, given = false, base = null, pending = null;
  const line = el("p", { class: "hint", "data-k": "draft-state" }), trouble = el("div", { role: "alert" }), again = el("div"), undo = el("div"), diff = el("div", { "aria-live": "polite" });
  const now = () => Object.fromEntries(fields.filter((f) => !f.on || f.on()).map((f) => [f.k, f.raw()]));
  const put = (rows) => { for (const f of fields) f.put(f.k in rows ? rows[f.k] : first[f.k]); };
  const nameOf = (k) => fields.find((f) => f.k === k)?.name || k;
  const bound = () => fields.length > 0;

  /* 别的窗口存过了：填的一样就跟上它的号，不一样才问读者 */
  const meet = (x) => {
    if (x.fields && sameRows(now(), raws(x.fields))) [rev, savedAt, saved, stale, mode, theirs] = [x.rev, x.saved_at, raws(x.fields), x.stale, "clean", null];
    else { theirs = x; mode = "clash"; }
  };
  const once = async () => {
    const send = now(), confirm = marks;
    marks = null;
    mode = "saving";
    draw();
    try {
      const x = await talk("/do", { action: "save_draft", stage, rev, fields: send, ...who, ...confirm });
      [rev, savedAt, saved, stale, bad] = [x.rev, x.saved_at, send, x.stale, x.bad];
      mode = sameRows(now(), send) ? "clean" : "dirty";
    } catch (e) {
      if (e.theirs) meet(e.theirs); else { mode = "failed"; why = e.message; if (e.broken) broken = e.message; }
    }
  };
  /* 一次只发一份，路上又改了的接着再存；存的时候点了“重新确认”的也接着办 */
  const save = (more) => {
    clearTimeout(timer);
    if (more) marks = more;
    busy ||= (async () => {
      do await once(); while (mode === "dirty" || (mode === "clean" && marks));
      busy = null;
      draw();
      if (mode === "clean" && pending) seen(pending);
    })();
    return busy;
  };
  /* 走开以前：没存的存完。交回存没存妥 */
  const settle = async () => {
    clearTimeout(timer);
    if (given) return true;  // 说过丢掉的，不再替他存
    if (bound() && !broken && (mode === "dirty" || mode === "failed")) await save();
    else if (busy) await busy;
    return !bound() || mode === "clean";
  };
  const note = () => {
    if (!bound()) return;
    if (mode !== "clash" && mode !== "saving") {
      const rest = saved || base;
      if (mode === "clean" && sameRows(now(), rest)) { draw(); return; }
      mode = "dirty";
      clearTimeout(timer);
      if (!broken) timer = setTimeout(save, WAIT);
    }
    draw();
  };
  /* 程序自己填上的推荐，读者还没动过：当初值，不替他存成草稿 */
  const rebase = () => { if (bound() && !saved && mode === "clean") base = now(); };
  const take = (view) => {
    put(view.fields ? raws(view.fields) : first);
    [rev, savedAt, saved, stale, mode, theirs, bad] = [view.rev, view.saved_at, view.fields ? raws(view.fields) : null, view.stale || [], "clean", null, {}];
    base = now();
    draw();
    relay();
  };
  /* 别的窗口动过没有：回到这一页、签字没有办成时各看一眼 */
  const recheck = async () => {
    if (!bound() || busy || mode === "clash") return;
    const x = await talk("/ask", { what: "draft", stage, ...who }).catch(() => null);
    if (!x || busy) return;
    if (x.rev !== rev) meet(x); else if (x.fields) stale = x.stale;
    draw();
  };
  const seen = (rows) => {
    pending = rows;
    if (mode !== "clean" || !saved) return;
    pending = null;
    talk("/do", { action: "note_sheet", stage, rev, rows, ...who }).catch(() => {});  // 记不下只是下回说不出哪里变了
  };

  /* --- 摆出来 --- */
  const differing = (a, b) => fields.filter((f) => !alike(a[f.k], b[f.k]));
  const draw = () => {
    if (!bound()) return;
    line.replaceChildren(`正在改${called}，还没签字。`, { clean: savedAt ? `存好了，${clock(savedAt)}。关掉再开，从这里接着填。` : "还没有改过；改了哪一格都会自动存下，只存在这台电脑。", dirty: "刚改的未存……", saving: "正在存……", failed: "刚改的没有存上。", clash: "刚改的没有存：另一个窗口也在改。" }[mode]);
    line.dataset.mode = broken ? "broken" : mode;
    line.className = ["failed", "clash"].includes(mode) || broken ? "bad" : "hint";
    const rows = [];
    if (broken) rows.push(p(broken), acts(button("把读不出的那一份挪开（不删），照现在屏幕上的重新存", async () => {
      const x = await talk("/do", { action: "drop_draft", stage, broken: true, ...who });
      broken = ""; rev = x.rev; saved = null; mode = "dirty";
      await save();
      tell(`挪开了，留着叫“${x.kept}”。`);
    }, { "data-k": "draft-aside" })));
    else if (mode === "failed") rows.push(p(why), p("屏幕上填的都还在。存好以前不能签字，免得签的是旧的那一份。"), acts(button("再存一次", () => save(), { class: "go", "data-k": "draft-retry" }),
      button(saved ? `放弃刚改的，回到 ${clock(savedAt)} 存下的` : "放弃刚改的，回到默认", () => { put(saved || base); mode = "clean"; draw(); relay(); }, { "data-k": "draft-discard" })));
    else if (mode === "clash" && theirs) {
      const other = theirs.fields ? raws(theirs.fields) : first, mine = now(), off = differing(mine, other);
      rows.push(p(theirs.fields ? `另一个窗口在 ${clock(theirs.saved_at)} 存过这一张。两边不一样的：` : "另一个窗口把这一张恢复成默认，或者已经签掉了。两边不一样的："),
        off.length ? table(["哪一格", "这个窗口", "另一个窗口"], off.map((f) => [f.name, sayRaw(f, mine[f.k]), sayRaw(f, other[f.k])])) : p("填的都一样。"), p("选定以前不能签字。"),
        acts(button("用这个窗口的", () => { const kept = saved || {}, rows = now(); rev = theirs.rev; theirs = null; mode = "dirty"; return save({ unsure: stale.map((x) => x.field).filter((k) => alike(rows[k], kept[k])) }); }, { "data-k": "draft-mine" }), button("用另一个窗口的", () => take(theirs), { "data-k": "draft-theirs" })));
    } else if (stale.length) rows.push(p(el("b", {}, "先前填的有几样要重新确认：")), list(stale.map((x) => named(x.words))), p("现在仍摆着你原来填的，没有换成默认。看过、改好以后再点。"),
      acts(button("看过了，这几样照现在屏幕上的算", () => save({ confirm: stale.map((x) => x.field) }), { "data-k": "draft-confirm" })));
    trouble.replaceChildren(...(rows.length ? [el("div", { class: "tellme" }, rows)] : []));
    quiet();
  };
  const reset = button("恢复默认……", () => {
    const off = differing(now(), first);
    if (!off.length) { tell("现在摆的就是默认。"); return; }
    undo.replaceChildren(el("div", { class: "inset" }, p(`只恢复${called}，别的单子和已经签的都不动，也不发送。要变的是：`), table(["哪一格", "现在", "恢复成"], off.map((f) => [f.name, sayRaw(f, now()[f.k]), sayRaw(f, first[f.k])])),
      acts(button("就恢复这几样", async () => {
        if (busy) await busy;
        clearTimeout(timer);
        try { const x = await talk("/do", { action: "drop_draft", stage, rev, ...who }); take({ rev: x.rev, saved_at: null, fields: null }); again.replaceChildren(); undo.replaceChildren(); tell("恢复成默认了，什么都没有发。"); }
        catch (e) { if (!e.theirs) throw e; meet(e.theirs); draw(); }
      }, { "data-k": "draft-reset-yes" }), button("不恢复", () => undo.replaceChildren(), { "data-k": "draft-reset-no" }))));
  }, { class: "quiet", "data-k": "draft-reset" });

  /* 现在生效的委托、上次看的单子、这张草稿，三样差在哪 */
  const force = () => { const n = got.now; return n ? { "办哪些页": spans(n.pages || []), "中文书名": n.title || "没有定", "AI 注": n.notes === null || n.notes === undefined ? "这一段没有涉及" : yesNo(n.notes), "导读": n.guide === null || n.guide === undefined ? "这一段没有涉及" : yesNo(n.guide), "服务和型号": n.plan ? planWords(n.plan) : "", "Token 上限": Number.isFinite(n.cap) ? fullText(n.cap, "Token") : "" } : {}; };
  let was = got.seen?.rows ? { at: got.seen.at, rows: Object.fromEntries(got.seen.rows) } : null;
  const compare = (rows) => {
    const held = force(), here_ = Object.fromEntries(rows);
    was ||= { at: null, rows: here_ };
    const moved = rows.filter(([k, v]) => k in was.rows && was.rows[k] !== v), off = rows.filter(([k, v]) => (held[k] && held[k] !== v) || (k in was.rows && was.rows[k] !== v));
    diff.replaceChildren(...(off.length ? [moved.length ? p([el("b", {}, was.at ? `和你 ${clock(was.at)} 看的那张比，变了：` : "和刚打开时的那张比，变了："), moved.map(([k]) => k).join("、"), "。先前那张的同意不作数，要照这一张重新点。"]) : null,
      fold("draft-diff", `和${got.now ? "现在生效的委托、" : ""}上次看的单子差在哪（${off.length} 处）`, table(["哪一项", ...(got.now ? ["现在生效的委托"] : []), "上次看的单子", "这张草稿"], off.map(([k, v]) => [k, ...(got.now ? [held[k] || ""] : []), was.rows[k] ?? "", v])),
        hint(got.now ? "改草稿不动现在生效的委托，已经发出去的也不受影响；点了同意，才换成这一张。" : "还没有生效的委托，点了同意才有。"))].filter(Boolean) : []));
    seen(rows);
  };

  return {
    node: el("div", { class: "draft", "data-key": "draft" }, line, trouble, again, diff, acts(reset), undo),
    /* rows：一格一条 {k, name, raw(), put(原样), on?, say?}；changed 重算单子，ready 重看能不能签。交回要不要照格子里的重问一次 */
    bind: (rows, { changed, ready }) => {
      fields = rows;
      relay = changed;
      quiet = ready || (() => {});
      first = now();
      base = first;
      const from = orphan ? orphan.rows : saved || raws(got.carried?.fields);
      const back = fields.filter((f) => f.k in from && !alike(from[f.k], first[f.k]));
      if (back.length) put({ ...first, ...from });
      if (!saved) base = now();
      if (back.length && !orphan) again.replaceChildren(p([el("b", {}, got.fields ? "接着上次没签完的：" : `照${got.carried.words}摆：`), back.map((f) => `${f.name} ${sayRaw(f, from[f.k])}`).join("；"), "。只是照原样摆回来，什么都没有发。"], { class: "tellme" }));
      if (orphan) { mode = "dirty"; timer = setTimeout(save, WAIT); }
      draw();
      return back.length > 0 || Boolean(got.fields);
    },
    note, rebase, settle, compare,
    rev: () => rev,
    mode: () => (broken && mode === "clean" ? "broken" : mode),
    orphan: () => ({ id, rows: now() }),
    forget: () => { given = true; },
    dropped: () => given,
    /* 现在为什么还不能签；能签是空的 */
    why: () => (broken ? "先前的草稿读不出来，先在上面定怎么办。" : mode === "failed" ? "刚改的没有存上，先在上面再存一次，或者放弃。" : mode === "clash" ? "两个窗口改得不一样，先在上面选用哪一边。" : mode !== "clean" ? "刚改的正在存，存好就能点。" : stale.length ? "先前填的有几样要重新确认，在上面。" : Object.keys(bad).length ? `${nameOf(Object.keys(bad)[0])}：${Object.values(bad)[0]}。` : ""),
    /* 签字：先存妥，带着这一版的号去；没有办成就回头看是不是别处改过 */
    sign: async (send) => {
      if (!await settle()) return null;
      const done = await send({ draft_rev: rev });
      if (!done) await recheck();
      return done;
    },
    beacon: () => {
      if (!bound() || broken || !(mode === "dirty" || (mode === "saving" && !sameRows(now(), saved || {})))) return;
      clearTimeout(timer);
      return fetch("/do", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json", "X-Workbench": "1" }, body: JSON.stringify({ action: "save_draft", stage, rev: busy ? rev + 1 : rev, fields: now(), ...who }) }).catch(() => {});
    },
  };
};

/* 换屏、换书、换书架以前先存完；存不上的问一句，不悄悄丢 */
hooks.unsaved = () => Boolean(live) && ["dirty", "saving", "failed", "clash"].includes(live.mode());
hooks.keepDraft = async () => {
  const was = live;
  if (!was || await was.settle()) return true;
  const leave = await sure(was.mode() === "clash" ? "这张单子两个窗口改得不一样，还没选用哪一边。\n\n走开就丢掉这个窗口里刚改的，留下另一个窗口存的那一份。" : "这张单子上刚改的没有存上。\n\n留在这里可以再存一次；走开就丢掉刚改的，下次打开是上次存好的那一份。", "丢掉刚改的，走开");
  if (leave) was.forget();
  return leave;
};
window.keepDraft = async () => (live ? live.settle() : true);  // 桌面外壳退出以前叫一声，等它存完；交回存没存妥
hooks.beforeLeave = hooks.keepDraft;  // 换书架以前也走这一道；存不下又要留下的交回假
window.addEventListener("pagehide", () => live?.beacon());
window.addEventListener("beforeunload", (e) => { if (live && ["failed", "clash"].includes(live.mode())) e.preventDefault(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && live?.mode() === "clean") live.recheck(); });
