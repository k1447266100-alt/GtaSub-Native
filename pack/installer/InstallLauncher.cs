using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

static class Program
{
    [STAThread]
    static int Main()
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(baseDir, "install.ps1");
        if (!File.Exists(script))
        {
            MessageBox.Show(
                "找不到 install.ps1。\r\n\r\n请先把压缩包完整解压到一个文件夹，再双击 安装.exe。",
                "GtaSub 安装器",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return 1;
        }

        string sysDir = Environment.GetFolderPath(Environment.SpecialFolder.System);
        string ps = Path.Combine(sysDir, @"WindowsPowerShell\v1.0\powershell.exe");
        if (!File.Exists(ps)) { ps = "powershell.exe"; }

        string args = "-NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" + script + "\"";
        ProcessStartInfo psi = new ProcessStartInfo(ps, args);
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.WindowStyle = ProcessWindowStyle.Hidden;
        psi.RedirectStandardError = true;
        psi.RedirectStandardOutput = true;

        StringBuilder err = new StringBuilder();
        StringBuilder outp = new StringBuilder();
        try
        {
            using (Process p = new Process())
            {
                p.StartInfo = psi;
                p.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) { outp.AppendLine(e.Data); }
                };
                p.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) { err.AppendLine(e.Data); }
                };
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                p.WaitForExit();
                if (p.ExitCode != 0)
                {
                    string detail = (err.ToString() + "\r\n" + outp.ToString()).Trim();
                    if (detail.Length > 1200) { detail = detail.Substring(0, 1200); }
                    if (detail.Length == 0) { detail = "PowerShell 退出码 " + p.ExitCode; }
                    MessageBox.Show(
                        "安装器没有正常启动：\r\n\r\n" + detail,
                        "GtaSub 安装器",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                    return p.ExitCode;
                }
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "安装器启动失败：\r\n\r\n" + ex.Message,
                "GtaSub 安装器",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }
}