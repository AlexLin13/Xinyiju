/* 试读：挑哪两页、三样东西各要不要钱、停下来时手里到底有什么、中文样稿。
   推荐、单子、状态都照后台的摆；样稿从不替读者勾上，点一次最多发一次。 */
import { acts, amtText, askSend, at, button, capCheck, el, facts, field, fold, fullText, hint, list, look, lookAll, named, doHere, p, section, showPage, spans, still, tick, wrong, flat } from "./workbench_base.js";
import { costCell, costSaid, exampleFold, keyGate, lackWords } from "./workbench_open.js";
import { guardForm } from "./workbench_money.js";
import { adoptField } from "./workbench_work.js";

/* --- 挑试读页 ---
   file：{ pages, src(no, small), generated, ask: { pdf } 或 { book, book_id } }。
   chosen：读者先前挑过的页（数组），没挑过给 undefined，这时才用推荐的。range()：可翻看的范围那一格现在的字。changed()：挑的页变了。
   交回 { node, pages(), value(), ready(), why(), rescan(), raw(), later(), put(v, later) }：value() 直接当 trial_pages 交；ready() 为假时不许签，why() 是为什么。
   草稿存 raw()（格子里原样的字，写错的也在）和 later()（是不是选了识书以后再挑），用 put 摆回来，touched() 分清是读者挑的还是推荐填的；空着又没选以后再挑的，当没有挑过，重新推荐。 */
