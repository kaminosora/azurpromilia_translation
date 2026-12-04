using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class Launcher
{
    // ProcessStartInfo.ArgumentList is unavailable on the Windows inbox .NET Framework.
    private static string Quote(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char item in value)
        {
            if (item == '\\') { slashes++; continue; }
            if (item == '"') { result.Append('\\', slashes * 2 + 1); }
            else { result.Append('\\', slashes); }
            result.Append(item);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        bool gui = args.Length == 0;
        string runtime = Path.Combine(root, "runtime", "python");
        var arguments = new StringBuilder("-X utf8 -u -B ");
        arguments.Append(Quote(Path.Combine(root, gui ? "desktop_backend.py" : "full_translation.py")));
        foreach (string arg in args) { arguments.Append(' ').Append(Quote(arg)); }
        var start = new ProcessStartInfo(Path.Combine(runtime, gui ? "pythonw.exe" : "python.exe"), arguments.ToString());
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardOutput = !gui;
        start.RedirectStandardError = !gui;
        start.EnvironmentVariables["TCL_LIBRARY"] = Path.Combine(runtime, "tcl", "tcl8.6");
        start.EnvironmentVariables["TK_LIBRARY"] = Path.Combine(runtime, "tcl", "tk8.6");
        try
        {
            using (Process child = Process.Start(start))
            {
                if (!gui)
                {
                    Task.WaitAll(child.StandardOutput.BaseStream.CopyToAsync(Console.OpenStandardOutput()),
                                 child.StandardError.BaseStream.CopyToAsync(Console.OpenStandardError()));
                }
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Win32Exception error)
        {
            string message = "无法启动随包运行库。请完整解压下载的 ZIP。\n" + error.Message;
            if (gui) { MessageBox.Show(message, "汉化助手"); }
            else { Console.Error.WriteLine(message); }
            return 1;
        }
    }
}
