// The window that asks where to put the program, and downloads it from the latest
// release on GitHub. Used when Miner AutoTune.exe is opened outside the program's folder.
// update.cs is for a copy that is installed already.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

// What the two windows that download something have in common.
abstract class FetchWindow : Form
{
    protected const string ExeName = "Miner AutoTune.exe";
    // The user's own, in the program's folder. Uninstalling can leave them there.
    protected static readonly string[] Own = { "config.json", "config.json.tmp", "logs", "data" };

    readonly string address;
    protected readonly Label text = new Label(), problem = new Label();
    protected readonly Button go = new Button(), cancel = new Button();
    protected readonly ProgressBar bar = new ProgressBar();
    readonly TableLayoutPanel rows = new TableLayoutPanel();
    volatile bool canceled;
    volatile HttpWebRequest request;
    Thread worker;

    protected FetchWindow(string title, string address)
    {
        this.address = address;

        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Text = title;
        Font = SystemFonts.MessageBoxFont;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        BackColor = SystemColors.Window;

        foreach (Label label in new[] { text, problem })
        {
            label.AutoSize = true;
            label.UseMnemonic = false;      // shows a "&" in a folder name
            label.MaximumSize = new Size(500, 0);
            label.Margin = new Padding(0, 0, 0, 12);
        }
        problem.ForeColor = Color.Firebrick;
        problem.Visible = false;
        bar.Dock = DockStyle.Fill;
        bar.Height = 14;
        bar.Margin = new Padding(0, 6, 0, 8);
        bar.Visible = false;
        cancel.Click += delegate { Close(); };
    }

    // The text, then these, then the progress, the problem and the buttons.
    protected void Fill(params Control[] middle)
    {
        var buttons = Row(FlowDirection.RightToLeft, cancel, go);
        buttons.Margin = new Padding(0, 8, 0, 0);
        buttons.Dock = DockStyle.Fill;
        rows.ColumnCount = 1;
        rows.AutoSize = true;
        rows.Padding = new Padding(18, 18, 18, 14);
        rows.Controls.Add(text);
        rows.Controls.AddRange(middle);
        rows.Controls.AddRange(new Control[] { bar, problem, buttons });
        Controls.Add(rows);
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        AcceptButton = go;
        CancelButton = cancel;
        ActiveControl = go;
        FormClosing += delegate(object sender, FormClosingEventArgs e)
        {
            if (MayClose)
                Stop();
            else
                e.Cancel = true;
        };
    }

    protected static FlowLayoutPanel Row(FlowDirection direction, params Control[] controls)
    {
        var row = new FlowLayoutPanel();
        row.FlowDirection = direction;
        row.AutoSize = true;
        row.WrapContents = false;
        row.Margin = new Padding(0);
        foreach (Control control in controls)
        {
            var button = control as Button;
            if (button != null)
            {
                button.AutoSize = true;
                button.MinimumSize = new Size(90, 28);
                button.UseVisualStyleBackColor = true;
            }
            row.Controls.Add(control);
        }
        return row;
    }

    public static bool IsProgram(string folder)
    {
        return !string.IsNullOrEmpty(folder) && File.Exists(Path.Combine(folder, "main.py"))
               && File.Exists(Path.Combine(folder, "autotune.py"));
    }

    // Does the work in the background, then calls finish with what went wrong, or null.
    protected void InBackground(MethodInvoker work, Action<string> finish)
    {
        problem.Visible = false;
        Busy(true);
        canceled = false;
        worker = new Thread(delegate() { Work(work, finish); });
        worker.IsBackground = true;
        worker.Start();
    }

    void Work(MethodInvoker work, Action<string> finish)
    {
        string failed = null;
        try
        {
            work();
        }
        catch (WebException error)
        {
            var answer = error.Response as HttpWebResponse;
            failed = answer != null && answer.StatusCode == HttpStatusCode.NotFound
                ? "The download was not found on GitHub. The project may be private, or have no release yet."
                : "The download didn't work. Check the internet connection, then try again.\n\n" + error.Message;
        }
        catch (InvalidDataException error)
        {
            failed = "The download is damaged. Try again.\n\n" + error.Message;
        }
        catch (UnauthorizedAccessException)
        {
            failed = "Windows doesn't allow writing to this folder." + NoAccess;
        }
        catch (Exception error)
        {
            failed = "That didn't work. " + error.Message;
        }
        if (canceled)
            return;
        InWindow(delegate
        {
            Busy(false);
            finish(failed);
        });
    }

    protected virtual string NoAccess { get { return ""; } }
    protected virtual bool MayClose { get { return true; } }

