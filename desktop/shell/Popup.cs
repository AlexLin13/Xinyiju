// 弹一句话。平时就是系统的提示框，该响的照响；隔离启动（测试）时换成自己画的一个，样子差不多，一声不出。
using System;
using System.Drawing;
using System.Windows.Forms;

namespace Xinyiju2.Shell
{
    static class Popup
    {
        public static DialogResult Show(IWin32Window owner, string words, string title, MessageBoxButtons buttons, MessageBoxIcon icon)
        {
            if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("BONFIRE_ROOT"))) return MessageBox.Show(owner, words, title, buttons, icon);
            using (var box = new Form {
                Text = title, FormBorderStyle = FormBorderStyle.FixedDialog, MaximizeBox = false, MinimizeBox = false, ShowInTaskbar = owner == null,
                AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, StartPosition = FormStartPosition.CenterScreen, Padding = new Padding(16) })
            {
                var all = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false };
                all.Controls.Add(new Label { Text = words, AutoSize = true, MaximumSize = new Size(480, 0), Margin = new Padding(0, 0, 0, 16) });
                var ok = new Button { Text = "确定", AutoSize = true, DialogResult = DialogResult.OK };
                all.Controls.Add(ok);
                box.AcceptButton = ok;
                if (buttons == MessageBoxButtons.OKCancel)
                {
                    var no = new Button { Text = "取消", AutoSize = true, DialogResult = DialogResult.Cancel };
                    all.Controls.Add(no);
                    box.CancelButton = no;
                }
                box.Controls.Add(all);
                return box.ShowDialog(owner);
            }
        }
    }
}
