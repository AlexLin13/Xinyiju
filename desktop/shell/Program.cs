// 新译局的桌面外壳：唯一的双击入口。配置、数据目录、单实例。
// 单实例和托盘的做法借自本软件上一代的外壳，只取用得着的。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Xinyiju2.Shell
{
    static class Log
    {
        static readonly object Gate = new object();
        public static string FilePath;

        public static void Write(string words)
        {
            if (FilePath == null) return;
            lock (Gate)
            {
                try
                {
                    var f = new FileInfo(FilePath);
                    if (f.Exists && f.Length > 1024 * 1024) f.Delete();
                    File.AppendAllText(FilePath, DateTime.Now.ToString("MM-dd HH:mm:ss.fff ") + words + "\r\n", new UTF8Encoding(false));
                }
                catch { }
            }
        }
    }

    // 启动.json 是打包时写好的配置；路径都相对程序夹。
    sealed class Config
    {
        public string Home, DataDir, Python, WorkDir, Shelf;
        public string Apart;  // 独立环境放在哪个文件夹；平时是空的
        public List<string> Args = new List<string>();

        // 交回空：读者在选文件夹的窗口里点了取消。
        public static Config Load(Asked asked)
        {
            var c = new Config();
            c.Home = AppDomain.CurrentDomain.BaseDirectory;
            c.DataDir = DataHome();
            string file = Path.Combine(c.Home, "启动.json");
            var told = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(file, Encoding.UTF8));
            c.Python = c.Inside((string)told["python"]);
            c.WorkDir = c.Inside((string)told["cwd"]);
            foreach (object a in (System.Collections.IEnumerable)told["args"]) c.Args.Add((string)a);
            if (told.ContainsKey("shelf") && !string.IsNullOrEmpty(told["shelf"] as string)) c.Shelf = c.Inside((string)told["shelf"]);
            if (asked.Apart)
            {
                c.DataDir = ApartHome.Prepare(asked, c.DataDir);
                if (c.DataDir == null) return null;
                c.Apart = asked.Folder;
                c.Shelf = null;  // 随包写好的书架是平时用的
                // 系统里设了它，WebView2 就不认我们给的夹，会和平时那套共用。只清自己这个进程的；平时启动照旧尊重它
                Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER", null);
            }
            if (asked.Shelf != null) c.Shelf = asked.Shelf;
            return c;
        }

        string Inside(string path) { return Path.GetFullPath(Path.Combine(Home, path)); }

        // 和 Python 端 connections.home() 同一条规则。
        static string DataHome()
        {
            string set = Environment.GetEnvironmentVariable("XINYIJU_HOME");
            if (!string.IsNullOrEmpty(set)) return Path.GetFullPath(set);
            string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (string.IsNullOrEmpty(local)) local = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            return Path.GetFullPath(Path.Combine(local, "新译局第二代"));
        }

        public string Key()
        {
            using (var h = SHA256.Create())
            {
                var sb = new StringBuilder();
                foreach (byte b in h.ComputeHash(Encoding.UTF8.GetBytes(DataDir.TrimEnd('\\').ToLowerInvariant()))) sb.Append(b.ToString("x2"));
                return sb.ToString().Substring(0, 16);
            }
        }
    }

    static class Program
    {
        [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int pid);

        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Config cfg;
            try
            {
                cfg = Config.Load(Asked.Read(args));
                if (cfg == null) return 0;
                Directory.CreateDirectory(cfg.DataDir);
            }
            catch (Refused e)
            {
                Popup.Show(null, e.Message, "新译局没有打开", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 2;
            }
            catch (Exception e)
            {
                Popup.Show(null, "新译局打不开：程序夹里的文件不全，或者数据目录建不起来。\n请把整个程序夹完整地拷过来再试。\n\n" + e.Message,
                    "新译局", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            Log.FilePath = Path.Combine(cfg.DataDir, "外壳.log");
            string name = "XinyijuShell2-" + cfg.Key();
            using (var mutex = new Mutex(false, "Local\\" + name))
            {
                if (!Take(mutex, 0))
                {
                    if (Wake(name)) return 0;
                    // 先开的那个正在退出：等它放手，接着当第一个。
                    if (!Take(mutex, 10000))
                    {
                        Popup.Show(null, "新译局已经开着，但是没有回应。请在托盘图标上点右键退出，再打开。", "新译局", MessageBoxButtons.OK, MessageBoxIcon.None);
                        return 1;
                    }
                }
                Log.Write("外壳起来了 pid=" + Process.GetCurrentProcess().Id + (cfg.Apart == null ? "" : "，独立环境"));
                Application.Run(new ShellForm(cfg, name));
                Log.Write("外壳退出");
                mutex.ReleaseMutex();
            }
            return 0;
        }

        static bool Take(Mutex m, int ms)
        {
            try { return m.WaitOne(ms); }
            catch (AbandonedMutexException) { return true; }  // 上一个是被强行关掉的
        }

        // 二次启动：叫已有的窗口到前台。
        static bool Wake(string name)
        {
            try
            {
                using (var pipe = new NamedPipeClientStream(".", name, PipeDirection.InOut))
                {
                    pipe.Connect(5000);
                    var reader = new StreamReader(pipe, new UTF8Encoding(false));
                    int pid;
                    if (int.TryParse(reader.ReadLine(), out pid)) AllowSetForegroundWindow(pid);
                    byte[] b = Encoding.UTF8.GetBytes("show\n");
                    pipe.Write(b, 0, b.Length);
                    pipe.WaitForPipeDrain();
                }
                return true;
            }
            catch (Exception e) { Log.Write("唤回已有窗口没成：" + e.Message); return false; }
        }
    }
}
