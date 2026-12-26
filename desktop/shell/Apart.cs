// 独立环境：设置、书架、钥匙、窗口里的浏览器状态都和平时那一套分开，全在读者点名的一个文件夹里。
// 起法：新译局.exe --独立 <文件夹> [--书架 <文件夹>]。不写文件夹就弹窗口请读者选。程序不删它。
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Xinyiju2.Shell
{
    // 说给读者听的：这样起不了，和为什么。
    sealed class Refused : Exception { public Refused(string words) : base(words) { } }

    // 命令行上写了什么。认不得的一律不开：写错一个字就悄悄进了平时那一套，正是要防的。
    sealed class Asked
    {
        public bool Apart;
        public string Folder, Shelf;

        public static Asked Read(string[] args)
        {
            var a = new Asked();
            for (int i = 0; i < args.Length; i++)
            {
                string next = i + 1 < args.Length && !args[i + 1].StartsWith("--") ? args[i + 1] : null;
                if (args[i] == "--独立" || args[i] == "--apart") { a.Apart = true; if (next != null) { a.Folder = Full(next); i++; } }
                else if ((args[i] == "--书架" || args[i] == "--shelf") && next != null) { a.Shelf = Full(next); i++; }
                else throw new Refused("认不得的启动写法：" + args[i] + "\n\n平常直接双击就行。要开一套独立环境，写法是：\n新译局.exe --独立 <文件夹> [--书架 <文件夹>]");
            }
            return a;
        }

        static string Full(string path)
        {
            // 命令行里以反斜杠结尾的路径会把后面的引号吃进来
            try { return Path.GetFullPath(path.Trim().TrimEnd('"')); }
            catch (Exception) { throw new Refused("这个文件夹的写法不对：" + path); }
        }
    }

    static class ApartHome
    {
        const string Note = "独立环境.json", Format = "新译局独立环境 1", Settings = "设置", Books = "书架";

        // 交回这一套的设置目录；取消选择交回空。everyday 是平时那一套的设置目录。
        public static string Prepare(Asked asked, string everyday)
        {
            string folder = asked.Folder;
            if (folder == null && (folder = Choose()) == null) return null;
            asked.Folder = folder = Path.GetFullPath(folder);
            string home = Path.Combine(folder, Settings), note = Path.Combine(home, Note);
            if (File.Exists(note)) return home;  // 用过的，接着用
            if (Within(folder, everyday) || Within(everyday, folder))
                throw new Refused("这里是平时那一套放设置的地方，不能拿来当独立环境。请另选一个空文件夹。\n" + folder);
            if (File.Exists(folder) || (Directory.Exists(folder) && Directory.GetFileSystemEntries(folder).Length > 0))
                throw new Refused("这个文件夹里已经有别的东西，没有动它。请选一个空文件夹，或者以前用过的那一套独立环境。\n" + folder);
            string shelf = asked.Shelf ?? Path.Combine(folder, Books);
            Directory.CreateDirectory(home);
            Directory.CreateDirectory(shelf);
            var told = new Dictionary<string, object> {
                { "格式", Format },
                { "书架", asked.Shelf ?? @"..\" + Books },  // 相对的：整个文件夹搬走也找得到
                { "说明", "这个文件夹是一套独立的新译局环境：设置、书架、窗口里的浏览器状态都在这里，和平时用的分开。程序不会自动删它，用完文件都留着；不要了，自己删掉整个文件夹。" },
            };
            File.WriteAllText(note, new JavaScriptSerializer().Serialize(told), new UTF8Encoding(false));
            return home;
        }

        static bool Within(string one, string other)
        {
            return (one.TrimEnd('\\') + "\\").StartsWith(other.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase);
        }

        static string Choose()
        {
            using (var ask = new FolderBrowserDialog {
                Description = "选一个空文件夹放这套独立环境，或者选以前用过的那一套。设置和书架都放在里面，用完不会自动删。", ShowNewFolderButton = true })
                return ask.ShowDialog() == DialogResult.OK ? ask.SelectedPath : null;
        }
    }
}
