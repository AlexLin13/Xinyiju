// 依 GNU AGPLv3 第 7 条，和微软 WebView2 组件合用另有附加许可，见 docs/许可/附加许可.txt。
// 排版.exe：把本地 HTML 印成 PDF（离屏 WebView2），把图片各帧解成无损 PNG（系统自带的 WIC）。
// 只认两条命令：打印 <作业.json>、解图 <作业.json>。C# 5，系统自带的 csc 就能编。
// 出错往标准错误写两行：“ERR 代号 细节”“AT 阶段|错误码|运行时版本”，中文话由 intake.py 说。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Web.WebView2.Core;

static class Typeset
{
    const string Origin = "https://book.invalid/";   // .invalid 永远解析不出地址：漏网的请求也出不了门
    static int exitCode = 0;
    static string stage = "启动", runtime = "";      // 停在哪一步：错误卡和诊断都照它说

    sealed class Stop : Exception
    {
        public readonly string Code;
        public Stop(string code, string detail) : base(detail) { Code = code; }
    }

    [STAThread]
    static int Main(string[] args)
    {
        try
        {
            if (args.Length != 2) throw new Stop("args", "用法：打印|解图 作业.json");
            var json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
            var job = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(args[1], Encoding.UTF8));
            if (args[0] == "解图") Decode(job, json);
            else if (args[0] == "打印") Print(job);
            else throw new Stop("args", args[0]);
        }
        catch (Exception error) { Report(error); }
        return exitCode;
    }

    static void Report(Exception error)
    {
        var stop = error as Stop;
        var code = stop != null ? stop.Code : "fail";
        var detail = stop != null ? stop.Message : error.GetType().Name + " " + error.Message;
        var bytes = Encoding.UTF8.GetBytes("ERR " + code + " " + detail.Replace('\r', ' ').Replace('\n', ' ') + "\n"
            + "AT " + stage + "|" + (stop != null ? "" : "0x" + error.HResult.ToString("X8")) + "|" + runtime + "\n");
        using (var err = Console.OpenStandardError()) err.Write(bytes, 0, bytes.Length);
        exitCode = 1;
    }

    // ---------- 解图 ----------

    // 作业：{"input":图,"outdir":夹,"max_pixels":上限}
    // 交回：outdir/帧号.png（8 位灰或 RGB，透明处铺白）和 outdir/解图.json。方向不在这里转，由 Python 在页面上摆正。
    static void Decode(Dictionary<string, object> job, JavaScriptSerializer json)
    {
        stage = "解图";
        var input = (string)job["input"];
        var outdir = (string)job["outdir"];
        var limit = Convert.ToInt64(job["max_pixels"]);
        var result = new List<object>();
        using (var stream = File.OpenRead(input))
        {
            BitmapDecoder decoder;
            try { decoder = BitmapDecoder.Create(stream, BitmapCreateOptions.PreservePixelFormat | BitmapCreateOptions.DelayCreation, BitmapCacheOption.None); }
            catch (NotSupportedException e) { throw new Stop("nocodec", e.Message); }
            catch (Exception e) { throw new Stop("decode", e.Message); }
            for (var index = 0; index < decoder.Frames.Count; index++)
            {
                try
                {
                    var frame = decoder.Frames[index];
                    if ((long)frame.PixelWidth * frame.PixelHeight > limit) throw new Stop("huge", frame.PixelWidth + "x" + frame.PixelHeight);
                    var name = frame.Format.ToString();
                    if (name.StartsWith("Cmyk")) throw new Stop("cmyk", name);
                    var gray = name.StartsWith("Gray") || name == "BlackWhite";
                    var page = Flatten(frame, gray);
                    var encoder = new PngBitmapEncoder { Interlace = PngInterlaceOption.Off };
                    encoder.Frames.Add(BitmapFrame.Create(page));
                    var path = Path.Combine(outdir, index.ToString(CultureInfo.InvariantCulture) + ".png");
                    using (var target = File.Create(path)) encoder.Save(target);
                    result.Add(new Dictionary<string, object> {
                        { "frame", index }, { "file", Path.GetFileName(path) },
                        { "width", page.PixelWidth }, { "height", page.PixelHeight },
                        { "dpi_x", frame.DpiX }, { "dpi_y", frame.DpiY } });
                }
                catch (Stop) { throw; }
                catch (Exception e) { throw new Stop("decode", e.Message); }
            }
        }
        File.WriteAllText(Path.Combine(outdir, "解图.json"), json.Serialize(result), new UTF8Encoding(false));
    }

    static BitmapSource Flatten(BitmapSource frame, bool gray)
    {
        var source = new FormatConvertedBitmap(frame, PixelFormats.Bgra32, null, 0);
        int width = source.PixelWidth, height = source.PixelHeight;
        var pixels = new byte[width * height * 4];
        source.CopyPixels(pixels, width * 4, 0);
        var channels = gray ? 1 : 3;
        var flat = new byte[width * height * channels];
        for (int i = 0, at = 0; i < pixels.Length; i += 4)
        {
            int alpha = pixels[i + 3], white = 255 * (255 - alpha) + 127;
            // 灰图三色相等，取一路即可；彩图按 RGB 顺序排
            if (gray) flat[at++] = (byte)((pixels[i] * alpha + white) / 255);
            else
            {
                flat[at++] = (byte)((pixels[i + 2] * alpha + white) / 255);
                flat[at++] = (byte)((pixels[i + 1] * alpha + white) / 255);
                flat[at++] = (byte)((pixels[i] * alpha + white) / 255);
            }
        }
        return BitmapSource.Create(width, height, 96, 96, gray ? PixelFormats.Gray8 : PixelFormats.Rgb24, null, flat, width * channels);
    }

    // ---------- 打印 ----------

    // 作业：{"root":可读的夹,"profile":浏览器用户数据夹,"width":纸宽英寸,"height":纸高,"margin":边距,
    //        "items":[{"page":相对 root 的 xhtml,"out":输出 PDF 全路径}]}
    static void Print(Dictionary<string, object> job)
    {
        var context = new WindowsFormsSynchronizationContext();
        SynchronizationContext.SetSynchronizationContext(context);
        context.Post(async delegate
        {
            try { await PrintAll(job); }
            catch (Exception error) { Report(error); }
            finally { Application.ExitThread(); }
        }, null);
        Application.Run();
    }

    static async Task PrintAll(Dictionary<string, object> job)
    {
        var root = Path.GetFullPath((string)job["root"]).TrimEnd('\\') + "\\";
        var profile = (string)job["profile"];
        stage = "找网页组件";
        try { runtime = CoreWebView2Environment.GetAvailableBrowserVersionString(); }
        catch (Exception e) { throw new Stop("noruntime", e.Message); }
        // 除了本进程亲手递给它的文件，什么都不让出门：一律代理到不存在的口子（回环也算），域名一律解析失败
        var options = new CoreWebView2EnvironmentOptions(
            "--proxy-server=127.0.0.1:9 --proxy-bypass-list=<-loopback> --host-resolver-rules=\"MAP * ~NOTFOUND\" " +
            "--hide-scrollbars --disable-background-networking --disable-component-update --disable-sync --no-pings " +
            "--disable-domain-reliability --disable-features=msSmartScreenProtection,OptimizationHints,AutofillServerCommunication");
        // 机器上给 WebView2 统一指定了数据目录的，环境变量会盖过上面传的 profile：外壳开着就占着那个夹，
        // 两边开法不同，一起就报 0x8007139F。排版只用自己那一次的夹和自己那几条断网开关，不听外面的
        foreach (var name in new[] { "WEBVIEW2_USER_DATA_FOLDER", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" }) Environment.SetEnvironmentVariable(name, null);
        stage = "起网页组件";
        var environment = await CoreWebView2Environment.CreateAsync(null, profile, options);
        stage = "开排版页";
        var controller = await environment.CreateCoreWebView2ControllerAsync(new IntPtr(-3));   // 只收消息的窗口：不上屏
        var closed = new TaskCompletionSource<bool>();
        environment.BrowserProcessExited += delegate { closed.TrySetResult(true); };
        Exception failed = null;
        try
        {
            stage = "设排版页";
            var view = controller.CoreWebView2;
            double width = Convert.ToDouble(job["width"]), height = Convert.ToDouble(job["height"]), margin = Convert.ToDouble(job["margin"]);
            controller.Bounds = new System.Drawing.Rectangle(0, 0, (int)((width - 2 * margin) * 96), (int)((height - 2 * margin) * 96));
            view.Settings.IsScriptEnabled = false;          // 书里的脚本一概不跑
            view.Settings.AreDefaultScriptDialogsEnabled = false;
            view.Settings.IsWebMessageEnabled = false;
            view.Settings.IsReputationCheckingRequired = false;
            var missing = new List<string>();
            view.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            view.WebResourceRequested += delegate(object s, CoreWebView2WebResourceRequestedEventArgs e)
            {
                var uri = e.Request.Uri;
                if (uri.StartsWith("data:", StringComparison.OrdinalIgnoreCase)) return;
                e.Response = Serve(environment, root, uri, missing);
            };
            view.NavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
            {
                if (!e.Uri.StartsWith(Origin, StringComparison.Ordinal)) e.Cancel = true;
            };
            view.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e) { e.Handled = true; };

            var settings = environment.CreatePrintSettings();
            settings.PageWidth = width;
            settings.PageHeight = height;
            settings.MarginTop = settings.MarginBottom = settings.MarginLeft = settings.MarginRight = margin;
            settings.ShouldPrintBackgrounds = true;
            settings.ShouldPrintHeaderAndFooter = false;

            var turn = 0;
            foreach (Dictionary<string, object> item in (IEnumerable)job["items"])
            {
                turn++;
                stage = "载入第 " + turn + " 份";
                var page = (string)item["page"];
                var loaded = new TaskCompletionSource<bool>();
                EventHandler<CoreWebView2NavigationCompletedEventArgs> done = delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
                {
                    if (e.IsSuccess) loaded.TrySetResult(true);
                    else loaded.TrySetException(new Stop("load", page + " " + e.WebErrorStatus));
                };
                view.NavigationCompleted += done;
                var parts = page.Split('/');
                for (var i = 0; i < parts.Length; i++) parts[i] = Uri.EscapeDataString(parts[i]);
                view.Navigate(Origin + string.Join("/", parts));
                await loaded.Task;
                view.NavigationCompleted -= done;
                stage = "量第 " + turn + " 份的版面";
                // 宿主自己问一句（书里的脚本仍是关着的）：字体到齐没有，哪张图没出来
                var broken = await view.ExecuteScriptAsync(
                    "(function(){document.fonts&&document.fonts.status;var bad=[];" +
                    "for(var i=0;i<document.images.length;i++){var m=document.images[i];if(!m.complete||!m.naturalWidth)bad.push(m.getAttribute('src')||'?');}" +
                    "return bad.join('\\n');})()");
                var names = new JavaScriptSerializer().Deserialize<string>(broken);
                if (!string.IsNullOrEmpty(names)) throw new Stop("image", page + " " + names.Replace("\n", " "));
                // 比纸宽的部分印出来就没了：宁可整本不收，也不交半行字
                // 往左伸出去的不算进 scrollWidth，要逐段量字和图：露一半在纸内的就是被切了（整个挪到纸外的，在哪个阅读器里都看不见，不管它）
                if (await view.ExecuteScriptAsync(
                    "(function(){var d=document.documentElement;if(d.scrollWidth>d.clientWidth+2)return true;" +
                    "function cut(list){for(var i=0;i<list.length;i++)if(list[i].left<-2&&list[i].right>2)return true;return false;}" +
                    "var walk=document.createTreeWalker(d,NodeFilter.SHOW_TEXT),n,r=document.createRange();" +
                    "while(n=walk.nextNode()){if(!n.data.trim())continue;r.selectNodeContents(n);if(cut(r.getClientRects()))return true;}" +
                    "var m=document.querySelectorAll('img,svg');for(var i=0;i<m.length;i++)if(cut(m[i].getClientRects()))return true;" +
                    "return false;})()") == "true")
                    throw new Stop("wide", page);
                stage = "印第 " + turn + " 份";
                if (!await view.PrintToPdfAsync((string)item["out"], settings)) throw new Stop("print", page);
            }
            if (missing.Count > 0) File.WriteAllLines((string)job["missing"], missing.ToArray(), new UTF8Encoding(false));
        }
        catch (Exception error) { failed = error; }
        {
            controller.Close();
            await Task.WhenAny(closed.Task, Task.Delay(10000));   // 等浏览器进程走了，用户数据夹才删得掉
            for (var i = 0; i < 20; i++)
            {
                try { if (Directory.Exists(profile)) Directory.Delete(profile, true); break; }
                catch (Exception) { Thread.Sleep(100); }
            }
        }
        if (failed != null) System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(failed).Throw();
    }

    static CoreWebView2WebResourceResponse Serve(CoreWebView2Environment environment, string root, string uri, List<string> missing)
    {
        if (uri.StartsWith(Origin, StringComparison.Ordinal))
        {
            var relative = uri.Substring(Origin.Length).Split('?', '#')[0];
            var path = Path.GetFullPath(root + Uri.UnescapeDataString(relative).Replace('/', '\\'));
            if (path.StartsWith(root, StringComparison.OrdinalIgnoreCase) && File.Exists(path))
                return environment.CreateWebResourceResponse(new MemoryStream(File.ReadAllBytes(path)), 200, "OK",
                    "Content-Type: " + TypeOf(path) + "\r\nContent-Security-Policy: default-src " + Origin + " data:; " +
                    "script-src 'none'; style-src " + Origin + " data: 'unsafe-inline'");
            if (relative != "favicon.ico") missing.Add(relative);
            return environment.CreateWebResourceResponse(null, 404, "Not Found", "");
        }
        missing.Add("外部 " + uri);
        return environment.CreateWebResourceResponse(null, 403, "Blocked", "");
    }

    static string TypeOf(string path)
    {
        switch (Path.GetExtension(path).ToLowerInvariant())
        {
            case ".xhtml": case ".xht": return "application/xhtml+xml; charset=utf-8";
            case ".html": case ".htm": return "text/html; charset=utf-8";
            case ".css": return "text/css; charset=utf-8";
            case ".svg": return "image/svg+xml";
            case ".png": return "image/png";
            case ".jpg": case ".jpeg": return "image/jpeg";
            case ".gif": return "image/gif";
            case ".webp": return "image/webp";
            case ".bmp": return "image/bmp";
            case ".ttf": return "font/ttf";
            case ".otf": return "font/otf";
            case ".woff": return "font/woff";
            case ".woff2": return "font/woff2";
            default: return "application/octet-stream";
        }
    }
}
