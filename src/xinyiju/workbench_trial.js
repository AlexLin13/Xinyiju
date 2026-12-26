/* 试读：挑哪两页、三样东西各要不要钱、停下来时手里到底有什么、中文样稿。
   推荐、单子、状态都照后台的摆；样稿从不替读者勾上，点一次最多发一次。 */
import { acts, at, button, capRead, el, facts, field, flat, fold, fullText, hint, list, look, lookAll, named, doHere, p, section, showPage, spans, still, tick } from "./workbench_base.js";
import { costCell, exampleFold, keyGate, lackWords } from "./workbench_open.js";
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
  const wrong = `试读的页要写成 1-2 或 3,5，都在 1 到 ${file.pages} 之间`;
  const grid = el("ol", { class: "leaves" }), said = el("div", { "aria-live": "polite" });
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
        el("span", {}, called(no), note), t.row, no < file.pages ? button("这页和下页", () => set([no, no + 1], true), { class: "small", "data-k": `pair-${no}`, "aria-label": `就试读第 ${no} 页和第 ${no + 1} 页` }) : null) });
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
  const speak = () => said.replaceChildren(...flat(odd ? [p(`${odd}。`, { class: "bad" })] : [
    touched && mine.size ? p(`试读第 ${spans(sorted())} 页。`) : later ? p("不在这里挑：识书以后由它照难易挑两页，挑了哪几页会写明。") : !told ? p("正在这台电脑上看哪几页是正文……", { class: "soft" })
      : told.sure && !touched ? p(`先替你摆上：${told.why}。可以改。`) : p([el("b", {}, "请你点两页要试读的。"), `${told.why}。`]),
    told?.pages.length && (touched || !told.sure) && spans(sorted()) !== spans(told.pages) ? acts(button(`就用第 ${spans(told.pages)} 页`, () => { set(told.pages, true); show(told.pages[0]); }, { class: "small", "data-k": "trial-suggested" })) : null,
    !mine.size && !later && told ? acts(button("说不准，识书以后由它挑", () => { later = touched = true; speak(); changed(); }, { class: "small", "data-k": "trial-later" })) : null,
    sorted().some((n) => why.has(n)) ? p(sorted().filter((n) => why.has(n)).map((n) => `${called(n)}${why.get(n)}`).join("；") + "，试出来可能没有正文。", { class: "bad" }) : null]));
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
    [odd, touched, later] = [wrong, true, false];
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
    [later, odd, touched] = [Boolean(afterwards), words && !want?.length ? wrong : "", Boolean(afterwards || words)];
    mine.clear();
    (want || []).forEach((n) => mine.add(n));
    typed.value = odd ? words : spans(sorted());
    if (want?.length) show(Math.max(1, want[0] - 2)); else if (told) lay();
    speak();
    if (!touched) rescan();
  };
  const ready = () => !odd && (mine.size > 0 || later);
  return { pages: sorted, value: () => spans(sorted()), ready, why: () => (ready() ? "" : odd ? `${odd}。` : "还没有定试读哪几页。"), rescan, put, raw: () => typed.value, later: () => later, touched: () => touched,
    node: [said, file.pages > EACH ? acts(button("看开头", () => show(1), { class: "small" }), button("往前", () => show(from - EACH), { class: "small" }), button("往后", () => show(from + EACH), { class: "small" }), button("看末尾", () => show(file.pages), { class: "small" }),
      el("label", { class: "inline" }, "看第 ", jump, " 页")) : null, grid, hint("点开能放大，在这台电脑上看，不联网、不花钱。挨着的两页更容易有从头到尾完整的段。"),
      el("div", { class: "form" }, field("试读哪几页", typed, "正文连着的两页最看得出译得怎样；名单密的、版面怪的，看得出能不能办。"))] };
};

/* --- 三样东西 ---
   e：LOOK opening_deal 那张单子。tickRow：“再给我中文样稿”那一行勾选，由第一屏造，默认不勾。 */