const EACH = 12;
const readPages = (text, count) => {
  const out = new Set();
  for (const part of text.replace(/[，、]/g, ",").split(",").map((x) => x.trim()).filter(Boolean)) {
    const m = part.match(/^(\d+)(?:\s*[-–~]\s*(\d+))?$/);
    if (!m || Number(m[1]) < 1 || Number(m[2] || m[1]) > count || Number(m[2] || m[1]) < Number(m[1])) return null;
    for (let n = Number(m[1]); n <= Number(m[2] || m[1]); n += 1) out.add(n);
  }
  return [...out].sort((a, b) => a - b);
};
export const trialPicker = (file, { chosen, range = () => "", changed = () => {} } = {}) => {
  const turn = at.turn, mine = new Set(chosen || []), where = { pages: file.pages, src: file.src, called: file.generated ? "生成页" : "原件" };
  const called = (no) => (file.generated ? `第 ${no} 个生成页` : `第 ${no} 页`), sorted = () => [...mine].sort((a, b) => a - b);
  let touched = chosen !== undefined && chosen !== null, later = false, odd = "", from = 1, asked = 0, why = new Map(), told = null;
  const misread = `试读的页要写成 1-2 或 3,5，都在 1 到 ${file.pages} 之间`;
  const grid = el("ol", { class: "leaves" }), said = el("div", { "aria-live": "polite" }), oddly = el("p", { class: "bad", role: "alert" });
  const typed = el("input", { type: "text", "data-k": "trial", value: spans(sorted()) });
  const jump = el("input", { type: "number", min: 1, max: file.pages, "data-k": "trial-jump", "aria-label": "看第几页" });
  const show = (no) => { from = Math.max(1, Math.min(no, file.pages - EACH + 1)); lay(); };
  const set = (pages, byReader) => {
    mine.clear();
    pages.forEach((n) => mine.add(n));
    if (byReader) { touched = true; later = false; }
    odd = "";
    typed.value = spans(sorted());
    lay();
    speak();
    changed();
  };
  /* 一页一个格子，造过的留着用：图不重取，正按着的、焦点所在的不会被换掉 */
  const made = new Map();
  const leaf = (no) => {
    if (!made.has(no)) {
      const t = tick("试读", { "data-k": `try-${no}`, "aria-label": `试读${called(no)}`, onchange: (e) => { const now = new Set(mine); if (e.target.checked) now.add(no); else now.delete(no); set(now, true); } }), note = el("small", { class: "soft" });
      made.set(no, { box: t.box, note, node: el("li", {}, el("button", { type: "button", class: "scan", "aria-label": `放大${called(no)}`, onclick: () => showPage(where, no) }, el("img", { src: file.src(no, true), alt: called(no), loading: "lazy" })),
        el("span", {}, called(no), note), t.row, no < file.pages ? button("选这页和下页", () => set([no, no + 1], true), { class: "small", "data-k": `pair-${no}`, "aria-label": `试读第 ${no} 页和第 ${no + 1} 页` }) : null) });
    }
    const one = made.get(no);
    one.box.checked = mine.has(no);
    one.note.textContent = why.has(no) ? `　${why.get(no)}` : "";
    return one.node;
  };
  const lay = () => {
    const now = Array.from({ length: Math.min(EACH, file.pages - from + 1) }, (_, i) => leaf(from + i));
    if (now.length !== grid.children.length || now.some((x, i) => grid.children[i] !== x)) grid.replaceChildren(...now);
  };
  /* 有把握的已经替读者摆上；没把握的只说，不替他定 */
  const speak = () => {
    oddly.textContent = odd && `${odd}。`;  // 写错的话留在那一格下面，改对了才没有
    if (odd) typed.setAttribute("aria-invalid", "true"); else typed.removeAttribute("aria-invalid");
    said.replaceChildren(...flat(odd ? [] : [
      touched && mine.size ? p(`试读第 ${spans(sorted())} 页。`) : later ? p("识书以后由程序按难易挑两页，挑了哪几页会写明。") : !told ? p("正在本机查找正文页……", { class: "soft" })
        : told.sure && !touched ? p(`已推荐试读页：${told.why}。可以修改。`) : p([el("b", {}, "请选两页试读。"), `${told.why}。`]),
      told?.pages.length && (touched || !told.sure) && spans(sorted()) !== spans(told.pages) ? acts(button(`选推荐的第 ${spans(told.pages)} 页`, () => { set(told.pages, true); show(told.pages[0]); }, { class: "small", "data-k": "trial-suggested" })) : null,
      !mine.size && !later && told ? acts(button("暂不选，识书以后由程序挑", () => { later = touched = true; speak(); changed(); }, { class: "small", "data-k": "trial-later" })) : null,
      sorted().some((n) => why.has(n)) ? p(sorted().filter((n) => why.has(n)).map((n) => `${called(n)}${why.get(n)}`).join("；") + "，试读结果可能没有正文。", { class: "bad" }) : null]));
  };
  /* 范围改了再问一次；读者已经挑过的，只换说明，不动他挑的 */
  const rescan = async () => {
    const count = asked += 1;
    const got = await lookAll("suggest_trial", { ...file.ask, pages: range() }).catch((x) => ({ pages: [], sure: false, why: x.message.replace(/。$/, ""), skipped: [] }));
    if (!still(turn) || count !== asked) return;
    told = got;
    why = new Map(got.skipped.map((x) => [x.page, x.why]));
    if (!touched && !later) { mine.clear(); if (got.sure) got.pages.forEach((n) => mine.add(n)); typed.value = spans(sorted()); }
    if (got.pages.length && !touched) show(Math.max(1, got.pages[0] - 2)); else lay();
    speak();
    if (!touched) changed();
  };
  /* 写错的不吞掉也不改成别的：说哪里不对，改好以前不许签 */
  const read = () => {
    const want = readPages(typed.value, file.pages);
    if (want?.length) { set(want, true); show(want[0]); return; }
    [odd, touched, later] = [misread, true, false];
    speak();
    changed();
  };
  for (const e of ["change", "carried"]) typed.addEventListener(e, read);
  jump.addEventListener("change", () => show(Number(jump.value) || 1));
  if (mine.size) { from = Math.max(1, Math.min(sorted()[0] - 2, file.pages - EACH + 1)); lay(); }  // 没挑过的等推荐回来再摆，免得取了一排图又换一排
  speak();
  rescan();
  const put = (v, afterwards = false) => {  // 草稿摆回来
    const words = afterwards ? "" : (v || "").trim(), want = readPages(words, file.pages);
    [later, odd, touched] = [Boolean(afterwards), words && !want?.length ? misread : "", Boolean(afterwards || words)];
    mine.clear();
    (want || []).forEach((n) => mine.add(n));
    typed.value = odd ? words : spans(sorted());
    if (want?.length) show(Math.max(1, want[0] - 2)); else if (told) lay();
    speak();
    if (!touched) rescan();
  };
  const ready = () => !odd && (mine.size > 0 || later);
  return { pages: sorted, value: () => spans(sorted()), ready, why: () => (ready() ? "" : odd ? `${odd}。` : "还没有选试读哪几页。"), rescan, put, raw: () => typed.value, later: () => later, touched: () => touched,
    node: [said, file.pages > EACH ? acts(button("看开头", () => show(1), { class: "small" }), button("往前", () => show(from - EACH), { class: "small" }), button("往后", () => show(from + EACH), { class: "small" }), button("看末尾", () => show(file.pages), { class: "small" }),
      el("label", { class: "inline" }, "看第 ", jump, " 页")) : null, grid, hint("点开可以放大，只在本机查看，不发送内容，不产生费用。相连的两页更容易有完整的段落。"),
      el("div", { class: "form" }, field("试读哪几页", typed, "相连的两页正文最能看出译文质量；名单密集、版面特殊的页，能看出这本书办不办得了。")), oddly] };
};

