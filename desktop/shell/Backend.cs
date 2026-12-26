// 起自己的后台、读它那一行 JSON、带标头问它话。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Xinyiju2.Shell
{
    sealed class Backend
    {
        public const int StartSeconds = 30;
        Process process;
        string key;
        public string Base;      // http://127.0.0.1:端口
        public string FirstUrl;  // 带一次性钥匙的网址
        public int Port;

        public bool Ready { get { return Base != null; } }
        public bool Gone { get { return process == null || process.HasExited; } }

        // 交回空字是起来了；否则是说给读者的一句话。
        public string Start(Config cfg)
        {
            Base = null; FirstUrl = null;
            var args = new List<string>(cfg.Args);
            args.Add("工作台");
            if (cfg.Shelf != null) { args.Add("--书架"); args.Add(cfg.Shelf); }
            args.Add("--桌面");
            var line = new StringBuilder();
            foreach (string a in args) line.Append(Quote(a)).Append(' ');
            var info = new ProcessStartInfo(cfg.Python, line.ToString())
            {
                WorkingDirectory = cfg.WorkDir, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
            };
            var env = info.EnvironmentVariables;
            env.Remove("PYTHONHOME");
            env.Remove("PYTHONPATH");
            env["PYTHONIOENCODING"] = "utf-8";
            env["PYTHONNOUSERSITE"] = "1";          // 只用程序夹里带的库
            env["PYTHONDONTWRITEBYTECODE"] = "1";   // 不往程序夹里添东西
            env["XINYIJU_HOME"] = cfg.DataDir;

            var told = new TaskCompletionSource<string>();
            var said = new StringBuilder();
            try { process = Process.Start(info); }
            catch (Exception e) { Log.Write("后台起不来：" + e.Message); return "程序夹里带的运行环境起不来。请把整个程序夹完整地拷过来再试。"; }
            Process mine = process;
            Log.Write("后台已起 pid=" + mine.Id);
            DataReceivedEventHandler heard = delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data == null) { if (s == mine) told.TrySetResult(null); return; }
                if (e.Data.StartsWith("{") && e.Data.Contains("shell_key")) { told.TrySetResult(e.Data); return; }  // 这一行带钥匙，不记
                lock (said) { if (said.Length < 2000) said.AppendLine(e.Data); }
                Log.Write("后台：" + e.Data);
            };
            mine.OutputDataReceived += heard;
            mine.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) { lock (said) { if (said.Length < 2000) said.AppendLine(e.Data); } Log.Write("后台出错：" + e.Data); } };
            mine.BeginOutputReadLine();
            mine.BeginErrorReadLine();

            if (!told.Task.Wait(StartSeconds * 1000))
            {
                // 还没报到的后台手里不会有书，结束它不丢东西。
                try { mine.Kill(); } catch { }
                return "等了 " + StartSeconds + " 秒，后台还没有起来。";
            }
            if (told.Task.Result == null)
            {
                lock (said)
                {
                    // 只转给读者看后台自己说的中文话；别的（英文报错、路径）记在日志里
                    string own = "";
                    foreach (string one in said.ToString().Split('\n'))
                        if (one.Length > 0 && one[0] >= '\u4e00' && one[0] <= '\u9fff') own = one.Trim();
                    return "后台中途停了。" + (own != "" ? "\n它说：" + own : "详情记在数据目录的“外壳.log”里。");
                }
            }
            try
            {
                var json = Parse(told.Task.Result);
                FirstUrl = (string)json["url"];
                key = (string)json["shell_key"];
                var uri = new Uri(FirstUrl);
                if (uri.Scheme != "http" || uri.Host != "127.0.0.1") throw new InvalidDataException("不是回环地址");
                Port = uri.Port;
                Base = "http://127.0.0.1:" + Port;
            }
            catch (Exception e)
            {
                Log.Write("后台报到读不懂：" + e.GetType().Name);
                try { mine.Kill(); } catch { }  // 页面还没有打开过，它手里不会有书；留着它，再试一次就成了两个后台
                return "后台报到的话读不懂。";
            }
            return "";
        }

        public static Dictionary<string, object> Parse(string text) { return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(text); }

        // 问后台一句；问不到交回空。
        public Dictionary<string, object> Ask(string path, object body, int timeoutMs)
        {
            if (Base == null) return null;
            try
            {
                var request = (HttpWebRequest)WebRequest.Create(Base + path);
                request.Proxy = null;
                request.Timeout = timeoutMs;
                request.ReadWriteTimeout = timeoutMs;
                request.KeepAlive = false;
                request.Headers["X-Shell-Key"] = key;
                if (body != null)
                {
                    byte[] bytes = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(body));
                    request.Method = "POST";
                    request.ContentType = "application/json";
                    request.ContentLength = bytes.Length;
                    using (var s = request.GetRequestStream()) s.Write(bytes, 0, bytes.Length);
                }
                using (var response = request.GetResponse())
                using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                    return Parse(reader.ReadToEnd());
            }
            catch (Exception e) { Log.Write("问后台 " + path + " 没成：" + e.Message); return null; }
        }

        public Task<Dictionary<string, object>> AskAsync(string path, object body, int timeoutMs)
        {
            return Task.Factory.StartNew(() => Ask(path, body, timeoutMs));
        }

        // 后台自己收尾：叫它关门，再合上给它的那根管子。绝不强杀，它起的办书进程照办照记账。
        public void Close(int waitMs)
        {
            if (process == null) return;
            if (!process.HasExited)
            {
                Ask("/shell/quit", new Dictionary<string, object>(), 4000);
                try { process.StandardInput.Close(); } catch { }
                try { process.WaitForExit(waitMs); } catch { }
            }
            Base = null;
        }

        // Windows 命令行的引号规矩。
        static string Quote(string a)
        {
            if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
            var sb = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in a)
            {
                if (c == '\\') { slashes++; continue; }
                if (c == '"') sb.Append('\\', slashes * 2 + 1).Append('"');
                else sb.Append('\\', slashes).Append(c);
                slashes = 0;
            }
            return sb.Append('\\', slashes * 2).Append('"').ToString();
        }
    }
}
