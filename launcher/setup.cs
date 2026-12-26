// The window that asks before something is installed, and shows how it goes.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class SetupWindow : Form
{
    readonly string file, arguments, webPage;
    readonly Label text = new Label();
    readonly ProgressBar bar = new ProgressBar();
    readonly TextBox output = new TextBox();
    readonly Button go = new Button(), web = new Button(), cancel = new Button();
    Process process;
    bool canceled;

    // Shows the question. Install runs file with arguments, and the window closes with
    // OK once that worked. file: null if it can only be downloaded. webPage: null for none.
    public SetupWindow(string title, string question, string file, string arguments,
                       string webPage)
    {
        this.file = file;
        this.arguments = arguments;
        this.webPage = webPage;

        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Text = title;
        Font = SystemFonts.MessageBoxFont;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        BackColor = SystemColors.Window;

        text.Text = question;
        text.AutoSize = true;
        text.MaximumSize = new Size(520, 0);
        text.Margin = new Padding(0, 0, 0, 12);
        bar.Style = ProgressBarStyle.Marquee;
        bar.Dock = DockStyle.Fill;
        bar.Height = 14;
        bar.Margin = new Padding(0, 0, 0, 10);
        output.Multiline = output.ReadOnly = true;
        output.ScrollBars = ScrollBars.Vertical;
        output.Size = new Size(520, 190);
        output.Margin = new Padding(0, 0, 0, 12);
        output.BackColor = SystemColors.Window;
        bar.Visible = output.Visible = false;

        go.Text = "Install";
        go.Click += delegate { Run(); };
        web.Text = "Open python.org";
        web.Click += delegate { Process.Start(webPage); DialogResult = DialogResult.Cancel; };
        cancel.Text = "Cancel";
        cancel.Click += delegate { Close(); };
        var buttons = new FlowLayoutPanel();
        buttons.FlowDirection = FlowDirection.RightToLeft;
        buttons.AutoSize = true;
        buttons.Dock = DockStyle.Fill;
        buttons.Margin = new Padding(0);
        foreach (Button button in new[] { cancel, web, go })
        {
            button.AutoSize = true;
            button.MinimumSize = new Size(90, 28);
            button.UseVisualStyleBackColor = true;
            buttons.Controls.Add(button);
        }
        go.Visible = file != null;
        web.Visible = file == null;
        AcceptButton = file == null ? web : go;
        CancelButton = cancel;

        var rows = new TableLayoutPanel();
        rows.ColumnCount = 1;
        rows.AutoSize = true;
        rows.Padding = new Padding(18, 18, 18, 14);
        rows.Controls.Add(text);
        rows.Controls.Add(bar);
        rows.Controls.Add(output);
        rows.Controls.Add(buttons);
        Controls.Add(rows);
        ActiveControl = file == null ? web : go;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        FormClosing += delegate { Stop(); };
    }

    void Run()
    {
        text.Text = "Installing. This can take a few minutes.";
        go.Visible = web.Visible = false;
        cancel.Text = "Cancel";
        output.Clear();
        bar.Visible = output.Visible = true;
        CenterToScreen();

        var info = new ProcessStartInfo(file, arguments);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardOutput = info.RedirectStandardError = true;
        info.StandardOutputEncoding = info.StandardErrorEncoding = Encoding.UTF8;
        info.EnvironmentVariables["PYTHONUTF8"] = "1";
        info.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
        process = new Process();
        process.StartInfo = info;
        process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) { Show(e.Data); };
        process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) { Show(e.Data); };
        try
        {
            process.Start();
        }
        catch (Exception error)
        {
            process = null;
            Show(error.Message);
            Finish(false);
            return;
        }
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
        Process running = process;
        var wait = new Thread(delegate()
        {
            running.WaitForExit();
            bool worked = running.ExitCode == 0;
            InWindow(delegate { process = null; Finish(worked); });
        });
        wait.IsBackground = true;
        wait.Start();
    }

    void Finish(bool worked)
    {
        if (canceled)
            return;
        if (worked)
        {
            DialogResult = DialogResult.OK;
            return;
        }
        text.Text = "That didn't work. The reason is at the end of the text below. " +
                    "Check the internet connection, then try again.";
        bar.Visible = false;
        go.Text = "Try Again";
        go.Visible = true;
        web.Visible = webPage != null;
        cancel.Text = "Close";
        Activate();
        go.Focus();
    }

    void Show(string line)
    {
        // winget draws a progress bar and a turning line, which mean nothing here.
        if (line == null || line.Trim().Length < 2 || line.IndexOfAny("\u2588\u2592".ToCharArray()) >= 0)
            return;
        InWindow(delegate { output.AppendText(line.TrimEnd() + Environment.NewLine); });
    }

    void InWindow(MethodInvoker work)
    {
        try
        {
            if (InvokeRequired)
                BeginInvoke(work);
            else
                work();
        }
        catch (InvalidOperationException)
        {
            // The window was closed in the meantime.
        }
    }

    void Stop()
    {
        canceled = DialogResult != DialogResult.OK;
        Process running = process;
        if (!canceled || running == null)
            return;
        // With everything it started itself.
        var info = new ProcessStartInfo("taskkill.exe", "/T /F /PID " + running.Id);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        try
        {
            using (Process kill = Process.Start(info))
                kill.WaitForExit(5000);
        }
        catch (Exception)
        {
            // It ended by itself.
        }
    }
}
