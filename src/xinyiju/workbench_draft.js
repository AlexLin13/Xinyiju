/* 三张单子上还没确认发送的草稿：改一格就存一版，走开、刷新、关掉再开都从上次存下的接着填。
   存在这台电脑上，由后台按书、按阶段认；这里只管什么时候存、存没存上、两个窗口改得不一样时怎么选。取出来、存下去、恢复默认都不会发送。 */
import { acts, button, el, fold, fullText, hint, hooks, list, named, p, spans, sure, table, talk, tell, wrong } from "./workbench_base.js";

const WAIT = 350;  // 停手这么久才写一次盘
const clock = (t) => (t ? new Date(t * 1000).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "");
const alike = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const sameRows = (a, b) => [...new Set([...Object.keys(a), ...Object.keys(b)])].every((k) => alike(a[k], b[k]));
const raws = (rows) => Object.fromEntries(Object.entries(rows || {}).map(([k, x]) => [k, x.raw]));
const yesNo = (v) => (v ? "要" : "不要");
export const planWords = (v) => (v ? named([v.default || "没有选", ...Object.entries(v.processes || {}).map(([k, x]) => `${k}用 ${x}`), v.second ? `再看一次用 ${v.second}` : "", { on: "使用缓存", off: "不用缓存" }[v.cache], v["批处理"] ? (v["批处理"].length ? `${v["批处理"].join("、")}走批处理` : "都即时办理") : ""].filter(Boolean).join("；")) : "没有另选");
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
    line.replaceChildren(`${called}还没有确认发送。`, { clean: savedAt ? `草稿已保存，${clock(savedAt)}，只存在本机。` : "还没有改动。改动会自动保存成草稿，只存在本机。", dirty: "改动尚未保存……", saving: "正在保存……", failed: "刚改的没有保存成功。", clash: "刚改的没有保存：另一个窗口也在改。" }[mode]);
    line.dataset.mode = broken ? "broken" : mode;
    line.className = ["failed", "clash"].includes(mode) || broken ? "bad" : "hint";
    const rows = [];
    if (broken) rows.push(p(broken), acts(button("移开读不出的那一份（不删除），按屏幕上的重新保存", async () => {
      const x = await talk("/do", { action: "drop_draft", stage, broken: true, ...who });
      broken = ""; rev = x.rev; saved = null; mode = "dirty";
      await save();
      tell(`已移开，保留的文件名是“${x.kept}”。`);
    }, { "data-k": "draft-aside" })));
    else if (mode === "failed") rows.push(p(why), p("填写的内容还在屏幕上。保存成功以前不能确认发送。"), acts(button("重新保存", () => save(), { class: "go", "data-k": "draft-retry" }),
      button(saved ? `放弃改动，恢复 ${clock(savedAt)} 保存的` : "放弃改动，恢复默认", () => { put(saved || base); mode = "clean"; draw(); relay(); }, { "data-k": "draft-discard" })));
    else if (mode === "clash" && theirs) {
      const other = theirs.fields ? raws(theirs.fields) : first, mine = now(), off = differing(mine, other);
      rows.push(p(theirs.fields ? `另一个窗口在 ${clock(theirs.saved_at)} 保存过这张报价的草稿。两边不同的：` : "另一个窗口已把这张报价恢复默认，或者已经确认发送。两边不同的："),
        off.length ? table(["项目", "这个窗口", "另一个窗口"], off.map((f) => [f.name, sayRaw(f, mine[f.k]), sayRaw(f, other[f.k])])) : p("填写的内容相同。"), p("选定以前不能确认发送。"),
        acts(button("使用这个窗口的", () => { const kept = saved || {}, rows = now(); rev = theirs.rev; theirs = null; mode = "dirty"; return save({ unsure: stale.map((x) => x.field).filter((k) => alike(rows[k], kept[k])) }); }, { "data-k": "draft-mine" }), button("使用另一个窗口的", () => take(theirs), { "data-k": "draft-theirs" })));
    } else if (stale.length) rows.push(p(el("b", {}, "先前填写的几项需要重新确认：")), list(stale.map((x) => named(x.words))), p("显示的仍是原来填写的内容，请核对或修改以后再确认。"),
      acts(button("已看过，这几项按屏幕上的确认", () => save({ confirm: stale.map((x) => x.field) }), { "data-k": "draft-confirm" })));
    trouble.replaceChildren(...(rows.length ? [el("div", { class: "tellme" }, rows)] : []));
    quiet();
  };
  const reset = button("恢复默认…", (me) => {
    const off = differing(now(), first);
    if (!off.length) { wrong(me, "现在显示的就是默认值，没有要恢复的。"); return; }
    undo.replaceChildren(el("div", { class: "inset" }, p(`只恢复${called}，其他报价和已经确认的不变，不发送。将恢复：`), table(["项目", "现在", "恢复成"], off.map((f) => [f.name, sayRaw(f, now()[f.k]), sayRaw(f, first[f.k])])),
      acts(button("确认恢复", async () => {
        if (busy) await busy;
        clearTimeout(timer);
        try { const x = await talk("/do", { action: "drop_draft", stage, rev, ...who }); take({ rev: x.rev, saved_at: null, fields: null }); again.replaceChildren(); undo.replaceChildren(); tell("已恢复默认，没有发送任何内容。"); }
        catch (e) { if (!e.theirs) throw e; meet(e.theirs); draw(); }
      }, { "data-k": "draft-reset-yes" }), button("取消", () => undo.replaceChildren(), { "data-k": "draft-reset-no" }))));
  }, { class: "quiet", "data-k": "draft-reset" });

  /* 现在生效的确认、上次看的报价、这张草稿，三样差在哪 */
  const force = () => { const n = got.now; return n ? { "办哪些页": spans(n.pages || []), "中文书名": n.title || "没有定", "AI 注": n.notes === null || n.notes === undefined ? "这一步没有涉及" : yesNo(n.notes), "导读": n.guide === null || n.guide === undefined ? "这一步没有涉及" : yesNo(n.guide), "服务和模型": n.plan ? planWords(n.plan) : "", "Token 上限": Number.isFinite(n.cap) ? fullText(n.cap, "Token") : "" } : {}; };
  let was = got.seen?.rows ? { at: got.seen.at, rows: Object.fromEntries(got.seen.rows) } : null;
  const compare = (rows) => {
    const held = force(), here_ = Object.fromEntries(rows);
    was ||= { at: null, rows: here_ };
    const moved = rows.filter(([k, v]) => k in was.rows && was.rows[k] !== v), off = rows.filter(([k, v]) => (held[k] && held[k] !== v) || (k in was.rows && was.rows[k] !== v));
    diff.replaceChildren(...(off.length ? [moved.length ? p([el("b", {}, was.at ? `和 ${clock(was.at)} 看过的报价相比，变了：` : "和刚打开时的报价相比，变了："), moved.map(([k]) => k).join("、"), "。先前那张报价作废，请按这一张重新确认。"]) : null,
      fold("draft-diff", `与${got.now ? "现在生效的确认、" : ""}上次看过的报价对比（${off.length} 处不同）`, table(["项目", ...(got.now ? ["现在生效的"] : []), "上次看过的报价", "这张草稿"], off.map(([k, v]) => [k, ...(got.now ? [held[k] || ""] : []), was.rows[k] ?? "", v])),
        hint(got.now ? "修改草稿不影响现在生效的确认和已经发出的请求，确认发送以后才换成这一张。" : "还没有生效的确认，确认发送以后才有。"))].filter(Boolean) : []));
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
      if (back.length && !orphan) again.replaceChildren(p([el("b", {}, got.fields ? "接着上次没有确认的：" : `沿用${got.carried.words}：`), back.map((f) => `${f.name} ${sayRaw(f, from[f.k])}`).join("；"), "。没有发送。"], { class: "tellme" }));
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
    /* 现在为什么还不能确认；能确认是空的 */
    why: () => (broken ? "先前的草稿读不出来，请先在上面选择怎么处理。" : mode === "failed" ? "刚改的没有保存成功，请先在上面重新保存，或者放弃改动。" : mode === "clash" ? "两个窗口改得不一样，请先在上面选用哪一边。" : mode !== "clean" ? "正在保存改动，保存好就能确认。" : stale.length ? "先前填写的几项需要重新确认，在上面。" : Object.keys(bad).length ? `${nameOf(Object.keys(bad)[0])}：${Object.values(bad)[0]}。` : ""),
    /* 确认发送：先存妥，带着这一版的号去；没有办成就回头看是不是别处改过 */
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
  const leave = await sure(was.mode() === "clash" ? "这张报价在两个窗口里改得不一样，还没有选用哪一边。\n\n离开会放弃这个窗口的改动，保留另一个窗口保存的那一份。" : "这张报价的改动没有保存成功。\n\n留在这里可以重新保存；离开会放弃改动，下次打开是上次保存的内容。", "放弃改动并离开");
  if (leave) was.forget();
  return leave;
};
window.keepDraft = async () => (live ? live.settle() : true);  // 桌面外壳退出以前叫一声，等它存完；交回存没存妥
hooks.beforeLeave = hooks.keepDraft;  // 换书架以前也走这一道；存不下又要留下的交回假
window.addEventListener("pagehide", () => live?.beacon());
window.addEventListener("beforeunload", (e) => { if (live && ["failed", "clash"].includes(live.mode())) e.preventDefault(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && live?.mode() === "clean") live.recheck(); });
