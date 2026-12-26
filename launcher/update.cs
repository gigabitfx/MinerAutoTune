// The window that offers to update an installed copy, and downloads the new version.
// maintenance.py in it then closes the program and replaces the files.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

class UpdateWindow : FetchWindow
{
    readonly string folder, question, python;
    readonly Version installed, next;
    readonly Func<string, Version> versionIn;
    bool replacing;             // too late to cancel

    public UpdateWindow(string title, string address, string folder, Version installed, Version next,
                        Func<string, Version> versionIn, string python)
        : base(title, address)
    {
        this.folder = Path.GetFullPath(folder).TrimEnd('\\');
        this.installed = installed;
        this.next = next;
        this.versionIn = versionIn;
        this.python = python;

        question = "Miner AutoTune " + Short(next) + " can replace version " + Short(installed) + " in\n" +
                   this.folder + "\n\nYour settings and logs stay as they are. If the program is open, " +
                   "it stops tuning and closes for a moment. Afterwards, tuning starts by itself only " +
                   "if Auto-Start is on.";
        text.Text = question;
        go.Text = "Update";
        go.Click += delegate { cancel.Text = "Cancel"; InBackground(Run, Finish); };
        cancel.Text = "Not Now";
        Fill();
    }

    public static string Short(Version version)
    {
        return version.ToString(version.Build > 0 ? 3 : 2);
    }

    protected override bool MayClose { get { return !replacing; } }

    void Run()
    {
        // In the same folder, so that moving the files is quick and can't fill the drive.
        string work = Path.Combine(folder, "~update"), files = Path.Combine(work, "files");
        try
        {
            Remove(work);           // left behind if the PC was switched off during an update
            Directory.CreateDirectory(work);
            string zip = Path.Combine(work, "download.zip");
            Download(zip);
            Unpack(zip, files);
            if (!IsProgram(files))
                throw new InvalidDataException("The program is not in it.");
            Version found = versionIn(files);
            if (found == null || found <= installed)
                throw new InvalidOperationException("The version on GitHub is not newer than yours.");
            string script = Path.Combine(files, "maintenance.py");
            if (!File.Exists(script))
                throw new InvalidDataException("The file maintenance.py is not in it.");
            Lock(true);
            Replace(script);
        }
        finally
        {
            if (replacing)
                Lock(false);
            try
            {
                Remove(work);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    void Finish(string failed)
    {
        if (failed == null)
        {
            DialogResult = DialogResult.OK;
            return;
        }
        Problem(failed);
        go.Text = "Try Again";
        cancel.Text = "Close";
        Activate();
    }

    // Canceling and closing the window work until this, and not in between.
    void Lock(bool on)
    {
        IAsyncResult asked = BeginInvoke((MethodInvoker)delegate
        {
            replacing = on;
            cancel.Enabled = !on;
            text.Text = on ? "Miner AutoTune is updated as soon as it has closed. It first lets all " +
                             "monitors finish." : question;
            bar.Style = on ? ProgressBarStyle.Marquee : ProgressBarStyle.Blocks;
        });
        while (!asked.AsyncWaitHandle.WaitOne(50))
            StopIfCanceled();
        StopIfCanceled();
    }

    // All or nothing: if it fails, the version that was there is put back.
    void Replace(string script)
    {
        var info = new ProcessStartInfo(python, "-B -X utf8 \"" + script + "\" update \"" + folder + "\"");
        info.WorkingDirectory = Path.GetTempPath();
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = true;
        info.StandardOutputEncoding = Encoding.UTF8;
        using (Process running = Process.Start(info))
        {
            string said = running.StandardOutput.ReadToEnd().Trim();
            running.WaitForExit();
            if (running.ExitCode != 0)
                throw new InvalidOperationException(said.Length > 0 ? said : "Python stopped with code " +
                                                    running.ExitCode + ".");
        }
    }
}
