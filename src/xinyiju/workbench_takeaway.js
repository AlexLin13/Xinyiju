/* 导出一份：选内容和类型，选放到哪个文件夹，写以前看清名字、地方和空间，写完报准数、能打开所在位置。
   地方由本机窗口问，网页只拿到一个号；取消、选错、写不成都留在这一格里，改一样再来就行。 */
import { acts, at, button, doHere, el, facts, filled, fold, hint, list, look, p, popup, talk, tick, here } from "./workbench_base.js";

const CONTENT = { zh: ["纯中文", "中文正文、注和插图。"], scan: ["中文加整页扫描", "按原书一页一组：先放这一页的扫描图，再放从这一页开始的译文。扫描图多，文件大。"], source: ["中文加原文", "每一段中文后面跟着这一段原文。"] };
const FORMAT = { epub: ["EPUB", "一个 .epub 文件，给电子书阅读软件打开。"], html: ["HTML", "用浏览器打开；带整页扫描时是一个文件夹。"] };
const mib = (n) => (n === null || n === undefined ? "未知" : n >= 2 ** 30 ? `${(n / 2 ** 30).toFixed(2)} GiB` : n >= 2 ** 20 ? `${(n / 2 ** 20).toFixed(1)} MiB` : `${Math.max(1, Math.round(n / 1024))} KiB`);
const LIMITS = () => fold("take-limits", "导出的大小限制", list([
  "磁盘空间：保存位置所在的磁盘还剩多少。“预计最多”按图片不压缩计算。",
  "单个网页：超过 200 MiB 的不生成，多数浏览器难以打开，请改选 EPUB。"]), hint("导出在本机完成，不发送请求，不产生费用，也不占用 Token 上限和金额保护。"));
const WAYS = { folder: "请在打开的窗口里选择文件夹。看不到窗口时，请查看任务栏。", type: "请在打开的窗口里填写路径。看不到窗口时，请查看任务栏。" };

const takeForm = (got, ask, called) => {
  if (got.problem) return [p(got.problem, { class: "bad" })];
  if (got.needs_make) return [p("还没有阅读版，请先在本机生成。不发送请求，不产生费用。"), acts(button("生成阅读版", (me) => doHere("new_web", got.scope === "正文" ? { scope: "正文" } : {}, "正在生成阅读版，只在这台电脑上进行。", me), { class: "go", "data-k": "make-first" }))];
  const turn = at.turn;
  ask = { ...ask, version: got.version };
  const usable = got.choices.filter((c) => !c.why_not), first = usable[0];
  const radios = (group, table) => Object.entries(table).map(([value, [name, words]]) => {
    const t = tick(el("b", {}, name), { type: "radio", name: `take-${group}-${called}`, value, checked: first ? first[group] === value : false, "data-k": `take-${group}-${value}` });
    return { value, t, words };
  });
  const contents = radios("content", CONTENT), formats = radios("format", FORMAT);
  const inside = el("div", { class: "inset", "aria-live": "polite" }), step = el("div", { "aria-live": "polite", "data-k": "take-step" });
  const picked = (rows) => (rows.find((r) => r.t.box.checked) || {}).value;
  const chosen = () => got.choices.find((c) => c.content === picked(contents) && c.format === picked(formats));

  /* 选地方 → 看清楚 → 写 → 报准数。哪一步不成，话留在这一格，照样能重来。中途换了选项，手上这一趟作废 */
  let trip = 0;
  const go = button("选文件夹…", () => place("folder"), { class: "go", "data-k": "take" }), typed = button("填写文件夹路径…", () => place("type"), { class: "quiet", "data-k": "take-type" });
  const told = () => {
    trip++;
    const c = chosen();
    step.replaceChildren();
    inside.replaceChildren(...(c ? [p(c.why_not || c.words, c.why_not ? { class: "bad" } : {}), c.why_not ? "" : hint(`文件名类似：${c.file}`)] : [p("请选内容和类型。")]));
    go.disabled = typed.disabled = !c || Boolean(c.why_not);
  };
  for (const r of [...contents, ...formats]) r.t.box.addEventListener("change", told);
  told();
  const wrong = (words) => step.replaceChildren(el("div", { class: "tellme", "data-k": "take-wrong" }, p(words, { class: "bad" }), hint("没有保存，原有文件没有改动。可以重新选择。"), acts(button("重新选文件夹", () => place("folder"), { "data-k": "take-again" }))));
  const place = async (how) => {
    const c = chosen(), mine = ++trip, asked = { ...here(), ...ask, content: c.content, format: c.format };
    popup(WAYS[how]);
    let got_;
    try { got_ = await talk("/do", { action: "take_place", ...asked, how }); } catch (e) { if (mine === trip) wrong(e.message); return; } finally { popup(""); }
    if (mine !== trip || at.turn !== turn) return;
    if (got_.place) check(got_.place, asked); else step.replaceChildren(hint(got_.said));
  };
  const check = (to, asked) => step.replaceChildren(el("div", { class: "inset", "data-k": "take-where" }, el("h4", {}, "确认保存？"),
    facts(["形式", to.form], ["文件名", to.file], ["位置", to.folder], ["大小", `预计最多 ${mib(to.reserve)}，写完显示实际大小`], ["磁盘空间", to.room.words]),
    to.left_over.length ? hint(`那里有 ${to.left_over.length} 份上次没有写完的文件（名称以“.新译局没写完-”开头），不是成品。没有其他窗口正在写入时可以删除。`) : null,
    acts(button("存到这里", async () => {
      step.append(p("正在写入并核对，页数多的需要等一会儿……"));
      try { finished(await talk("/do", { action: "take_away", ...asked, place: to.id })); } catch (e) { wrong(e.message); }
    }, { class: "go", disabled: !to.room.ok, "data-k": "take-go" }), button("换个文件夹", () => place("folder"), { "data-k": "take-other" }), button("取消", () => step.replaceChildren(), { class: "quiet", "data-k": "take-no" }))));
  const finished = (made) => {
    const trouble = el("div", { "aria-live": "polite" });
    step.replaceChildren(el("div", { class: "tellme", "data-k": "take-done" }, el("h4", {}, "已保存"), facts(["形式", made.form], ["文件名", made.name], ["位置", made.folder], ["实际大小", made.size], ["已核对", made.checked.join("，")]), p(made.how),
      acts(button("打开所在的文件夹", async () => {
        try { await talk("/do", { action: "take_reveal", ...here(), id: made.id }); trouble.replaceChildren(); } catch (e) { trouble.replaceChildren(p(e.message, { class: "bad" })); }
      }, { "data-k": "take-reveal" })), trouble));
  };
  const rows = (title, items) => [el("h4", {}, title), items.map((r) => [r.t.row, hint(r.words)])];
  return [el("div", {}, rows("内容", contents), rows("类型", formats), got.lacking?.length ? el("div", { class: "tellme" }, p(el("b", {}, "这一份缺少：")), list(got.lacking)) : null, inside,
    (got.notes || []).map((w) => hint(w)), acts(go, typed), hint("选好文件夹后先列出名称、位置和大小，确认以后才写入，写完再核对一遍。文件名由程序生成，不覆盖同名文件。"), step, LIMITS())];
};
/* called 是“第几版”的叫法，由调用的那一屏给 */
export const takePanel = (version, called = "", primary = true) => { const ask = version ? { version } : {}; return filled(primary ? "take" : `take-${version}`, look("takeaway", ask),
  (got) => [el(primary ? "h3" : "h4", {}, `导出${called ? `：${called}` : ""}`), takeForm(got, ask, version || "now")]); };
