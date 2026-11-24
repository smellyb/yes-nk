using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace YesNkLauncher
{
    internal static class Program
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AttachConsole(int dwProcessId);

        private const int ATTACH_PARENT_PROCESS = -1;

        [STAThread]
        private static int Main(string[] args)
        {
            string appRoot = ResolveAppRoot();
            if (string.IsNullOrEmpty(appRoot))
            {
                MessageBox.Show(
                    "未找到 YES-NK 项目根目录（缺少 desktop_launcher.py）。\n请将 YES-NK.exe 放在项目根目录下运行。",
                    "YES-NK",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            bool cliMode = HasCliFlag(args);
            string okWorkingDir;
            string pythonExe = ResolvePythonExe(appRoot, cliMode, out okWorkingDir);
            if (string.IsNullOrEmpty(pythonExe))
            {
                MessageBox.Show(
                    "未检测到可用的 YES-NK 运行环境（未找到 .venv 或同级 yes-bd2 运行时）。\n请先双击运行 scripts\\start_yes_nk.bat 自动安装依赖。",
                    "YES-NK",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning
                );
                return 1;
            }

            string entryScript = Path.Combine(appRoot, "desktop_launcher.py");
            var argList = new List<string> { QuoteArg(entryScript) };
            foreach (string arg in args)
            {
                argList.Add(QuoteArg(arg));
            }

            var psi = new ProcessStartInfo
            {
                FileName = pythonExe,
                Arguments = string.Join(" ", argList),
                WorkingDirectory = appRoot,
                UseShellExecute = false,
                CreateNoWindow = !cliMode
            };

            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            var ppParts = new List<string> { appRoot };
            if (!string.IsNullOrEmpty(okWorkingDir))
            {
                ppParts.Add(okWorkingDir);
                psi.EnvironmentVariables["YES_NK_OK_DIR"] = okWorkingDir;
            }
            string existingPp = Environment.GetEnvironmentVariable("PYTHONPATH");
            if (!string.IsNullOrEmpty(existingPp))
            {
                ppParts.Add(existingPp);
            }
            psi.EnvironmentVariables["PYTHONPATH"] = string.Join(";", ppParts);

            if (cliMode)
            {
                AttachConsole(ATTACH_PARENT_PROCESS);
            }

            try
            {
                using (Process proc = Process.Start(psi))
                {
                    if (proc == null)
                    {
                        return 1;
                    }
                    if (cliMode)
                    {
                        proc.WaitForExit();
                        return proc.ExitCode;
                    }
                    return 0;
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "无法启动 YES-NK：" + ex.Message,
                    "YES-NK",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }

        private static bool HasCliFlag(string[] args)
        {
            foreach (string a in args)
            {
                string lower = (a ?? string.Empty).Trim().ToLowerInvariant();
                if (lower == "-h"
                    || lower == "--help"
                    || lower == "--desktop-clone"
                    || lower == "--setup-clone"
                    || lower == "--undo-clone"
                    || lower == "--end-clone")
                {
                    return true;
                }
            }
            return false;
        }

        private static string ResolveAppRoot()
        {
            string baseDir = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/'));
            string[] candidates = new[]
            {
                baseDir,
                Path.GetFullPath(Path.Combine(baseDir, "..")),
                Path.GetFullPath(Path.Combine(baseDir, "..", ".."))
            };
            foreach (string dir in candidates)
            {
                if (File.Exists(Path.Combine(dir, "desktop_launcher.py"))
                    && File.Exists(Path.Combine(dir, "main.py")))
                {
                    return dir;
                }
            }
            return null;
        }

        private static string ResolvePythonExe(string appRoot, bool preferConsole, out string okWorkingDir)
        {
            okWorkingDir = null;
            string exeName = preferConsole ? "python.exe" : "pythonw.exe";
            string fallbackExeName = "python.exe";

            string envPy = Environment.GetEnvironmentVariable("YES_NK_PYTHON");
            if (!string.IsNullOrEmpty(envPy) && File.Exists(envPy))
            {
                return envPy;
            }

            string venvPy = Path.Combine(appRoot, ".venv", "Scripts", exeName);
            if (!File.Exists(venvPy))
            {
                venvPy = Path.Combine(appRoot, ".venv", "Scripts", fallbackExeName);
            }
            if (File.Exists(venvPy))
            {
                return venvPy;
            }

            string parentDir = Path.GetFullPath(Path.Combine(appRoot, ".."));
            string[] bd2Bases = new[]
            {
                Path.Combine(parentDir, "yes-bd2", "data", "apps", "yes-bd2"),
                Path.Combine(appRoot, "yes-bd2", "data", "apps", "yes-bd2"),
                @"D:\ANTIGRAVITY\yes-bd2\data\apps\yes-bd2"
            };
            foreach (string bd2App in bd2Bases)
            {
                string py = Path.Combine(bd2App, "python", exeName);
                if (!File.Exists(py))
                {
                    py = Path.Combine(bd2App, "python", fallbackExeName);
                }
                string working = Path.Combine(bd2App, "working");
                if (File.Exists(py) && File.Exists(Path.Combine(working, "ok", "__init__.py")))
                {
                    okWorkingDir = working;
                    return py;
                }
            }

            return null;
        }

        private static string QuoteArg(string arg)
        {
            if (string.IsNullOrEmpty(arg))
            {
                return "\"\"";
            }
            bool needQuotes = false;
            foreach (char c in arg)
            {
                if (char.IsWhiteSpace(c) || c == '"')
                {
                    needQuotes = true;
                    break;
                }
            }
            if (!needQuotes)
            {
                return arg;
            }
            var sb = new StringBuilder("\"");
            int backslashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1).Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }
    }
}
