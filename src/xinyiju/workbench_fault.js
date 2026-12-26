/* 选进来的原件没有导入成功：一张留得住的卡，写明停在本机哪一步、没有发送、下一步怎么办，诊断能复制。
   事实都在后台 intake_fault，换一屏再回来还在；导入成功或者读者收起它才没有。 */
import { acts, at, button, el, fold, hint, list, lookAll, p, still, talk, tell, wrong } from "./workbench_base.js";

/* box 是一段字，或者一个只读的格子；by 是按下的钮，没复制成的话写在它下面 */
export const copyOut = async (box, done = "诊断已复制。", by) => {
  try { await navigator.clipboard.writeText(box.value ?? box.textContent); tell(done); return; } catch { /* 浏览器不让写剪贴板的，替读者选中，自己按 Ctrl+C */ }
  if (box.select) { box.focus(); box.select(); } else getSelection().selectAllChildren(box);
  const words = "浏览器不允许直接复制，已经替你选中，请按 Ctrl+C。";
  if (by) wrong(by, words); else tell(words);
};
const card = (x, again) => {
  const told = el("pre", { class: "said", tabindex: "0" }, x.diagnosis), busy = el("div", { "aria-live": "polite" });
  return el("section", { class: "warn", "data-key": "source-fault", "data-code": x.id }, el("h3", {}, "原书没有导入成功"), p(el("b", {}, x.name)), p(x.words, { class: "bad" }),
    p(`停在：${x.stage}。`), p(x.not_sent), el("h4", {}, "可以这样处理"), list(x.advice),
    /* 又没成的话，不走成功提示，again 会把新的一张卡画出来；连重试都没有交上去的，错写在钮下面，这张卡留着 */
    acts(button("重试导入", async () => {
      busy.replaceChildren(p("正在本机重新排版，页数多的需要等一会儿……"));
      try { const got = await talk("/do", { action: "retry_source", id: x.id }); if (got.ok !== false) tell(got.said, true); } finally { busy.replaceChildren(); }
      again();
    }, { class: "go", "data-k": "fault-again" }), button("关闭提示", async () => { await talk("/do", { action: "drop_source_fault", id: x.id }); again(); }, { class: "quiet", "data-k": "fault-drop" })), busy,
    fold("fault-told", "诊断信息", hint("需要别人协助时，把这几行发给他。其中没有书名、路径、正文和 API 密钥。"), told, acts(button("复制诊断", (me) => copyOut(told, undefined, me), { class: "small", "data-k": "fault-copy" }))));
};
/* 放在选原书那一格上面；没有出过错就是空的。again 是重画这一屏 */
export const faultSpot = (again) => {
  const spot = el("div", { "data-key": "fault-spot" }), turn = at.turn;
  lookAll("source_fault").then((got) => { if (still(turn) && got.fault) spot.replaceChildren(card(got.fault, again)); })
    .catch((e) => { if (still(turn)) spot.replaceChildren(p(e.message, { class: "bad" })); });
  return spot;
};
