// 窗口、托盘、通知、退出。网页只显示自己后台的回环页面。
// 依 GNU AGPLv3 第 7 条，和微软 WebView2 组件合用另有附加许可，见 docs/许可/附加许可.txt。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Xinyiju2.Shell
{
    // 数据目录里的“外壳.json”：窗口位置、缩放、说没说过托盘。
    sealed class Settings
    {
        public int left { get; set; }
        public int top { get; set; }
        public int width { get; set; }
        public int height { get; set; }
        public bool maximized { get; set; }
        public double zoom { get; set; }
        public bool toldTray { get; set; }

        public static Settings Load(string file)
        {
            try { return new JavaScriptSerializer().Deserialize<Settings>(File.ReadAllText(file, Encoding.UTF8)) ?? new Settings(); }
            catch { return new Settings(); }
        }

        public void Save(string file)
        {
            try
            {
                string temp = file + ".新";
                File.WriteAllText(temp, new JavaScriptSerializer().Serialize(this), new UTF8Encoding(false));
                if (File.Exists(file)) File.Replace(temp, file, null);
                else File.Move(temp, file);
            }
            catch (Exception e) { Log.Write("外壳.json 没存上：" + e.Message); }
        }
    }

    sealed class Choice
    {
        public string Text;
        public Action Do;
        public Choice(string text, Action act) { Text = text; Do = act; }
    }

    sealed class ShellForm : Form
    {
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);

        [StructLayout(LayoutKind.Sequential)] struct TrayId { public int size; public IntPtr window; public int id; public Guid guid; }
        [StructLayout(LayoutKind.Sequential)] struct Box { public int left, top, right, bottom; }
        [DllImport("shell32.dll")] static extern int Shell_NotifyIconGetRect(ref TrayId id, out Box box);

        readonly Config cfg;
        readonly string pipeName, settingsFile;
        readonly Settings settings;
        readonly Backend backend = new Backend();
        readonly WebView2 web = new WebView2 { Dock = DockStyle.Fill };
        readonly Panel backBar = new Panel { Dock = DockStyle.Top, Visible = false, BackColor = Color.FromArgb(242, 241, 235) };
        readonly Panel notice = new Panel { Dock = DockStyle.Fill, BackColor = Color.FromArgb(250, 248, 242), AutoScroll = true };
        readonly Label words = new Label { AutoSize = true };
        readonly FlowLayoutPanel buttons = new FlowLayoutPanel { AutoSize = true, WrapContents = true };
        readonly NotifyIcon tray = new NotifyIcon();
        readonly ContextMenuStrip menu = new ContextMenuStrip();
        readonly List<ToolStripItem> busyItems = new List<ToolStripItem>();
        readonly System.Windows.Forms.Timer poll = new System.Windows.Forms.Timer { Interval = 3000 };
        readonly Dictionary<string, string> seen = new Dictionary<string, string>();

        bool opening;             // 正在开这个后台的头一页
        string keepMark;          // 退出以前等着页面回的那句暗号
        TaskCompletionSource<bool> kept;
        bool starting, webReady, browserMode, browserOpened, baseline, polling, quitting, exiting;
        int screen;               // 提示页换一回记一次，旧的等待见了就停
        // 通知一条条弹：系统只告诉“点了气泡”，不说是哪一条；几本书挤在一起弹，点了就分不清去哪一本。
        sealed class Notice { public string Name, Title, Text; }
        readonly Queue<Notice> notices = new Queue<Notice>();
        Notice showing;           // 正弹着的那一条
        DateTime shownSince;
        int adrift;               // 收起来以后连着几回看不见托盘图标
        FormWindowState shownAs = FormWindowState.Normal;

        public ShellForm(Config cfg, string pipeName)
        {
            this.cfg = cfg; this.pipeName = pipeName;
            settingsFile = Path.Combine(cfg.DataDir, "外壳.json");
            settings = Settings.Load(settingsFile);
            if (settings.zoom < 0.25 || settings.zoom > 4) settings.zoom = 1;
            Text = cfg.Apart == null ? "新译局" : "新译局（独立环境：" + Cut(Path.GetFileName(cfg.Apart.TrimEnd('\\')), 30) + "）";
            Icon = Picture("window.ico", SystemInformation.IconSize);
            Font = new Font("Microsoft YaHei UI", 10f);
            Place();

            var back = new Button { Text = "← 返回书房", AutoSize = true, FlatStyle = FlatStyle.Flat, ForeColor = Color.FromArgb(156, 65, 38) };
            back.FlatAppearance.BorderSize = 0;
            backBar.Height = Scaled(40);
            back.Location = new Point(Scaled(8), Scaled(4));
            back.Click += delegate { if (webReady) web.CoreWebView2.Navigate(backend.Base + "/"); };
            backBar.Controls.Add(back);

            var box = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false, Location = new Point(Scaled(40), Scaled(60)) };
            words.MaximumSize = new Size(Scaled(620), 0);
            words.Margin = new Padding(0, 0, 0, Scaled(20));
            buttons.MaximumSize = new Size(Scaled(660), 0);
            box.Controls.Add(words); box.Controls.Add(buttons);
            notice.Controls.Add(box);
            Controls.Add(notice); Controls.Add(web); Controls.Add(backBar);
            notice.BringToFront();

            tray.Icon = Picture("tray.ico", SystemInformation.SmallIconSize); tray.Text = Called; tray.Visible = true;
            menu.Items.Add("打开新译局", null, delegate { ShowShell(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("退出", null, delegate { RequestQuit(); });
            tray.ContextMenuStrip = menu;
            tray.MouseDoubleClick += delegate { ShowShell(); };
            tray.BalloonTipClicked += delegate { OpenNotified(); NextNotice(); };
            tray.BalloonTipClosed += delegate { NextNotice(); };
            poll.Tick += delegate { Poll(); };
        }

        // 窗口和托盘各有一份编进来的图标，按屏幕缩放取合尺寸的一张。从 exe 上取只拿得到 32 像素那张，托盘里再缩就看不清。
        static Icon Picture(string name, Size size)
        {
            using (var stream = typeof(ShellForm).Assembly.GetManifestResourceStream(name)) return new Icon(stream, size);
        }

        string Called { get { return cfg.Apart == null ? "新译局" : "新译局（独立环境）"; } }

        int Scaled(int n)
        {
            using (var g = CreateGraphics()) return (int)(n * g.DpiX / 96);
        }

        void Place()
        {
            MinimumSize = new Size(Scaled(720), Scaled(520));
            var saved = new Rectangle(settings.left, settings.top, settings.width, settings.height);
            if (saved.Width >= 480 && saved.Height >= 360)
                foreach (var s in Screen.AllScreens)
                    if (Rectangle.Intersect(s.WorkingArea, saved).Width > 100 && Rectangle.Intersect(s.WorkingArea, saved).Height > 100)
                    {
                        StartPosition = FormStartPosition.Manual;
                        Bounds = saved;
                        if (settings.maximized) WindowState = shownAs = FormWindowState.Maximized;
                        return;
                    }
            var area = Screen.PrimaryScreen.WorkingArea;
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(Math.Min(Scaled(1180), area.Width), Math.Min(Scaled(820), area.Height));
        }

        void SaveSettings()
        {
            var b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            if (b.Width >= 480 && b.Height >= 360)
            {
                settings.left = b.Left; settings.top = b.Top; settings.width = b.Width; settings.height = b.Height;
                settings.maximized = shownAs == FormWindowState.Maximized;
            }
            settings.Save(settingsFile);
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (WindowState != FormWindowState.Minimized) shownAs = WindowState;
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            StartPipe();
            Launch();
        }

        // ---------- 提示页 ----------
        void Say(string text, params Choice[] choices)
        {
            screen++;
            words.Text = text;
            foreach (Control c in new ArrayList(buttons.Controls)) c.Dispose();
            AcceptButton = null;
            foreach (var choice in choices)
            {
                var b = new Button { Text = choice.Text, AutoSize = true, MinimumSize = new Size(Scaled(110), Scaled(34)), Margin = new Padding(0, 0, Scaled(12), Scaled(8)) };
                Action act = choice.Do;
                b.Click += delegate { act(); };
                buttons.Controls.Add(b);
                if (AcceptButton == null) AcceptButton = b;
            }
            notice.Visible = true; notice.BringToFront(); backBar.Visible = false;
            if (AcceptButton != null && Visible) ((Button)AcceptButton).Focus();
            Log.Write("提示页：" + text.Replace("\n", " / "));
        }

        void ShowWeb()
        {
            screen++;
            AcceptButton = null;
            notice.Visible = false;
            web.Focus();
        }

        // 回到平常的样子。
        void Settle()
        {
            if (webReady) ShowWeb();
            else if (browserMode) BrowserPage();
        }

        // ---------- 起后台和网页 ----------
        async void Launch()
        {
            if (starting) return;
            starting = true;
            poll.Stop();
            webReady = false; baseline = false; seen.Clear();
            Say("正在启动…");
            string why = await Task.Factory.StartNew(() => backend.Start(cfg), TaskCreationOptions.LongRunning);
            starting = false;
            if (exiting) return;
            if (why != "")
            {
                Say("新译局没有启动。\n" + why, new Choice("再试一次", Launch), new Choice("退出", RequestQuit));
                return;
            }
            poll.Start();
            Poll();
            OpenWeb();
        }

        // 后台活着，页面却没打开：先让这个后台收尾，再起新的，不留两个。
        async void Relaunch()
        {
            poll.Stop();
            Say("正在重新启动…");
            await Task.Factory.StartNew(() => backend.Close(10000));
            if (!exiting) Launch();
        }

        async void OpenWeb()
        {
            if (!String.IsNullOrEmpty(isolation) && Environment.GetEnvironmentVariable("BONFIRE_BROWSER") == "1")
            {
                browserMode = true;
                OpenInBrowser("");
                return;
            }
            try
            {
                if (string.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString())) throw new InvalidOperationException("没有运行时");
                if (web.CoreWebView2 == null)
                {
                    var options = new CoreWebView2EnvironmentOptions("--disable-background-networking");
                    var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(cfg.DataDir, "WebView2"), options);
                    await web.EnsureCoreWebView2Async(env);
                    Prepare(web.CoreWebView2);
                    web.ZoomFactor = settings.zoom;
                    web.ZoomFactorChanged += delegate { settings.zoom = web.ZoomFactor; };
                }
                opening = true;
                web.CoreWebView2.Navigate(backend.FirstUrl);
                webReady = true;
                if (!quitting) ShowWeb();
            }
            catch (Exception e)
            {
                Log.Write("WebView2 用不了：" + e.GetType().Name + " " + e.Message);
                browserMode = true;
                BrowserPage();
            }
        }

        void BrowserPage()
        {
            string head = browserOpened
                ? "已在浏览器里打开。关闭浏览器页面不影响正在办理的书。"
                    + (TrayHolds() ? "关掉这个窗口，新译局会收进托盘。" : "关掉这个窗口就是退出，还有书在办会先问你。")
                    + (cfg.Apart == null ? "" : "\n用的是系统浏览器，它的历史记录不归这套独立环境管。")
                : "这台电脑缺 Microsoft Edge WebView2 运行时，或者它已损坏，窗口里不能显示工作台。\n安装以后重新打开新译局；现在也可以用浏览器打开，功能相同。";
            Say(head, new Choice(browserOpened ? "再打开一次" : "用浏览器打开", () => OpenInBrowser("")), new Choice("退出", RequestQuit));
        }

        // 隔离启动时绝不把网址交给系统，备用窗口也须用独立数据目录。
        readonly string isolation = Environment.GetEnvironmentVariable("BONFIRE_ROOT");
        readonly List<TrialBrowser> localBrowsers = new List<TrialBrowser>();

        void OpenLocal(string address)
        {
            if (String.IsNullOrEmpty(isolation))
            {
                Process.Start(new ProcessStartInfo(address) { UseShellExecute = true });
                return;
            }
            if (!Ours(address) || address.Contains("\"") || !Path.IsPathRooted(isolation))
                throw new InvalidOperationException("模拟只允许打开本机工作台");
            string edge = null;
            foreach (var folder in new[] {Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.ProgramFiles})
            {
                var candidate = Path.Combine(Environment.GetFolderPath(folder), @"Microsoft\Edge\Application\msedge.exe");
                if (Path.IsPathRooted(candidate) && File.Exists(candidate)) { edge = candidate; break; }
            }
            if (edge == null) throw new FileNotFoundException("未找到可隔离的 Edge");
            string profile = Path.Combine(isolation, "备用浏览器", Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(profile);
            var options = new ProcessStartInfo(edge) {
                UseShellExecute = false,
                Arguments = "--no-first-run --no-default-browser-check --disable-background-mode --disable-background-networking "
                    + "--disable-component-update --disable-domain-reliability --disable-quic --disable-breakpad --disable-features=msEdgeFirstRunExperience "
                    + "--disable-sync --disable-extensions --proxy-server=127.0.0.1:9 --proxy-bypass-list=127.0.0.1 "
                    + "--host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\" --user-data-dir=\"" + profile + "\" --app=\"" + address + "\""
            };
            localBrowsers.Add(new TrialBrowser(edge, options.Arguments));
        }

        async void OpenInBrowser(string fragment)
        {
            string url = backend.FirstUrl;
            if (browserOpened)
            {
                var told = await backend.AskAsync("/shell/ticket", new Dictionary<string, object>(), 5000);
                url = told != null && told.ContainsKey("url") ? (string)told["url"] : backend.Base + "/";
            }
            try
            {
                OpenLocal(url + fragment);
                browserOpened = true;
                if (!quitting) BrowserPage();
            }
            catch (Exception e) { Log.Write("浏览器没打开：" + e.Message); Say(String.IsNullOrEmpty(isolation) ? "浏览器没有打开成。" : "独立浏览器不可用，未调用系统浏览器。请检查 Edge 或改用打开模拟。", new Choice("再试一次", () => OpenInBrowser(fragment)), new Choice("退出", RequestQuit)); }
        }

        bool Ours(string address)
        {
            Uri u;
            return backend.Ready && Uri.TryCreate(address, UriKind.Absolute, out u) && u.Scheme == "http" && u.Host == "127.0.0.1"
                && u.Port == backend.Port && u.UserInfo == "";
        }

        void Prepare(CoreWebView2 core)
        {
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.Settings.IsReputationCheckingRequired = false;  // 不向外发网址
            core.WebMessageReceived += delegate(object s, CoreWebView2WebMessageReceivedEventArgs e)
            {
                string said;
                try { said = e.TryGetWebMessageAsString(); }
                catch (ArgumentException) { return; }  // 不是一句字
                if (kept != null && said == keepMark && Ours(e.Source)) kept.TrySetResult(true);
            };
            core.PermissionRequested += delegate(object s, CoreWebView2PermissionRequestedEventArgs e) { e.State = CoreWebView2PermissionState.Deny; };
            // 光拦“开始导航”不够：实测请求仍会先发出去一次。所以自己后台以外的网页请求在这里直接顶回，一个字节也不出门。
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += delegate(object s, CoreWebView2WebResourceRequestedEventArgs e)
            {
                string address = e.Request.Uri;
                if (!Ours(address) && !address.StartsWith("data:") && !address.StartsWith("blob:") && !address.StartsWith("about:"))
                    e.Response = core.Environment.CreateWebResourceResponse(null, 403, "Blocked", "");
            };
            core.NavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
            {
                if (Ours(e.Uri) || e.Uri == "about:blank") return;
                e.Cancel = true;
                Leave(e.Uri);
            };
            core.FrameNavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
            {
                if (!Ours(e.Uri) && e.Uri != "about:blank") e.Cancel = true;
            };
            core.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
                if (Ours(e.Uri)) core.Navigate(e.Uri);
                else Leave(e.Uri);
            };
            core.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
            {
                Uri u;
                if (opening)
                {
                    opening = false;
                    if (!e.IsSuccess && !exiting && !quitting)
                    {
                        webReady = false;
                        Log.Write("头一页没打开：" + e.WebErrorStatus + "，端口 " + backend.Port);
                        Say("工作台的页面没有打开。书和费用记录都没有改动，也没有继续办理任何一本。\n请点“再试一次”，会换一个端口重新启动；仍然不行的，退出以后重启电脑再开。",
                            new Choice("再试一次", Relaunch), new Choice("退出", RequestQuit));
                        return;
                    }
                }
                if (!Uri.TryCreate(core.Source, UriKind.Absolute, out u)) return;
                Log.Write("页面已打开 " + u.AbsolutePath);
                // 工作台和阅读页自己带返回；别的同源页（比如单看一张原页图）给一条返回。
                backBar.Visible = !notice.Visible && u.AbsolutePath != "/" && !u.AbsolutePath.StartsWith("/read");
            };
            core.ProcessFailed += delegate
            {
                if (!exiting) Say("显示页面的部件出了问题。办书不受影响。", new Choice("重新载入", () => { web.CoreWebView2.Reload(); ShowWeb(); }), new Choice("退出", RequestQuit));
            };
        }

        // 外面的链接：网页地址问一句交给系统浏览器，别的一律不开。
        void Leave(string address)
        {
            Uri u;
            if (!Uri.TryCreate(address, UriKind.Absolute, out u) || (u.Scheme != "http" && u.Scheme != "https"))
            {
                Log.Write("拦下一个打不开的地址，协议 " + (u == null ? "?" : u.Scheme));
                return;
            }
            BeginInvoke(new Action(() =>
            {
                if (!String.IsNullOrEmpty(isolation))
                {
                    Log.Write("隔离工作台不打开外链");
                    Popup.Show(this, "模拟运行已拦下外部网址，未交给系统浏览器。\n" + u.Host, "新译局", MessageBoxButtons.OKCancel, MessageBoxIcon.Information);
                    return;
                }
                if (Popup.Show(this, "要用系统浏览器打开这个网址吗？\n" + u.Host, "新译局", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
                try { Process.Start(new ProcessStartInfo(u.AbsoluteUri) { UseShellExecute = true }); }
                catch (Exception e) { Log.Write("外链没打开：" + e.Message); }
            }));
        }

        // ---------- 盯着办书：托盘和通知 ----------
        static string Text_(Dictionary<string, object> d, string key)
        {
            object v;
            return d.TryGetValue(key, out v) && v != null ? Convert.ToString(v) : "";
        }

        static List<Dictionary<string, object>> Books(Dictionary<string, object> told)
        {
            var list = new List<Dictionary<string, object>>();
            object v;
            if (told != null && told.TryGetValue("books", out v))
                foreach (object o in (IEnumerable)v) list.Add((Dictionary<string, object>)o);
            return list;
        }

        async void Poll()
        {
            if (showing != null && (DateTime.Now - shownSince).TotalSeconds > 15) NextNotice();  // 没等到“关了”的，也不许把后面的堵住
            StayInReach();
            if (polling || exiting || starting || !backend.Ready) return;
            if (backend.Gone)
            {
                poll.Stop();
                webReady = false;
                backend.Close(0);
                ShowShell();
                Say("新译局的后台已停止。正在办理的书会继续，费用记录和书稿都已保存。", new Choice("再试一次", Launch), new Choice("退出", RequestQuit));
                return;
            }
            polling = true;
            var told = await backend.AskAsync("/shell/status", null, 20000);
            polling = false;
            if (told == null || exiting) return;
            var books = Books(told);
            var working = new List<string>();
            foreach (var book in books)
            {
                string name = Text_(book, "name"), kind = Text_(book, "kind"), title = Text_(book, "title");
                if (kind == "working")
                {
                    int out_;
                    int.TryParse(Text_(book, "in_flight"), out out_);
                    working.Add(Cut(title, 30) + (out_ > 0 ? " 在途 " + out_ + " 项" : ""));
                }
                string now = kind + "|" + Text_(book, "version"), before;
                bool known = seen.TryGetValue(name, out before);
                seen[name] = now;
                // 开着的时候就有的状态不补弹；本次新见的书，只有这次办过它才说。
                if (!baseline || (known ? before == now : Text_(book, "jobs") == "0")) continue;
                if (kind == "done") Tell(name, Cut(title, 40) + " 办完了", "点这里打开这本书。");
                else if (kind == "your_turn") Tell(name, Cut(title, 40) + " 等你决定", "点这里打开这本书。");
                else if (kind == "halted" && Text_(book, "by_user") != "True") Tell(name, Cut(title, 40) + " 停下了", Cut(Text_(book, "state"), 120));
            }
            baseline = true;
            ShowBusy(working);
        }

        static string Cut(string s, int n) { return s.Length <= n ? s : s.Substring(0, n - 1) + "…"; }

        void Tell(string name, string title, string text)
        {
            notices.Enqueue(new Notice { Name = name, Title = title, Text = text == "" ? "点这里看。" : text });
            if (showing == null) NextNotice();
        }

        void NextNotice()
        {
            showing = notices.Count > 0 ? notices.Dequeue() : null;
            if (showing == null || exiting) return;
            shownSince = DateTime.Now;
            Log.Write("通知 " + showing.Title);
            if (String.IsNullOrEmpty(isolation) || TrayHolds())  // 测试用的后台桌面没有托盘，不去惊动系统的通知声
                tray.ShowBalloonTip(8000, showing.Title, showing.Text, ToolTipIcon.Info);
        }

        void OpenNotified()
        {
            ShowShell();
            if (showing == null || showing.Name == null || quitting || !backend.Ready) return;
            string fragment = "#/book/" + Uri.EscapeDataString(showing.Name);
            Log.Write("通知点开 " + showing.Name);
            if (webReady) { ShowWeb(); web.CoreWebView2.Navigate(backend.Base + "/" + fragment); }
            else if (browserMode) OpenInBrowser(fragment);
        }

        // 托盘真的接住图标没有：问系统这个图标在哪里。没有任务栏、图标没加上的都答不出。
        bool TrayHolds()
        {
            try
            {
                var hidden = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic;
                var window = (NativeWindow)typeof(NotifyIcon).GetField("window", hidden).GetValue(tray);
                var id = new TrayId { window = window.Handle, id = (int)typeof(NotifyIcon).GetField("id", hidden).GetValue(tray) };
                id.size = Marshal.SizeOf(typeof(TrayId));
                Box box;
                return tray.Visible && window.Handle != IntPtr.Zero && Shell_NotifyIconGetRect(ref id, out box) == 0;
            }
            catch (Exception e) { Log.Write("问不出托盘：" + e.Message); return false; }
        }

        // 收起来以后托盘没了（任务栏重启一类）：连着两回都不见，把窗口放回来，不留一个找不着的程序。
        void StayInReach()
        {
            adrift = Visible || exiting || TrayHolds() ? 0 : adrift + 1;
            if (adrift < 2) return;
            Log.Write("托盘不见了，窗口放回来");
            ShowShell();
        }

        void ShowBusy(List<string> working)
        {
            foreach (var item in busyItems) { menu.Items.Remove(item); item.Dispose(); }
            busyItems.Clear();
            var lines = new List<string>();
            for (int i = 0; i < working.Count && i < 5; i++) lines.Add("正在办：" + working[i].Replace("&", "&&"));
            if (working.Count > 5) lines.Add("还有 " + (working.Count - 5) + " 本在办");
            foreach (var line in lines)
            {
                var item = new ToolStripMenuItem(line) { Enabled = false };
                menu.Items.Insert(1 + busyItems.Count, item);
                busyItems.Add(item);
            }
            tray.Text = working.Count > 0 ? Called + "：" + working.Count + " 本在办" : Called;
        }

        // ---------- 关窗与退出 ----------
        void ShowShell()
        {
            Show();
            if (WindowState == FormWindowState.Minimized) WindowState = shownAs;
            TopMost = true; TopMost = false;
            Activate();
            SetForegroundWindow(Handle);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (!exiting)
            {
                e.Cancel = true;
                SaveSettings();
                if (!TrayHolds())
                {
                    Log.Write("托盘没有接住，关窗当成退出来问");
                    RequestQuit();
                    return;
                }
                Hide();
                Log.Write("关窗，收进托盘");
                if (!settings.toldTray)
                {
                    settings.toldTray = true;
                    SaveSettings();
                    Tell(null, "新译局收进了托盘", "正在办理的书会继续，电脑睡眠时会中断。要退出，请在托盘图标上点右键。");
                }
                return;
            }
            SaveSettings();
            tray.Visible = false;
            tray.Dispose();
            foreach (var browser in localBrowsers) browser.Dispose();
            base.OnFormClosing(e);
        }

        // 关机、注销：走“马上退出”那条。只在系统说定了要结束时才动手；
        // 只是问一问（别的程序可能拦下关机）就答应着，什么都不做，免得关机取消以后剩个空壳。
        protected override void WndProc(ref Message m)
        {
            const int QueryEndSession = 0x11, EndSession = 0x16;
            if (m.Msg == QueryEndSession) { m.Result = (IntPtr)1; return; }
            if (m.Msg == EndSession)
            {
                if (m.WParam != IntPtr.Zero && !exiting)
                {
                    exiting = true;
                    poll.Stop();
                    Log.Write("系统要关机或注销");
                    if (backend.Ready)
                    {
                        backend.Ask("/shell/stop", new Dictionary<string, object>(), 4000);  // 先停发，花钱的事在前
                        var keeping = KeepDraft();
                        for (var end = DateTime.Now.AddMilliseconds(KeepMs); !keeping.IsCompleted && DateTime.Now < end; Thread.Sleep(10))
                            Application.DoEvents();  // 页面的回话要有人收
                        backend.Close(2000);
                    }
                    Close();
                }
                m.Result = IntPtr.Zero;
                return;
            }
            base.WndProc(ref m);
        }

        const string Unsure = "尚未确认停止，后台可能仍在办。";
        const int ConfirmSeconds = 15;  // 叫停以后至多等这么久，过了就照实说没有确认

        static string Lines(List<Dictionary<string, object>> books)
        {
            var sb = new StringBuilder();
            for (int i = 0; i < books.Count && i < 8; i++)
                sb.Append(Cut(Text_(books[i], "title"), 40)).Append("　在途 ").Append(Text_(books[i], "in_flight")).Append(" 项")
                  .Append(Text_(books[i], "halted") == "True" ? "　已停止发送" : "").Append("\n");
            if (books.Count > 8) sb.Append("等共 ").Append(books.Count).Append(" 本\n");
            return sb.ToString();
        }

        static bool AllHalted(List<Dictionary<string, object>> books)
        {
            foreach (var book in books) if (Text_(book, "halted") != "True") return false;
            return true;
        }

        async void RequestQuit()
        {
            if (exiting) return;
            if (quitting) { ShowShell(); return; }
            quitting = true;
            if (!backend.Ready || backend.Gone) { Exit(); return; }
            var told = await backend.AskAsync("/shell/busy", null, 20000);
            if (exiting) return;
            if (told == null) { NotSure("问不到后台手上在办什么。", null); return; }
            var books = Books(told);
            if (books.Count == 0) { Exit(); return; }
            ShowShell();
            Say("还有书正在办理：\n\n" + Lines(books) + "\n停止以后不再开始新的请求。在途的请求不能撤回，可能仍会上传、返回并计费。",
                new Choice("停止发送，等在途的返回后再退出", () => StopThen(true)),
                new Choice("停止发送，马上退出", () => StopThen(false)),
                new Choice("不退了", Stay));
        }

        void Stay() { quitting = false; Log.Write("不退了"); Settle(); }

        // 没有收到确认：照实说，不说“已停”，也不强杀。只关新译局的，办书的进程不归它杀，自己办到停下来为止。
        void NotSure(string why, List<Dictionary<string, object>> books)
        {
            ShowShell();
            Say(why + Unsure + (books == null ? "" : "\n\n" + Lines(books)),
                new Choice("再查一次", () => { quitting = false; RequestQuit(); }),
                new Choice("返回工作台", Stay),
                new Choice("只关掉新译局，不等它回话", Exit));
        }

        // 先停发；书里真记下停了才说“已停”。wait：再等在外的都收回来；不等的，在外的由办书的进程自己收完记账。
        async void StopThen(bool wait)
        {
            Say("正在停止发送，还没有得到确认…");
            int mine = screen;
            DateTime heard = DateTime.Now;
            await backend.AskAsync("/shell/stop", new Dictionary<string, object>(), ConfirmSeconds * 1000);
            string last = null;
            while (mine == screen && !exiting)
            {
                var told = await backend.AskAsync("/shell/busy", null, 5000);
                if (mine != screen || exiting) return;
                if (backend.Gone) { Exit(); return; }  // 后台没了，它起的办书进程照样各自收尾
                var books = Books(told);
                bool halted = told != null && AllHalted(books);
                if (halted && (books.Count == 0 || !wait)) { Log.Write("已确认停发"); Exit(); return; }
                if (halted) heard = DateTime.Now;
                else if ((DateTime.Now - heard).TotalSeconds > ConfirmSeconds)
                {
                    if (told == null) NotSure("停止发送以后，后台没有回话。", null);
                    else NotSure("停止发送以后，下面这些书还没有都停下来。", books);
                    return;
                }
                string text = "已停止发送，不再开始新的请求。正在等待在途的请求返回：\n\n" + Lines(books);
                if (halted && text != last)
                {
                    last = text;
                    Say(text, new Choice("马上退出", () => StopThen(false)), new Choice("不等了，回到工作台", Stay));
                    mine = screen;
                }
                await Task.Delay(500);
            }
        }

        const int KeepMs = 3000;

        // 收后台以前，请页面把刚改的那一格草稿存好，存完回一声就走。页面不在、不回话的不等过三秒，绝不卡住退出。
        async Task KeepDraft()
        {
            if (!webReady || backend.Gone || web.CoreWebView2 == null || !Ours(web.CoreWebView2.Source)) return;
            keepMark = "kept-" + Guid.NewGuid().ToString("N");
            kept = new TaskCompletionSource<bool>();
            try
            {
                var asked = web.CoreWebView2.ExecuteScriptAsync("Promise.resolve().then(() => window.keepDraft && window.keepDraft()).catch(() => 0)"
                    + ".then(() => window.chrome.webview.postMessage(\"" + keepMark + "\"))");
                bool said = await Task.WhenAny(kept.Task, Task.Delay(KeepMs)) == kept.Task;
                Log.Write(said ? "退出以前：页面说草稿存过了" : "退出以前：页面没有回话，不再等");
            }
            catch (Exception e) { Log.Write("退出以前没叫成页面：" + e.Message); }
            kept = null;
        }

        async void Exit()
        {
            if (exiting) return;
            exiting = true;
            poll.Stop();
            Say("正在退出…");
            await KeepDraft();
            await Task.Factory.StartNew(() => backend.Close(10000));
            Close();
        }

        // ---------- 单实例的管道 ----------
        void StartPipe()
        {
            var t = new Thread(() =>
            {
                while (true)
                {
                    try
                    {
                        using (var pipe = new NamedPipeServerStream(pipeName, PipeDirection.InOut, 1))
                        {
                            pipe.WaitForConnection();
                            byte[] pid = Encoding.ASCII.GetBytes(Process.GetCurrentProcess().Id + "\n");
                            pipe.Write(pid, 0, pid.Length);
                            pipe.Flush();
                            string command = (new StreamReader(pipe, new UTF8Encoding(false)).ReadLine() ?? "").Trim();
                            if (command == "show") BeginInvoke(new Action(ShowShell));
                            else if (command == "quit") BeginInvoke(new Action(RequestQuit));  // 与托盘“退出”同一段
                        }
                    }
                    catch (Exception e) { Log.Write("管道：" + e.Message); Thread.Sleep(500); }
                }
            });
            t.IsBackground = true;
            t.Start();
        }
    }
}
