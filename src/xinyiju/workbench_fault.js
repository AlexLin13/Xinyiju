/* 选进来的原件没办成：一张留得住的卡，写明停在本机哪一步、没有发送、下一步怎么办，诊断能抄走。
   事实都在后台 intake_fault，换一屏再回来还在；办成了或者读者收起它才没有。 */
import { acts, at, button, el, fold, hint, list, lookAll, p, still, talk, tell } from "./workbench_base.js";

/* box 是一段字，或者一个只读的格子 */
export const copyOut = async (box, done = "诊断抄好了，可以粘到别处。") => {
  try { await navigator.clipboard.writeText(box.value ?? box.textContent); tell(done); return; } catch { /* 浏览器不让写剪贴板的，替读者选中，自己按 Ctrl+C */ }
  if (box.select) { box.focus(); box.select(); } else getSelection().selectAllChildren(box);
  tell("没有抄成，已经替你选中，请按 Ctrl+C。");
};
const card = (x, again) => {
  const told = el("pre", { class: "said", tabindex: "0" }, x.diagnosis), busy = el("div", { "aria-live": "polite" });
  return el("section", { class: "warn", "data-key": "source-fault", "data-code": x.id }, el("h3", {}, "这份原件没有放进来"), p(el("b", {}, x.name)), p(x.words, { class: "bad" }),
    p(`停在：${x.stage}。`), p(x.not_sent), el("h4", {}, "接下来可以"), list(x.advice),
    acts(button("在本机再试一次", async () => {
      busy.replaceChildren(p("正在本机重新排版，页多的要等一会儿……"));
      try { const got = await talk("/do", { action: "retry_source", id: x.id }); tell(got.said, true); } finally { busy.replaceChildren(); again(); }
    }, { class: "go", "data-k": "fault-again" }), button("收起这张卡", async () => { await talk("/do", { action: "drop_source_fault", id: x.id }); again(); }, { class: "quiet", "data-k": "fault-drop" })), busy,
    fold("fault-told", "诊断：要请人帮忙看，把这几行发给他", told, acts(button("抄下诊断", () => copyOut(told), { class: "small", "data-k": "fault-copy" })), hint("里面没有书名、路径、正文和钥匙。")));
};
/* 放在“放进来”那一格上面；没有出过错就是空的。again 是重画这一屏 */
export const faultSpot = (again) => {
  const spot = el("div", { "data-key": "fault-spot" }), turn = at.turn;
  lookAll("source_fault").then((got) => { if (still(turn) && got.fault) spot.replaceChildren(card(got.fault, again)); }).catch((e) => { if (still(turn)) spot.replaceChildren(p(e.message)); });
  return spot;
};
