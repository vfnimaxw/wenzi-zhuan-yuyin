using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

internal static class Launcher
{
    [STAThread]
    private static int Main()
    {
        string directory = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
        string launcher = Path.Combine(directory, "启动文字转语音.bat");
        if (!File.Exists(launcher))
        {
            MessageBox.Show(
                "找不到“启动文字转语音.bat”。\n请把本程序和备份文件放在同一个文件夹里。",
                "文字转语音",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }
        try
        {
            ProcessStartInfo start = new ProcessStartInfo();
            start.FileName = launcher;
            start.WorkingDirectory = directory;
            start.UseShellExecute = true;
            Process.Start(start);
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(
                "无法启动文字转语音：\n" + error.Message,
                "文字转语音",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }
    }
}