/* --- 三样东西 ---
   e：LOOK opening_deal 那张单子。tickRow：“另要中文样稿”那一行勾选，由第一屏造，默认不勾。 */
export const trialWays = (e, tickRow) => ({ prices: [
  el("div", { class: "priceline" }, el("span", {}, el("b", {}, "照录并核对原文"), "　检查识字和分段是否准确"), costCell(e.early)),
  el("div", { class: "priceline" }, tickRow, el("span", { class: "cost" }, "另加", costCell(e.try_translate.cost)))],
  words: [hint("查看原页只在本机进行，不发送内容，不产生费用。"),
  hint("照录只有原文，没有中文。想先看译文好不好读，请勾选中文样稿：选相连的两三段完整正文，最多发送一次，不自动重试。现在不勾，看完照录以后仍可单独试译。")] });

/* --- 停下来时手里有什么 ---
   s：LOOK trial 的 state，或者书的 tried（两处是同一份）。 */
const GOOD = new Set(["译回", "一部分"]);
export const sampleState = (s) => (s ? el("ul", { class: "lists", "data-key": "trial-state" },
  el("li", {}, "原页可以在本机查看，不产生费用"),
  el("li", {}, s.copied.length ? `原文照录了 ${s.copied.length} 页：第 ${spans(s.copied)} 页` : "没有一页照录成功", s.blank.length ? `，其中第 ${spans(s.blank)} 页没有正文` : "", s.lost.length ? el("span", { class: "bad" }, `；第 ${spans(s.lost)} 页没有照录成功`) : ""),
  el("li", { class: ["没办成", "结果不明", "没有发"].includes(s.chinese) ? "bad" : null }, GOOD.has(s.chinese) ? el("b", {}, s.words) : s.words)) : null);

/* --- 中文样稿：有了就放最前；没有就说清为什么，能试的给一张单子 ---
   view：LOOK trial 交回的。 */
