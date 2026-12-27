// Starts the autotuner (pythonw main.py) from the folder this program is in, or
// brings its window forward if it is already open. Two copies must never run at
// once: both would be changing the same miners' settings. What is missing it offers
// to install: the program itself, Python, and the packages in requirements.txt.
// It also offers to update an installed copy that is older than this file. The app
// itself does that with "--update 1.2" when it has seen a new release. Windows' list of
// apps opens it with "--uninstall". maintenance.py does the work for both.
// Rebuild with build.cmd. Changes to the app itself don't need a rebuild.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Miner AutoTune")]
[assembly: AssemblyProduct("Miner AutoTune")]
[assembly: AssemblyVersion("1.0.1.0")]         // tools/make_release.py names the release after it
// Without this, Windows gives it the network settings of 2010, which GitHub refuses.
[assembly: TargetFramework(".NETFramework,Version=v4.8")]

static class Launcher
{
    const string Name = "Miner AutoTune";
#if TEST
    static readonly string[] WindowTitles = { "Launcher Test Window", "Launcher Test Old" };
    const string PythonKey = @"Software\LauncherTestNoPython";
    const string SetupTitle = "Launcher Test Setup";
    const string OwnKey = @"Software\LauncherTestOwn";
    static readonly string Download = Environment.GetEnvironmentVariable("LAUNCHER_TEST_URL");
    static readonly string Desktop = Environment.GetEnvironmentVariable("LAUNCHER_TEST_DESKTOP");
    static readonly string StartMenu = Environment.GetEnvironmentVariable("LAUNCHER_TEST_MENU");
    const string AppsKey = @"Software\LauncherTestApps";
#else
    // The first is set in gui.py, with the version after it; the second is what older
    // versions used.
    static readonly string[] WindowTitles = { "Miner AutoTune", "Bitaxe Multi Autotuner" };
    const string PythonKey = @"Software\Python\PythonCore";
    const string SetupTitle = Name;
    const string OwnKey = @"Software\Miner AutoTune";      // remembers where it was installed
    const string Download =
        "https://github.com/gigabitfx/MinerAutoTune/releases/latest/download/MinerAutoTune.zip";
    static readonly string Desktop =
        Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
    static readonly string StartMenu =
        Environment.GetFolderPath(Environment.SpecialFolder.Programs);
    const string AppsKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall";
#endif
    const string PythonPage = "https://www.python.org/downloads/";
    const string PythonPackage = "Python.Python.3.14";      // the version the program is tested with
    const int StartSeconds = 60;
    const int Missing = 10, NoTkinter = 11;                 // from check_requirements.py

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr FindWindow(string className, string title);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int processId);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static void Main(string[] args)
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        // Held until the window is up, so a second double-click waits for it.
        using (var starting = new Mutex(false, @"Local\" + Name + " " + WindowTitles[0]))
        {
            bool mine;
            try { mine = starting.WaitOne(TimeSpan.FromSeconds(StartSeconds + 10)); }
            catch (AbandonedMutexException) { mine = true; }
            if (!mine)
                return;             // another launcher is still showing its message
            try
            {
                if (args.Length > 0 && args[0] == "--uninstall")
                {
                    Uninstall();
                    return;
                }
                string installed = InstalledFolder();
                if (installed != null)
                    OfferUpdate(installed, args.Length > 1 && args[0] == "--update" ? args[1] : null);
                if (!ShowExisting())
                    Start();
            }
            catch (Exception error)
            {
                Fail((args.Length > 0 && args[0] == "--uninstall" ? "Uninstalling didn't work."
                      : "The autotuner could not be started.") + "\n\n" + error.Message);
            }
            finally
            {
                starting.ReleaseMutex();
            }
        }
    }

    static IntPtr AppWindow()
    {
        string folder = InstalledFolder();
        Version version = folder == null ? null : VersionIn(folder);
        foreach (string title in WindowTitles)
        {
            IntPtr window = FindWindow("TkTopLevel", title);
            if (window == IntPtr.Zero && version != null)
                window = FindWindow("TkTopLevel", title + " " + UpdateWindow.Short(version));
            if (window != IntPtr.Zero && IsWindowVisible(window))
                return window;
        }
        return IntPtr.Zero;
    }

    static bool ShowExisting()
    {
        IntPtr window = AppWindow();
        if (window == IntPtr.Zero)
            return false;
        if (IsIconic(window))
            ShowWindowAsync(window, 9);         // SW_RESTORE
        SetForegroundWindow(window);
        return true;
    }

    static void Start()
    {
        string folder = FindProgram();
        if (folder == null)
            return;
        string python = FindPython();
        if (python == null)
        {
            if (!InstallPython())
                return;
            python = FindPython();
            if (python == null)
            {
                Fail("Python was installed, but it was not found.\n\nRestart the PC, then try again.");
                return;
            }
        }
        if (!HasPackages(python, folder))
            return;

        var info = new ProcessStartInfo(python, "main.py");
        info.WorkingDirectory = folder;
        info.UseShellExecute = false;
        using (Process app = Process.Start(info))
        {
            AllowSetForegroundWindow(app.Id);
            var waited = Stopwatch.StartNew();
            while (AppWindow() == IntPtr.Zero && waited.Elapsed.TotalSeconds < StartSeconds)
            {
                if (app.WaitForExit(100))
                {
                    if (app.ExitCode == 0)
                        return;             // it was open already, and is in front now
                    Fail("The autotuner closed before its window opened (code " + app.ExitCode +
                         ").\n\nTo see why, open a terminal in this folder and run:\n" +
                         "python main.py\n\n" + folder);
                    return;
                }
            }
        }
    }

    // The folder with main.py: this one, or the one it was installed to. Null for none.
    static string InstalledFolder()
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        if (File.Exists(Path.Combine(folder, "main.py")))
            return folder;
        folder = Remembered();
        return FetchWindow.IsProgram(folder) ? folder : null;
    }

    static string Remembered()
    {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(OwnKey))
            return key == null ? null : key.GetValue("Folder") as string;
    }

    static bool SameFolder(string one, string other)
    {
        return one != null && other != null &&
            one.TrimEnd('\\').Equals(other.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase);
    }

    // The program removes itself, so that this file isn't in use then.
    static void Uninstall()
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string python = FindPython(), script = Path.Combine(folder, "maintenance.py");
        if (python != null && File.Exists(script))
        {
            var info = new ProcessStartInfo(python, "-B \"" + script + "\" uninstall");
            info.WorkingDirectory = Path.GetTempPath();
            info.UseShellExecute = false;
            using (Process window = Process.Start(info))
                AllowSetForegroundWindow(window.Id);
            return;
        }
        string reason = python == null ? "Python is not installed any more, and uninstalling needs it."
                                       : "The file maintenance.py is missing.";
        if (MessageBox.Show(reason + "\n\nYou can delete this folder yourself. Your settings are in it " +
                            "too:\n" + folder + "\n\nRemove Miner AutoTune from Windows' list of apps?",
                            Name, MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
            return;
        string listed;
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(AppsKey + "\\" + Name))
            listed = key == null ? null : key.GetValue("InstallLocation") as string;
        if (SameFolder(listed, folder))
            Registry.CurrentUser.DeleteSubKey(AppsKey + "\\" + Name, false);
        if (SameFolder(Remembered(), folder))
            Registry.CurrentUser.DeleteSubKey(OwnKey, false);
    }

    // The version of the program in a folder, or null if that isn't known.
    static Version VersionIn(string folder)
    {
        string source = Path.Combine(folder, @"launcher\launcher.cs");
        string exe = Path.Combine(folder, Name + ".exe");
        if (File.Exists(source))
        {
            Match found = Regex.Match(File.ReadAllText(source), @"^\[assembly: AssemblyVersion\(""([\d.]+)""",
                                      RegexOptions.Multiline);
            if (found.Success)
                return Parse(found.Groups[1].Value);
        }
        return File.Exists(exe) ? Parse(FileVersionInfo.GetVersionInfo(exe).FileVersion) : null;
    }

    // "v1.1", "1.1" and "1.1.0.0" are the same version. Null if it isn't one.
    static Version Parse(string text)
    {
        Version version;
        text = (text ?? "").Trim().TrimStart('v', 'V');
        if (!Version.TryParse(text.Contains(".") ? text : text + ".0", out version))
            return null;
        return new Version(version.Major, version.Minor, Math.Max(version.Build, 0));
    }

    // Asks whether to update the copy in this folder, if it is older than wanted, which is
    // this file's own version if it is null. The program opens afterwards either way.
    static void OfferUpdate(string folder, string wanted)
    {
        Version installed = VersionIn(folder);
        Version next = wanted == null
            ? Parse(Assembly.GetExecutingAssembly().GetName().Version.ToString()) : Parse(wanted);
        // A .git folder is somebody's work on the program, which must not be replaced.
        string git = Path.Combine(folder, ".git");
        if (installed == null || next == null || next <= installed)
            return;
        if (Directory.Exists(git) || File.Exists(git))
            return;
        // Without Python, that is the first thing to install. The next start asks again.
        string python = FindPython();
        string console = python == null ? null : FileIn(Path.GetDirectoryName(python), "python.exe");
        if (console == null)
            return;
        using (var window = new UpdateWindow(SetupTitle, Download, folder, installed, next, VersionIn,
                                             console))
            window.ShowDialog();
    }

    // The same folder, or a new one that the user chooses. Null if they cancel.
    static string FindProgram()
    {
        string folder = InstalledFolder();
        if (folder != null)
            return folder;

        string suggestion = Path.Combine(Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData), "Programs", Name);
        using (var window = new DownloadWindow(SetupTitle, Download, suggestion, Desktop, StartMenu))
        {
            if (window.ShowDialog() != DialogResult.OK)
                return null;
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(OwnKey))
                key.SetValue("Folder", window.Folder);
            OfferUpdate(window.Folder, null);       // it may have been there already
            return window.Folder;
        }
    }

    static bool InstallPython()
    {
        string winget = FindWinget();
        string question = "Python is not installed on this PC. Miner AutoTune needs it.\n\n" +
            (winget == null
             ? "Download and install it from python.org, then open Miner AutoTune again."
             : "Install Python from python.org now? It is installed for your Windows account " +
               "only. By choosing Install, you accept the license terms of Python and of " +
               "winget, the Windows program that installs it.");
        return Ask(question, winget,
                   "install --id " + PythonPackage + " --exact --source winget --scope user --silent " +
                   "--accept-package-agreements --accept-source-agreements --disable-interactivity",
                   PythonPage);
    }

    static string FindWinget()
    {
        string places = Environment.GetEnvironmentVariable("PATH") + ";" +
            Environment.GetEnvironmentVariable("LOCALAPPDATA") + @"\Microsoft\WindowsApps";
        foreach (string part in places.Split(';'))
        {
            string found = FileIn(part.Trim().Trim('"'), "winget.exe");
            if (found != null)
                return found;
        }
        return null;
    }

    // Whether everything in requirements.txt is there, also after offering to install it.
    static bool HasPackages(string python, string folder)
    {
        string console = FileIn(Path.GetDirectoryName(python), "python.exe");
        string script = Path.Combine(folder, @"launcher\check_requirements.py");
        if (console == null || !File.Exists(script))
            return true;            // starting the program shows whether it works
        string command = "-X utf8 \"" + script + "\"";
        for (int attempt = 0; attempt < 2; attempt++)
        {
            string missing;
            int result = Check(console, command, out missing);
            if (result == NoTkinter)
            {
                Fail("Python was installed without Tkinter, which Miner AutoTune needs for its " +
                     "window.\n\nOpen the Python installer again, choose Modify, and tick " +
                     "\"tcl/tk and IDLE\".\n\n" + Path.GetDirectoryName(python));
                return false;
            }
            if (result != Missing)
                return true;
            if (attempt == 1)
            {
                Fail("These packages are still missing after the installation:\n\n" + missing);
                return false;
            }
            if (!Ask("Miner AutoTune needs these Python packages, which are not installed:\n\n" +
                     missing + "\n\nDownload and install them now?",
                     console, command + " --install", null))
                return false;
        }
        return true;
    }

    static int Check(string python, string command, out string missing)
    {
        var info = new ProcessStartInfo(python, command);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = true;
        info.StandardOutputEncoding = System.Text.Encoding.UTF8;
        using (Process check = Process.Start(info))
        {
            missing = check.StandardOutput.ReadToEnd().Trim().Replace("\r", "").Replace("\n", ", ");
            check.WaitForExit();
            return check.ExitCode;
        }
    }

    static bool Ask(string question, string file, string arguments, string webPage)
    {
        using (var window = new SetupWindow(SetupTitle, question, file, arguments, webPage))
            return window.ShowDialog() == DialogResult.OK;
    }

    static string FindPython()
    {
        // The PATH first, so it's the same Python that "python" means in a terminal.
        foreach (string part in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            string folder = part.Trim().Trim('"');
            // The Microsoft Store puts a placeholder here that only opens the Store.
            if (folder.Length == 0 || folder.TrimEnd('\\').EndsWith("WindowsApps",
                                          StringComparison.OrdinalIgnoreCase))
                continue;
            string found = PythonIn(folder);
            if (found != null)
                return found;
        }

        string best = null;
        var newest = new Version(0, 0);
        foreach (RegistryHive hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
        {
            using (RegistryKey root = RegistryKey.OpenBaseKey(hive, RegistryView.Registry64))
            using (RegistryKey versions = root.OpenSubKey(PythonKey))
            {
                if (versions == null)
                    continue;
                foreach (string name in versions.GetSubKeyNames())
                {
                    Version version;
                    using (RegistryKey install = versions.OpenSubKey(name + @"\InstallPath"))
                    {
                        string found = install == null ? null : PythonIn(install.GetValue("") as string);
                        if (found != null && Version.TryParse(name.Split('-')[0], out version)
                            && version > newest)
                        {
                            newest = version;
                            best = found;
                        }
                    }
                }
            }
        }
        return best;
    }

    static string PythonIn(string folder)
    {
        return FileIn(folder, "pythonw.exe");
    }

    static string FileIn(string folder, string name)
    {
        try
        {
            string path = Path.Combine(folder ?? "", name);
            return Path.IsPathRooted(path) && File.Exists(path) ? path : null;
        }
        catch (ArgumentException)
        {
            return null;            // a PATH entry with invalid characters
        }
    }

    static void Fail(string message)
    {
        MessageBox.Show(message, Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
