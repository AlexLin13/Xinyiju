/* 关于新译局：来历、官方下载、这一版的源码、许可全文。版本、地址、署名由后台从 about.json 取，这里一样也不写死。
   打开这一屏、看许可、复制地址都只在本机；外面的网址只有读者自己点了，才由浏览器打开。 */
import { VIEWS, acts, at, button, draw, el, field, go, hint, lazyFold, p, section, still, talk } from "./workbench_base.js";
import { copyOut } from "./workbench_fault.js";

/* 1.0.0 说成 1.0，1.0.1 照写 */
const short = (version) => version.replace(/^(\d+\.\d+)\.0$/, "$1");
const outside = (words, url, key) => el("a", { class: "out", href: url, target: "_blank", rel: "noopener noreferrer", "data-k": key, "aria-label": `${words}，用浏览器打开 ${url}` }, words);

const story = (a) => el("section", { "data-key": "story", class: "story" },
  el("h2", { tabindex: "-1" }, [a.name, a.version && ` v${short(a.version)}`, " · 免费开源"].filter(Boolean).join("")),
  p("新译局最初的灵感，来自一段曾在推特上流传的论文阅读提示词。我们想把这个念头往前推一步，让读者能读完一本外文书，随时翻回原页，亲手改好自己的译本。"),
  p("我们把新译局的源码公开，欢迎你研究它、修改它、把它带到更多语言里。也希望后来的人，能从你的版本里接着做下去。"),
  p(`新译局${a.version && ` v${short(a.version)} `}官方版可免费下载。使用自己的模型服务时，服务商可能另行收费。`),
  a.problem ? p(a.problem, { class: "bad" }) : null);

const sources = (a) => {
  const place = el("input", { type: "text", readonly: true, value: a.official, spellcheck: "false", "data-k": "about-address" });
  return section("sources", "官方下载与源码",
    a.version ? p(`你正在用的是 ${a.version} 版${a.tag ? `，源码标签 ${a.tag}` : ""}。`) : null,
    a.download || a.source ? acts(a.download ? outside("官方免费下载", a.download, "about-download") : null, a.source ? outside("此版本对应源码", a.source, "about-source") : null) : null,
    a.official ? [field("官方仓库地址", place), acts(button("复制地址", () => copyOut(place, "官方仓库地址复制好了。"), { "data-k": "about-copy" }))] : p("这一份程序里没有写官方仓库的地址，所以这里没有下载链接。"),
    a.source ? null : p("这一份程序里没有写对应源码的地址。程序是从别人那里拿到的，可以向他要这一版的源码，许可要求他提供。"),
    a.download || a.source ? hint("只有点了上面的链接，才会用浏览器打开外面的网页。打开这一屏、看许可、复制地址，都不联网。") : null);
};

const licence = (a) => section("licence", "许可",
  a.copyright ? p(`版权 © ${a.copyright}`) : p("这一份程序里没有写版权署名。"),
  p(`${a.name}是自由软件，依 GNU Affero General Public License 第 3 版发布，仅第 3 版（AGPL-3.0-only）。你可以照这份许可使用、研究、修改、再分发，也可以收费。`),
  p(`在法律准许的范围内，${a.name}不附带任何担保。各项条件以许可全文为准。`),
  p("版权人另给了两条附加许可，只放宽：你导出的网页书里带着的样式和脚本，可以随书自由转给别人；和微软的几个组件合用时，不必给出它们的源码。"),
  hint("随程序带的第三方组件，各按自己的许可。下面三份从这台电脑上读，断网也能看。"),
  a.texts.map((t) => lazyFold(`about-${t.id}`, t.name, () => talk(`/about/text?id=${encodeURIComponent(t.id)}`),
    (got) => [got.text ? el("pre", { class: "said fulltext", tabindex: "0", role: "region", "aria-label": got.name }, got.text) : p(got.why, { class: "bad" }), got.text ? hint(`文件是${t.where}。`) : null])));

VIEWS.about = async () => {
  const turn = at.turn, back = section("back", "", acts(button("回书房", () => go("home"), { "data-k": "about-back" })));
  draw(section("loading", "", p("正在取……", { class: "soft" })));
  let shown;
  try {
    const a = await talk("/about");
    shown = [story(a), sources(a), licence(a), back];
  } catch (e) { shown = [section("story", "", el("h2", { tabindex: "-1" }, "关于新译局"), p(e.message, { class: "bad" })), back]; }
  if (!still(turn)) return;
  draw(shown);
  document.querySelector("main h2").focus({ preventScroll: true });  // 读屏从题目念起；离开时焦点怎样回去见 go
};