export const sampleBlock = (view) => {
  const done = view.translation, got = (done?.segments || []).filter((x) => x.text);
  if (done) {
    const on = (id) => view.pages.filter((t) => t.segments.some((s) => s.segment_id === id)).map((t) => t.no).join("、");
    return section("sample", got.length ? "中文样稿" : "", sampleState(view.state),
      got.length ? el("p", {}, el("b", {}, "这是中文样稿，全书译名还没有定，也没有校对。"), "正式翻译时会统一译名和文风，可能会再译一遍；内容与这次完全相同的才沿用，沿用的也照样校对、通读。") : null,
      got.map((x) => el("div", { class: "zh" }, el("div", { class: "read" }, el("b", {}, `${x.role}　第 ${on(x.segment_id)} 页`), x.text), fold(`zh-${x.segment_id}`, "对照原文", el("div", { class: "read" }, x.source)))),
      got.length < done.segments.length && got.length ? p(`发送了 ${done.segments.length} 段，其中 ${done.segments.length - got.length} 段没有收到译文。不会自动重试。`, { class: "bad" }) : null,
      done.why ? p(`${done.why}。${got.length ? "" : "没有自动重试，也不会再发送。照录仍然保留，可以继续下一步。"}`, { class: "bad" }) : null,
      fold("sample-cost", "这次的用量、没有译的段", facts(["预计", done.expected ? done.expected.words : "没有记录"], ["实际用量", done.actual ? `${fullText(done.actual.tokens, "Token")}（${done.actual.how}）` : "未知"]),
        done.left_out?.length ? list(done.left_out.map((x) => `第 ${x.pages.map((n) => n.slice(1)).join("、")} 页 ${x.role}：${x.why}`)) : null));
  }
  return section("sample", "", sampleState(view.state), offerBlock(view));
};
/* 发送确认要写的，都照手上这张单子；picked 是勾着的几段 */
const sampleSend = (now, picked, to) => ({ title: "确认发送中文样稿", yes: "确认并发送", count: "最多 1 次，不自动重试", to, what: `第 ${[...new Set(picked.flatMap((x) => x.pages.map((n) => Number(String(n).slice(1)))))].sort((a, b) => a - b).join("、")} 页里 ${now.count ?? picked.length} 段的原文，连同前后相邻的原文，不发页图`,
  hold: now.bound ? amtText(now.bound.total, "Token") : undefined, cost: costSaid(now.cost), scope: `只译这几段，只发送一次。整本翻译另行确认。累计上限 ${amtText(now.cap.will_be ?? now.cap.granted, "Token")}`,
  not: "没有勾选的段、整本翻译；没有译成、译文不全的也不会自动重试" });