    protected void Download(string zip)
    {
        var asked = (HttpWebRequest)WebRequest.Create(address);
        asked.UserAgent = "Miner-AutoTune";
        asked.Timeout = asked.ReadWriteTimeout = 20000;
        request = asked;
        StopIfCanceled();
        using (var answer = (HttpWebResponse)asked.GetResponse())
        using (Stream from = answer.GetResponseStream())
        using (FileStream to = File.Create(zip))
        {
            if (new Uri(address).Scheme == "https" && answer.ResponseUri.Scheme != "https")
                throw new WebException("The download is not on a secure address.");
            var buffer = new byte[65536];
            long all = answer.ContentLength, got = 0;
            int read;
            while ((read = from.Read(buffer, 0, buffer.Length)) > 0)
            {
                StopIfCanceled();
                to.Write(buffer, 0, read);
                got += read;
                if (all > 0)
                {
                    int percent = (int)Math.Min(100, got * 100 / all);
                    InWindow(delegate { bar.Value = percent; });
                }
            }
            if (all > 0 && got != all)
                throw new WebException("The connection was lost.");
        }
    }

    protected void Unpack(string zip, string files)
    {
        string inside = Path.GetFullPath(files) + "\\";
        Directory.CreateDirectory(files);
        using (ZipArchive archive = ZipFile.OpenRead(zip))
        {
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                StopIfCanceled();
                string target = Path.GetFullPath(Path.Combine(files, entry.FullName));
                if (!target.StartsWith(inside, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("It has a file that belongs outside the folder.");
                if (entry.FullName.EndsWith("/"))
                {
                    Directory.CreateDirectory(target);
                    continue;
                }
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                entry.ExtractToFile(target);
            }
        }
    }

    protected virtual void Busy(bool on)
    {
        go.Enabled = !on;
        bar.Value = 0;
        bar.Visible = on;
    }

    protected void Problem(string message)
    {
        problem.Text = message;
        problem.Visible = true;
    }

    protected void StopIfCanceled()
    {
        if (canceled)
            throw new OperationCanceledException();
    }

    // A virus scanner or the search may have a file open for a moment.
    protected static void Again(MethodInvoker work)
    {
        for (int attempt = 0; ; attempt++)
        {
            try
            {
                work();
                return;
            }
            catch (Exception error)
            {
                if (attempt == 15 || !(error is IOException || error is UnauthorizedAccessException))
                    throw;
                Thread.Sleep(200);
            }
        }
    }

    protected static void Remove(string path)
    {
        if (Directory.Exists(path))
            Again(delegate { Directory.Delete(path, true); });
    }

    protected void InWindow(MethodInvoker work)
    {
        try
        {
            BeginInvoke(work);
        }
        catch (InvalidOperationException)
        {
            // The window was closed in the meantime.
        }
    }

    void Stop()
    {
        if (DialogResult == DialogResult.OK || worker == null || !worker.IsAlive)
            return;
        canceled = true;
        HttpWebRequest running = request;
        if (running != null)
            running.Abort();
        worker.Join(5000);          // it removes what it had started
    }
}

class DownloadWindow : FetchWindow
{
    const string FolderName = "Miner AutoTune";

    readonly string desktop, startMenu;
    readonly TextBox path = new TextBox();
    readonly Button browse = new Button();
    readonly CheckBox onDesktop = new CheckBox(), inStartMenu = new CheckBox();

    // Where the program is, once the window has closed with OK.
    public string Folder { get; private set; }

    public DownloadWindow(string title, string address, string suggestion, string desktop,
                          string startMenu)
        : base(title, address)
    {
        this.desktop = desktop;
        this.startMenu = startMenu;

        text.Text = "Miner AutoTune is not in this folder yet. It can be downloaded from GitHub.\n\n" +
                    "Where should it go? Your settings and logs are kept there too.";

        path.Text = suggestion;
        path.Width = 400;
        path.Margin = new Padding(0, 3, 8, 0);
        browse.Text = "Browse...";
        browse.Click += delegate { Browse(); };
        var place = Row(FlowDirection.LeftToRight, path, browse);
        place.Margin = new Padding(0, 0, 0, 10);

        onDesktop.Text = "Create a desktop shortcut";
        inStartMenu.Text = "Add to the Start menu";
        foreach (CheckBox box in new[] { onDesktop, inStartMenu })
        {
            box.AutoSize = box.Checked = true;
            box.Margin = new Padding(3, 0, 0, 6);
        }

        go.Text = "Install";
        go.Click += delegate { Install(); };
        cancel.Text = "Cancel";
        Fill(place, onDesktop, inStartMenu);
    }

    void Browse()
    {
        using (var dialog = new FolderBrowserDialog())
        {
            dialog.Description = "Miner AutoTune gets its own folder inside the one you select.";
            if (dialog.ShowDialog(this) != DialogResult.OK)
                return;
            string chosen = dialog.SelectedPath;
            bool own = IsProgram(chosen) || Path.GetFileName(chosen).Equals(
                FolderName, StringComparison.OrdinalIgnoreCase);
            path.Text = own ? chosen : Path.Combine(chosen, FolderName);
        }
    }

