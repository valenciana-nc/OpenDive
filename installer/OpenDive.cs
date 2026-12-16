using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("OpenDive")]
[assembly: AssemblyProduct("OpenDive")]

internal static class OpenDive
{
    [STAThread]
    private static int Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try
        {
            string python = Path.Combine(root, "runtime", "pythonw.exe");
            string app = Path.Combine(root, "main.py");
            if (!File.Exists(app)) throw new FileNotFoundException("Missing main.py");
            Process.Start(new ProcessStartInfo(python, "-E -s -B \"" + app + "\"") {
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