const costOnly = (c) => { const x = costCell(c), b = x.querySelector?.("b"); if (b) b.textContent = b.textContent.replace(/^约 ?/, ""); return x; };
export const trialWays = (e, tickRow) => ({ prices: [
  el("div", { class: "priceline" }, el("span", {}, el("b", {}, "照录并核对原文"), "　看它认字、断段准不准"), costCell(e.early)),
  el("div", { class: "priceline" }, tickRow, el("span", { class: "cost" }, "另加约", costOnly(e.try_translate.cost)))],
  words: [hint("只看原页不联网、不花钱，就在这台电脑上看。"),
  hint("想知道译成中文好不好读，要勾上这一样：照录只有原文，没有中文。挑连着的两三段完整的正文，最多发一次；现在不勾，看完照录也还能单独试译。")] });

/* --- 停下来时手里有什么 ---
   s：LOOK trial 的 state，或者书的 tried（两处是同一份）。 */
const GOOD = new Set(["译回", "一部分"]);
export const sampleState = (s) => (s ? el("ul", { class: "lists", "data-key": "trial-state" },
  el("li", {}, "原页可以看，在这台电脑上，不花钱"),
  el("li", {}, s.copied.length ? `原文照录了 ${s.copied.length} 页：第 ${spans(s.copied)} 页` : "一页也没有照录成", s.blank.length ? `，其中第 ${spans(s.blank)} 页没有正文` : "", s.lost.length ? el("span", { class: "bad" }, `；第 ${spans(s.lost)} 页没有抄出来`) : ""),
  el("li", { class: ["没办成", "结果不明", "没有发"].includes(s.chinese) ? "bad" : null }, GOOD.has(s.chinese) ? el("b", {}, s.words) : s.words)) : null);

/* --- 中文样稿：有了就放最前；没有就说清为什么，能试的给一张单子 ---
   view：LOOK trial 交回的。 */
