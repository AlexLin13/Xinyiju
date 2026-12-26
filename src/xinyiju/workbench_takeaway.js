/* 导出一份：挑哪一种，选放到哪个文件夹，写以前看清名字、地方和空间，写完报准数、能打开所在位置。
   地方由本机窗口问，网页只拿到一个号；取消、选错、写不成都留在这一格里，改一样再来就行。 */
import { acts, at, button, doHere, el, facts, filled, fold, here, hint, list, look, p, popup, talk, tick } from "./workbench_base.js";

const KIND = { one_file: ["一个网页，便于阅读", "只有一个文件，双击就能打开，也方便发给别人。"], zip: ["完整离线包（ZIP）", "一个文件，包含入口、插图和整页原图，解压以后打开。"], folder: ["整个文件夹", "内容和完整离线包相同，不压缩，直接复制过去。"] };
const mib = (n) => (n === null || n === undefined ? "未知" : n >= 2 ** 30 ? `${(n / 2 ** 30).toFixed(2)} GiB` : n >= 2 ** 20 ? `${(n / 2 ** 20).toFixed(1)} MiB` : `${Math.max(1, Math.round(n / 1024))} KiB`);
const upTo = (n, exact) => `${exact ? "正好" : "最多预留"} ${mib(n)}`;
const LIMITS = () => fold("take-limits", "几种限制的区别", list([
  "磁盘空间：保存位置所在的磁盘还剩多少。上面写的“最多预留”按最大情形计算，写完报准数。",
  "单个网页的大小限制：超过 200 MiB，多数浏览器难以打开。超过的不生成，请选完整离线包。",
  "模型容量：翻译时一次能给模型看多少、它一次能写多少，和导出无关。",
  "Token 上限：这本书累计最多用多少 Token，和导出无关。",
  "金额保护：启用以后，按所填费率决定是否继续发送，和导出无关。"]), hint("导出只看前两项，全部在本机完成，不发送请求，不产生费用。"));
const WAYS = { folder: "选文件夹的窗口已打开，请在那里选择。要选的是文件夹，不是文件。看不到窗口时，它可能在其他窗口后面，请查看任务栏。", type: "填写路径的小窗已打开，请在那里填写。看不到窗口时，它可能在其他窗口后面，请查看任务栏。" };