const offerBlock = (view) => {
  const o = view.offer;
  if (!o) return null;
  const none = view.sample && !view.sample.count, able = o.objects.some((x) => x.can && x.role === "正文");
  if (!o.objects.length || (none && !able)) return p([el("b", {}, "这几页不能试译。"), `${view.sample?.words || o.why_not.join("；")}。照录仍可查看。`]);
  let segments = null, count = 0, timer = 0;
  const turn = at.turn, box = el("div", { "aria-live": "polite" }), cap = el("input", { type: "text", "data-k": "try-cap", placeholder: `不填就仍是 ${amtText(o.cap.granted, "Token")}` });
  const ticks = o.objects.map((x) => [x, tick(`${x.role}　${x.text.slice(0, 40)}${x.can ? "" : `　（不能单独译：${x.why_not}）`}`, { checked: x.picked, disabled: !x.can, "data-k": `pick-${x.segment_id}` })]);
  const capOff = () => (cap.value.trim() ? capCheck(cap.value).error || "" : "");
  const asked = () => ({ ...(segments ? { segments } : {}), ...(cap.value.trim() ? { cap: capCheck(cap.value).text } : {}), ...guard.ask() });
  /* 按下去只是打开确认框；看过、确认了才发，交的是框里那一张的码 */
  const send = async (me) => {
    const now = shown[0], picked = ticks.filter(([, t]) => t.box.checked).map(([x]) => x), conn = keys.used().find((c) => c.models.some((m) => m.ref === now.model));
    if (!await askSend(sampleSend(now, picked, conn && `${conn.label}（${conn.host}），模型 ${conn.models.find((m) => m.ref === now.model).name}`))) return;
    if (now !== shown[0]) { wrong(me, "报价刚刚变了，没有发送。请看过新的报价再确认。"); return; }
    await doHere("try_translate", { token: now.token, ...asked() }, "", me);
  };
  const lay = (now, sample, short) => { shown = [now, sample, short]; guard.lay(now.money ?? undefined); box.replaceChildren(...flat([sample ? p(`${sample.words}。`) : null,
    facts(["预计费用", costCell(now.cost)], ["新增预留", now.bound ? `最多 ${amtText(now.bound.total, "Token")}，不代表已扣费` : "未知"], ["模型", named(now.model || "未知")]), lackWords([now.cost]), exampleFold("example-try", [["中文样稿", now.cost]]),
    now.why_not.map((w) => p(`${w}。`, { class: "bad" })), short > 0 ? [adoptField(now.cap.suggest, "Token", cap), field("累计上限改为", cap)] : null, guard.node, keys.node, keys.why() ? p(keys.why(), { class: "bad" }) : null,
    acts(button("发送中文样稿…", send, { disabled: !now.can || Boolean(guard.why() || keys.why() || capOff()), "data-k": "try-go" }))])); if (capOff()) wrong(cap, capOff()); };
  /* 改了就等一小会儿再问，后问的说了算；问回来以前按不下去。上限写错的不去问，话写在格子下面 */
  const changed = () => {
    const mine = count += 1, off = capOff();
    clearTimeout(timer);
    wrong(cap, off);
    if (off) { const go_ = box.querySelector('[data-k="try-go"]'); if (go_) go_.disabled = true; return; }
    box.replaceChildren(p("正在重新计算……", { class: "soft" }));
    timer = setTimeout(async () => {
      if (!still(turn)) return;
      try { const got = await look("trial", asked()); if (still(turn) && mine === count) lay(got.offer, got.sample, got.short); }
      catch (x) { if (still(turn) && mine === count) box.replaceChildren(p(x.message, { class: "bad" }), acts(button("重新计算", changed))); }
    }, 300);
  };
  const guard = guardForm("try", () => changed(), true), keys = keyGate({ changed: () => lay(...shown) });
  let shown = [o, view.sample, view.short];
  keys.lay(at.book?.plan);
  for (const [, t] of ticks) t.box.addEventListener("change", () => { segments = ticks.filter(([, x]) => x.box.checked).map(([x]) => x.segment_id); if (segments.length) changed(); else { count += 1; clearTimeout(timer); box.replaceChildren(p("还没有选择段落。")); } });
  cap.addEventListener("change", changed);
  cap.addEventListener("input", (e) => { if (!e.isTrusted) changed(); else if (!capOff()) wrong(cap, ""); });  // “采用建议”是程序填进来的，没有 change
  lay(...shown);
  keys.take().catch(() => {});  // 书目取过连接以后，密钥可能查过、填过
  return el("div", { class: "tellme" }, el("h4", {}, "中文样稿（可选）"), p("把下面几段译成中文，看过再决定要不要翻译整本。不做也可以继续下一步。最多发送一次，没有译成或译文不全都不自动重试。"), box,
    fold("try-pick", "更换段落", ticks.map(([, t]) => t.row)));
};

/* --- 照录那一栏：跨页的段 ---
   t：trial_view 的一页，s：它的一段。同一段印在两页上的，本页只摆本页这一截；没合缝的写待核，不去重。 */
export const segmentText = (t, s) => t.across?.joined.find((x) => x.segment_id === s.segment_id)?.text ?? s.text;
export const acrossMarks = (t, s) => {
  const joined = t.across?.joined.find((x) => x.segment_id === s.segment_id), open = (t.across?.open || []).filter((x) => x.segment_id === s.segment_id);
  return [joined ? hint(`跨页接续：${joined.words}。这里只显示本页的部分。`) : null, open.map((x) => (x.kind === "还没合缝，待核" ? p(`待核：${x.words}。`, { class: "bad hint" }) : hint(`${x.words}。`)))];
};
/* 说不清落在哪一段的缝，摆在这一页末尾 */
export const looseSeams = (t) => (t.across?.open || []).filter((x) => !x.segment_id).map((x) => p(x.kind === "还没合缝，待核" ? `待核：${x.words}。` : `${x.words}。`, { class: x.kind === "还没合缝，待核" ? "bad hint" : "hint" }));