export const sampleBlock = (view) => {
  const done = view.translation, got = (done?.segments || []).filter((x) => x.text);
  if (done) {
    const on = (id) => view.pages.filter((t) => t.segments.some((s) => s.segment_id === id)).map((t) => t.no).join("、");
    return section("sample", got.length ? "中文样稿" : "", sampleState(view.state),
      got.length ? el("p", {}, el("b", {}, "这是试译，还没有全书定名，也没有校对。"), "正式办的时候名字、文风会统一，可能要再译一遍；要送的和这次一模一样才沿用，沿用的也照样校对、通读。") : null,
      got.map((x) => el("div", { class: "zh" }, el("div", { class: "read" }, el("b", {}, `${x.role}　第 ${on(x.segment_id)} 页`), x.text), fold(`zh-${x.segment_id}`, "对照原文", el("div", { class: "read" }, x.source)))),
      got.length < done.segments.length && got.length ? p(`送了 ${done.segments.length} 段，有 ${done.segments.length - got.length} 段没有译回来。不会自动再发。`, { class: "bad" }) : null,
      done.why ? p(`${done.why}。${got.length ? "" : "没有自动重试，也不会再收一次钱；照录还在，可以照样往下定。"}`, { class: "bad" }) : null,
      fold("sample-cost", "这次试译花了多少、没译哪几段", facts(["上次预计", done.expected ? done.expected.words : "没有记下"], ["实际", done.actual ? `${fullText(done.actual.tokens, "Token")}（${done.actual.how}）` : "还没有结果"]),
        done.left_out?.length ? list(done.left_out.map((x) => `第 ${x.pages.map((n) => n.slice(1)).join("、")} 页 ${x.role}：${x.why}`)) : null));
  }
  return section("sample", "", sampleState(view.state), offerBlock(view));
};
const offerBlock = (view) => {
  const o = view.offer;
  if (!o) return null;
  const none = view.sample && !view.sample.count, able = o.objects.some((x) => x.can && x.role === "正文");
  if (!o.objects.length || (none && !able)) return p([el("b", {}, "这几页不能试译。"), `${view.sample?.words || o.why_not.join("；")}。照录照样能看。`]);
  let segments = null, count = 0, timer = 0;
  const turn = at.turn, box = el("div", { "aria-live": "polite" }), cap = el("input", { type: "text", "data-k": "try-cap", placeholder: `不写就还是 ${fullText(o.cap.granted, "Token")}` });
  const ticks = o.objects.map((x) => [x, tick(`${x.role}　${x.text.slice(0, 40)}${x.can ? "" : `　（不能单独译：${x.why_not}）`}`, { checked: x.picked, disabled: !x.can, "data-k": `pick-${x.segment_id}` })]);
  const asked = () => ({ ...(segments ? { segments } : {}), ...(cap.value.trim() ? { cap: capRead(cap.value, "Token") } : {}), ...guard.ask() });
  const lay = (now, sample, short) => { shown = [now, sample, short]; guard.lay(now.money ?? undefined); box.replaceChildren(...flat([sample ? p(`${sample.words}。`) : null,
    facts(["预计多花", costCell(now.cost)], ["最多占", now.bound ? `${fullText(now.bound.total, "Token")}，发出以前先占着` : "算不出"], ["谁来译", named(now.model || "")]), lackWords([now.cost]), exampleFold("example-try", [["试译", now.cost]]),
    now.why_not.map((w) => p(`${w}。`, { class: "bad" })), short > 0 ? [adoptField(now.cap.suggest, "Token", cap), field("累计上限改到", cap)] : null, guard.node, keys.node, keys.why() ? p(keys.why(), { class: "bad" }) : null,
    acts(button("同意试译这几段，最多发一次", () => doHere("try_translate", { token: now.token, ...asked() }), { class: "pay", disabled: !now.can || Boolean(guard.why() || keys.why()), "data-k": "try-go" }))])); };
  /* 改了就等一小会儿再问，后问的说了算；问回来以前按不下去 */
  const changed = () => {
    const mine = count += 1;
    box.replaceChildren(p("正在重算……", { class: "soft" }));
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!still(turn)) return;
      try { const got = await look("trial", asked()); if (still(turn) && mine === count) lay(got.offer, got.sample, got.short); }
      catch (x) { if (still(turn) && mine === count) box.replaceChildren(p(x.message, { class: "bad" })); }
    }, 300);
  };
  const guard = guardForm("try", () => changed(), true), keys = keyGate({ changed: () => lay(...shown) });
  let shown = [o, view.sample, view.short];
  keys.lay(at.book?.plan);
  for (const [, t] of ticks) t.box.addEventListener("change", () => { segments = ticks.filter(([, x]) => x.box.checked).map(([x]) => x.segment_id); if (segments.length) changed(); else { count += 1; box.replaceChildren(p("一段也没有选。")); } });
  cap.addEventListener("change", changed);
  lay(...shown);
  keys.take().catch(() => {});  // 书目取过连接以后，钥匙可能查过、填过
  return el("div", { class: "tellme" }, el("h4", {}, "想先看看译成中文是什么样"), p("把下面几段译成中文给你看，再决定办不办整本。不试也照样能往下办。最多发一次，坏了、缺了都不自动再试。"), box,
    fold("try-pick", "换几段", ticks.map(([, t]) => t.row)));
};

/* --- 照录那一栏：跨页的段 ---
   t：trial_view 的一页，s：它的一段。同一段印在两页上的，本页只摆本页这一截；没合缝的写待核，不去重。 */
export const segmentText = (t, s) => t.across?.joined.find((x) => x.segment_id === s.segment_id)?.text ?? s.text;
export const acrossMarks = (t, s) => {
  const joined = t.across?.joined.find((x) => x.segment_id === s.segment_id), open = (t.across?.open || []).filter((x) => x.segment_id === s.segment_id);
  return [joined ? hint(`跨页接续：${joined.words}。这里只摆本页的这一截。`) : null, open.map((x) => (x.kind === "还没合缝，待核" ? p(`待核：${x.words}。`, { class: "bad hint" }) : hint(`${x.words}。`)))];
};
/* 说不清落在哪一段的缝，摆在这一页末尾 */
export const looseSeams = (t) => (t.across?.open || []).filter((x) => !x.segment_id).map((x) => p(x.kind === "还没合缝，待核" ? `待核：${x.words}。` : `${x.words}。`, { class: x.kind === "还没合缝，待核" ? "bad hint" : "hint" }));