    void Install()
    {
        string folder;
        try
        {
            folder = Environment.ExpandEnvironmentVariables(path.Text.Trim().Trim('"'));
            // Not relative to wherever this program happens to be.
            if (folder.Length < 3 || !(folder[1] == ':' && folder[2] == '\\' || folder.StartsWith(@"\\")))
                throw new ArgumentException();
            folder = Path.GetFullPath(folder).TrimEnd('\\');
            if (Path.GetDirectoryName(folder + "\\x") == null || Path.GetDirectoryName(folder) == null)
                throw new ArgumentException();
        }
        catch (Exception)
        {
            Problem("Enter a complete folder, such as C:\\Miner AutoTune.");
            return;
        }
        try
        {
            if (!IsProgram(folder) && (File.Exists(folder) || Directory.Exists(folder) && !OnlyOwn(folder)))
            {
                Problem("This folder already has other files in it. Choose a new or an empty one.");
                return;
            }
        }
        catch (Exception error)
        {
            Problem("This folder can't be used. " + error.Message);
            return;
        }

        InBackground(delegate
        {
            if (!IsProgram(folder))
                Fetch(folder);
        }, delegate(string failed) { Finish(folder, failed); });
    }

    // Whether there is nothing in it but settings and logs of an uninstalled copy.
    static bool OnlyOwn(string folder)
    {
        return Directory.EnumerateFileSystemEntries(folder).All(
            path => Own.Contains(Path.GetFileName(path), StringComparer.OrdinalIgnoreCase));
    }

    protected override string NoAccess { get { return " Choose another one."; } }

    void Finish(string folder, string failed)
    {
        if (failed != null)
        {
            Problem(failed);
            go.Text = "Try Again";
            Activate();
            return;
        }
        try
        {
            // An older copy of the program may not have it.
            string exe = Path.Combine(folder, ExeName);
            if (!File.Exists(exe))
                File.Copy(Application.ExecutablePath, exe);
            if (onDesktop.Checked)
                Shortcut(desktop, exe);
            if (inStartMenu.Checked)
                Shortcut(startMenu, exe);
        }
        catch (Exception error)
        {
            MessageBox.Show(this, "Miner AutoTune is installed, but a shortcut could not be made.\n\n" +
                            (error.InnerException ?? error).Message + "\n\n" + folder, Text,
                            MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        Folder = folder;
        DialogResult = DialogResult.OK;
    }

    // Downloads and unpacks beside the folder, so that it only appears once it is complete.
    void Fetch(string folder)
    {
        var made = new List<string>();      // folders to remove again if this fails
        string parent = Path.GetDirectoryName(folder);
        string work = Path.Combine(parent, "~" + Guid.NewGuid().ToString("N").Substring(0, 8));
        bool done = false;
        try
        {
            for (string part = parent; !Directory.Exists(part); part = Path.GetDirectoryName(part))
            {
                made.Add(part);
                if (Path.GetDirectoryName(part) == null)
                    throw new DirectoryNotFoundException("There is no drive " + part);
            }
            Directory.CreateDirectory(work);
            string zip = Path.Combine(work, "download.zip"), files = Path.Combine(work, "files");
            Download(zip);
            Unpack(zip, files);
            if (!IsProgram(files))
                throw new InvalidDataException("The program is not in it.");
            StopIfCanceled();
            if (Directory.Exists(folder) && Directory.EnumerateFileSystemEntries(folder).Any())
                AddTo(folder, files);
            else
            {
                if (Directory.Exists(folder))
                    Directory.Delete(folder);
                Directory.Move(files, folder);
            }
            done = true;
        }
        finally
        {
            try
            {
                if (Directory.Exists(work))
                    Directory.Delete(work, true);
                if (!done)
                    foreach (string part in made)
                        if (Directory.Exists(part))
                            Directory.Delete(part);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    // Puts the program beside the settings and logs that are already there. All or nothing.
    static void AddTo(string folder, string files)
    {
        var moved = new List<string>();
        try
        {
            foreach (string path in Directory.GetFileSystemEntries(files))
            {
                string name = Path.GetFileName(path);
                if (Own.Contains(name, StringComparer.OrdinalIgnoreCase))
                    continue;
                Again(delegate { Directory.Move(path, Path.Combine(folder, name)); });      // files too
                moved.Add(name);
            }
        }
        catch (Exception)
        {
            foreach (string name in moved)
                Again(delegate { Directory.Move(Path.Combine(folder, name), Path.Combine(files, name)); });
            throw;
        }
    }

    static void Shortcut(string where, string exe)
    {
        Type type = Type.GetTypeFromProgID("WScript.Shell");
        object shell = Activator.CreateInstance(type);
        object link = type.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell,
                                        new object[] { Path.Combine(where, FolderName + ".lnk") });
        foreach (var value in new[] { new[] { "TargetPath", exe },
                                      new[] { "WorkingDirectory", Path.GetDirectoryName(exe) } })
            link.GetType().InvokeMember(value[0], BindingFlags.SetProperty, null, link,
                                        new object[] { value[1] });
        link.GetType().InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
    }

    protected override void Busy(bool on)
    {
        base.Busy(on);
        path.Enabled = browse.Enabled = onDesktop.Enabled = inStartMenu.Enabled = !on;
    }
}