const takeForm = (got, ask, called) => {
  if (got.problem) return [p(got.problem, { class: "bad" })];
  if (got.needs_make) return [p("还没有阅读版。先在本机生成一份，完成以后就能导出。不发送请求，不产生费用。"), acts(button("生成阅读版", (me) => doHere("new_web", got.scope === "正文" ? { scope: "正文" } : {}, "正在生成阅读版，只在这台电脑上进行。", me), { class: "go", "data-k": "make-first" }))];
  const usable = got.kinds.filter((k) => !k.why_not), first = usable.find((k) => k.recommended) || usable[0], turn = at.turn;
  ask = { ...ask, version: got.version };
  const picks = got.kinds.map((k) => [k, tick(el("b", {}, `${k.name || KIND[k.kind][0]}　${upTo(k.bytes, k.exact)}${k.bytes_open && k.bytes_open !== k.bytes ? `，解压后约 ${mib(k.bytes_open)}` : ""}${k === first ? "（建议）" : ""}`),
    { type: "radio", name: `take-${called}`, value: k.kind, checked: k === first, disabled: Boolean(k.why_not), "data-k": `take-${k.kind}` })]);
  const inside = el("div", { class: "inset", "aria-live": "polite" }), step = el("div", { "aria-live": "polite", "data-k": "take-step" }), withs = new Set(ask.with_figures || []);
  const chosen = () => (picks.find(([, t]) => t.box.checked) || [null])[0];
  /* 省略的逐样列位置和数目；几乎占满一页、没确认过的裁图，勾了才带 */
  const left = (x) => el("li", {}, x.words || `${x.what}${x.pages?.length ? `，第 ${x.pages.join("、")} 页` : ""}${x.count > 1 ? `，${x.count} 处` : ""}`, x.can_include ? tick("这一张已核对，一起导出", { checked: withs.has(x.id), "data-k": `with-${x.id}`, onchange: async (e) => {
    if (e.target.checked) withs.add(x.id); else withs.delete(x.id);
    const more = { ...ask, with_figures: [...withs] }, now = await look("takeaway", more);
    if (turn === at.turn) box.replaceChildren(...takeForm(now, more, called));
  } }).row : null);
  const told = () => { const k = chosen(); step.replaceChildren(); inside.replaceChildren(...(k ? [el("h4", {}, "包含"), list(k.contents), ...(k.left_out.length ? [el("h4", {}, "不包含"), el("ul", { class: "lists" }, k.left_out.map(left))] : []), k.words ? hint(k.words) : ""] : [p("这几种现在都不能导出。")])); };
  for (const [, t] of picks) t.box.addEventListener("change", told);
  told();

  /* 选地方 → 看清楚 → 写 → 报准数。哪一步不成，话留在这一格，照样能重来。中途换了种类，手上这一趟作废 */
  let trip = 0;
  const choices = (words) => acts(button(words, () => place("folder"), { class: "go", "data-k": "take" }), button("自己写文件夹路径…", () => place("type"), { class: "quiet", "data-k": "take-type" }));
  const wrong = (words) => step.replaceChildren(el("div", { class: "tellme", "data-k": "take-wrong" }, p(words, { class: "bad" }), hint("没有保存，原有文件没有改动。可以重新选择。"), acts(button("重新选文件夹", () => place("folder"), { "data-k": "take-again" }))));
  const place = async (how) => {
    const mine = ++trip, asked = { ...here(), ...ask, kind: chosen().kind, ...(withs.size ? { with_figures: [...withs] } : {}) };
    popup(WAYS[how]);
    let got_;
    try { got_ = await talk("/do", { action: "take_place", ...asked, how }); } catch (e) { if (mine === trip) wrong(e.message); return; } finally { popup(""); }
    if (mine !== trip || chosen().kind !== asked.kind) return;
    if (got_.place) check(got_.place, asked); else step.replaceChildren(hint(got_.said));
  };
  const check = (to, asked) => step.replaceChildren(el("div", { class: "inset", "data-k": "take-where" }, el("h4", {}, "确认保存？"),
    facts(["形式", to.form], ["文件名", to.file], ["位置", to.folder], ["大小", `${upTo(to.reserve, to.exact)}${to.exact ? "" : "，写完报准数"}`], ["磁盘空间", to.room.words]),
    to.left_over.length ? hint(`那里有 ${to.left_over.length} 份上次没有写完的文件（名称以“.新译局没写完-”开头），不是成品。确认没有其他窗口正在写入以后，可以自行删除。`) : null,
    acts(button("存到这里", async () => {
      step.append(p("正在写入，写完会逐项核对，页数多的需要等一会儿……"));
      try { finished(await talk("/do", { action: "take_away", ...asked, place: to.id })); } catch (e) { wrong(e.message); }
    }, { class: "go", disabled: !to.room.ok, "data-k": "take-go" }), button("换个文件夹", () => place("folder"), { "data-k": "take-other" }), button("取消", () => step.replaceChildren(), { class: "quiet", "data-k": "take-no" }))));
  const finished = (made) => {
    const trouble = el("div", { "aria-live": "polite" });
    step.replaceChildren(el("div", { class: "tellme", "data-k": "take-done" }, el("h4", {}, "已保存"), facts(["形式", made.form], ["文件名", made.name], ["位置", made.folder], ["实际大小", made.size], ["已核对", made.checked.join("，")]), p(made.how),
      acts(button("打开所在的文件夹", async () => {
        try { await talk("/do", { action: "take_reveal", ...here(), id: made.id }); trouble.replaceChildren(); } catch (e) { trouble.replaceChildren(p(e.message, { class: "bad" })); }
      }, { "data-k": "take-reveal" })), trouble));
  };
  const box = el("div", {}, picks.map(([k, t]) => [t.row, hint(KIND[k.kind][1], k.why_not ? el("b", { class: "bad" }, `　不能导出：${k.why_not}`) : "")]), got.lacking?.length ? el("div", { class: "tellme" }, p(el("b", {}, "这一份里还没有：")), list(got.lacking)) : null, inside,
    (got.notes || []).map((w) => hint(w)), first ? choices("选文件夹…") : null, hint("先选保存到哪个文件夹，文件名由程序生成；选好以后会列出名称、位置和大小，确认以后才写入。同名文件不会覆盖，会自动另取名称。写完会重新打开核对一遍。"), step, LIMITS());
  return [box];
};
/* called 是“第几版”的叫法，由调用的那一屏给 */
export const takePanel = (version, called = "", primary = true) => { const ask = version ? { version } : {}; return filled(primary ? "take" : `take-${version}`, look("takeaway", ask),
  (got) => [el(primary ? "h3" : "h4", {}, `导出${called ? `：${called}` : ""}`), takeForm(got, ask, version || "now")]); };
