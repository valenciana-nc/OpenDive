using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("OpenDive")]
[assembly: AssemblyProduct("OpenDive")]

internal static class OpenDive
{
    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg)) return "\"\"";
        bool needQuotes = false;
        foreach (char c in arg)
        {
            if (char.IsWhiteSpace(c) || c == '"') { needQuotes = true; break; }
        }
        if (!needQuotes) return arg;
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\') { backslashes++; }
            else if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                if (backslashes > 0) { sb.Append('\\', backslashes); backslashes = 0; }
                sb.Append(c);
            }
        }
        if (backslashes > 0) sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try
        {
            string python = Path.Combine(root, "runtime", "pythonw.exe");
            string app = Path.Combine(root, "main.py");
            if (!File.Exists(app)) throw new FileNotFoundException("Missing main.py");
            var cli = new StringBuilder("-E -s -B ");
            cli.Append(QuoteArg(app));
            foreach (string arg in args)
            {
                cli.Append(' ');
                cli.Append(QuoteArg(arg));
            }
            Process.Start(new ProcessStartInfo(python, cli.ToString()) {
                WorkingDirectory = root, UseShellExecute = false
            });
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show("OpenDive could not start. Please reinstall it.\n\n" + error.Message,
                            "OpenDive", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
