using System.Diagnostics;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ExamNotebook;

internal sealed partial class MainWindow : Form
{
    readonly Layout layout;

    readonly CancellationTokenSource startup = new(TimeSpan.FromSeconds(60));
    internal WebView2 Browser => view;
    readonly WebView2 view = new() { Dock = DockStyle.Fill, Visible = false, AllowExternalDrop = true };
    readonly Label status = new() { AutoSize = true, Text = "正在打开本地工作区…", Margin = new(0, 12, 0, 12) };
    readonly FlowLine activity = new() { Width = 292, Height = 4, Margin = new(0, 16, 0, 0) };
    readonly bool backgroundStart;
    readonly Button skip = new() { AutoSize = true, Text = "直接以单机打开", Visible = false };
    readonly Button copy = new() { AutoSize = true, Text = "复制诊断信息", Visible = false };
    readonly FlowLayoutPanel splash = new() { AutoSize = true, WrapContents = false, FlowDirection = FlowDirection.TopDown };
    readonly Action<Uri> open;
    readonly Func<string, string?> save;
    bool checking, closing, closed, opened, failed;
    int downloads;

    public MainWindow(Layout layout, Action<Uri>? external = null, Func<string, string?>? selectFile = null, bool minimized = false, PersonalHost? personal = null)
    {
        this.layout = layout;
        backgroundStart = minimized;
        skip.Click += (_, _) =>
        {
            if (!skip.Visible || interrupt == null) return;
            skipped = true;
            skip.Visible = false;
            interrupt.Cancel();
        };
        open = external ?? (uri => Process.Start(new ProcessStartInfo(uri.OriginalString) { UseShellExecute = true }));
        save = selectFile ?? ChooseFile;
#if C31_PREVIEW
        using var version = typeof(MainWindow).Assembly.GetManifestResourceStream("version.json")!;
        Text = "ExamNotebook v" + System.Text.Json.JsonSerializer.Deserialize<string>(version);
#else
        Text = "ExamNotebook";
#endif
        // Read the PE resource directly. The shell association may be cached, and
        // its small icon is not suitable for the high-DPI launch screen.
        Icon = Icon.ExtractIcon(Application.ExecutablePath, 0, SystemInformation.IconSize.Width)
            ?? Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        using var launchIcon = Icon.ExtractIcon(Application.ExecutablePath, 0, 96);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(250, 251, 250);
        Font = new Font("Microsoft YaHei UI", 10);
        MinimumSize = new Size(760, 540);
        var area = Screen.PrimaryScreen!.WorkingArea;
        Size = new Size(Math.Min(1360, area.Width - 60), Math.Min(900, area.Height - 60));
        var brand = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = Padding.Empty };
        brand.Controls.Add(new PictureBox { Image = (launchIcon ?? Icon)?.ToBitmap(), Size = new Size(42, 42),
            SizeMode = PictureBoxSizeMode.Zoom, Margin = new(0, 2, 10, 0) });
        brand.Controls.Add(new Label { Text = "ExamNotebook", AutoSize = true, ForeColor = Color.FromArgb(16, 99, 87),
            Font = new Font("Segoe UI", 21, FontStyle.Bold), Margin = Padding.Empty });
        splash.Controls.Add(brand);
        splash.Controls.Add(activity);
        status.ForeColor = Color.FromArgb(57, 84, 77);
        splash.Controls.Add(status);
        splash.Controls.Add(skip);
        splash.Controls.Add(copy);
        Controls.Add(view);
        Controls.Add(splash);
        void Center() => splash.Location = new((ClientSize.Width - splash.Width) / 2, (ClientSize.Height - splash.Height) / 2);
        Resize += (_, _) => Center();
        splash.SizeChanged += (_, _) => Center();
        Center();
        copy.Click += (_, _) =>
        {
            try { Clipboard.SetText(Text + Environment.NewLine + status.Text); }
            catch (Exception) { MessageBox.Show(this, "剪贴板不可用，请手动记录诊断编号。", Text); }
        };
        host = personal ?? new PersonalHost(layout);
        var launchSize = Size;
        SetupTray(minimized);
        Shown += async (_, _) =>
        {
            if (minimized)
            {
                // A hidden iconic HWND still has the taskbar icon's coordinates.
                // Finish the taskbar handle change before creating WebView2.
                Hide();
                WindowState = FormWindowState.Normal;
                ShowInTaskbar = true;
                Size = launchSize;
                CenterToScreen();
            }
            tray.Visible = true;
            await Start();
        };
        FormClosing += ConfirmClose;
    }

    public void Restore()
    {
        if (closing || IsDisposed) return;
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Show();
        Activate();
        if (view.CanFocus) view.Focus();
    }

    async Task Start()
    {
        var stage = "请检查程序目录、Python 环境及前端构建。";
        try
        {
            stage = "未找到 Python。请检查项目虚拟环境 .venv。";
            if (!File.Exists(layout.Python)) throw new FileNotFoundException();
            stage = "未找到桌面后端。请将开发版保留在完整项目中。";
            if (!File.Exists(Path.Combine(layout.Root, "desktop/sidecar.py")) ||
                !File.Exists(Path.Combine(layout.Root, "backend/app.py"))) throw new FileNotFoundException();
            stage = "未找到工作台页面。请重新构建 frontend/dist。";
            if (!File.Exists(Path.Combine(layout.Root, "frontend/dist/index.html"))) throw new FileNotFoundException();
            stage = "请安装或修复 Microsoft Edge WebView2 Evergreen 运行时。\nhttps://developer.microsoft.com/microsoft-edge/webview2/";
            _ = CoreWebView2Environment.GetAvailableBrowserVersionString();
            stage = "无法初始化 WebView2，请检查运行时和用户目录权限。";
            status.Text = "正在初始化阅读窗口…";
            var env = await CoreWebView2Environment.CreateAsync(null, layout.CommittedProfile(), WebProxyOptions.Current()).WaitAsync(startup.Token);
            await view.EnsureCoreWebView2Async(env).WaitAsync(startup.Token);
            var core = view.CoreWebView2;
            Configure(core);
            // javascript: anchors can execute without NavigationStarting. Keep
            // sandboxed preview frames separate from this top-document guard.
            if (Environment.GetCommandLineArgs().Skip(1).FirstOrDefault() == "--dev")
                await core.AddScriptToExecuteOnDocumentCreatedAsync("if(window===top && location.hostname==='127.0.0.1') window.__examDevPreview=true");
            var managedDesktopFlag = managed ? "true" : "false";
            await core.AddScriptToExecuteOnDocumentCreatedAsync($$"""
                if (window === window.top) {
                  if ((location.protocol === "http:" && location.hostname === "127.0.0.1") ||
                      ({{managedDesktopFlag}} && location.protocol === "https:" && location.hostname.endsWith(".ts.net") && !window.__examExternalWorkspace))
                    Object.defineProperty(window, "__examNotebookDesktop", { value: true });
                  const guard = event => {
                    const a = event.composedPath().find(n => n instanceof HTMLAnchorElement);
                    if (a && !['http:', 'https:', 'obsidian:'].includes(a.protocol) &&
                        !(a.protocol === 'blob:' && a.hasAttribute('download'))) {
                      event.preventDefault();
                      event.stopImmediatePropagation();
                    }
                  };
                  // Cover startup before React loads, without swallowing app drop handlers.
                  const preventFileOpen = event => {
                    if (event.dataTransfer?.types.includes('Files')) event.preventDefault();
                  };
                  addEventListener('dragover', preventFileOpen, true);
                  addEventListener('drop', preventFileOpen, true);
                  addEventListener('click', guard, true);
                  addEventListener('auxclick', guard, true);
                }
                """).WaitAsync(startup.Token);
            await Switch(managed ? HostMode.Load(settingsFile) : new(), true);
        }
        catch (Exception error) when (!closing)
        {
            Failure(stage, error.HResult.ToString("X8"));
            await StopServices();
        }
        catch (Exception) when (closing) { }
    }

    void Failure(string text, string code)
    {
        if (closing) return;
        failed = true;
        activity.Visible = false;
        status.Text = $"{text}\n诊断编号  EN-{code}";
        copy.Visible = true;
        splash.Visible = true;
        view.Visible = false;
    }

    void OpenExternal(Uri origin, string url)
    {
        if (Links.External(origin, url) is not Uri external) return;
        if (gateway != null && external.Scheme is not ("https" or "http")) return;
        try { open(external); }
        catch (Exception) { MessageBox.Show(this, "无法打开链接，请检查默认浏览器或 Obsidian 是否已安装。", Text); }
    }

    void Configure(CoreWebView2 core)
    {
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsWebMessageEnabled = managed;
        ZoomPolicy.Apply(core.Settings);
        ZoomPolicy.ResetIfDrifted(view);
        view.ZoomFactorChanged += (_, _) => { if (!closing) ZoomPolicy.ResetIfDrifted(view); };
        core.ContentLoading += (_, _) => { if (!closing) ZoomPolicy.ResetIfDrifted(view); };
        core.NavigationCompleted += (_, _) => { if (!closing) ZoomPolicy.ResetIfDrifted(view); };
        core.WebMessageReceived += Receive;
        core.NavigationCompleted += DocumentReady;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsBuiltInErrorPageEnabled = false;
        core.Settings.AreDefaultContextMenusEnabled = true;
        core.ContextMenuRequested += (_, e) => ContextMenuPolicy.Apply(e);
        core.NavigationStarting += (_, e) =>
        {
            if (!failed && Alive && !e.IsRedirected && Links.Workspace(origin, e.Uri))
            {
                document = null;
                consent?.Cancel();
                navigation = e.NavigationId;
                return;
            }
            e.Cancel = true;
            if (!failed && Alive && !switching && e.IsUserInitiated && !e.IsRedirected && Links.Workspace(origin, core.Source))
                OpenExternal(origin, e.Uri);
        };
        core.NewWindowRequested += (_, e) =>
        {
            e.Handled = true;
            if (!failed && Alive && !switching && e.IsUserInitiated && Links.Workspace(origin, e.OriginalSourceFrameInfo?.Source))
                OpenExternal(origin, e.Uri);
        };
        core.LaunchingExternalUriScheme += (_, e) => e.Cancel = true;
        core.DownloadStarting += StartDownload;
    }

    string? ChooseFile(string name)
    {
        using var dialog = new SaveFileDialog { FileName = name, Title = "导出文件", OverwritePrompt = true, AddToRecent = false,
            RestoreDirectory = true, AddExtension = true, DefaultExt = Path.GetExtension(name).TrimStart('.') };
        return dialog.ShowDialog(this) == DialogResult.OK ? dialog.FileName : null;
    }

    async Task<string?> Warning()
    {
        if (!opened) return null;
        try
        {
            var flags = await view.CoreWebView2.ExecuteScriptAsync("window.__examNotebookDrafts ?? (window.__examCanSwitch?.() === true ? 0 : null)")
                .WaitAsync(TimeSpan.FromSeconds(2));
            return flags switch
            {
                "0" => null,
                "1" => "笔记有未保存的改动。",
                "2" => "资料有未保存的改动。",
                "3" => "笔记和资料都有未保存的改动。",
                _ => "无法确认草稿是否已保存。"
            };
        }
        catch (Exception) { return "无法确认草稿是否已保存。"; }
    }

    async void ConfirmClose(object? sender, FormClosingEventArgs e)
    {
        if (closed) return;
        e.Cancel = true;
        if (!quit && e.CloseReason == CloseReason.UserClosing && mode.Online && mode.MinimizeToTray && !failed) { Hide(); return; }
        if (switching) { quit = true; interrupt?.Cancel(); return; }
        if (checking) return;
        checking = true;
        await Task.Yield();
        var warning = await Warning();
        if (downloads > 0) warning += "仍有文件正在下载。";
        if (warning != null && MessageBox.Show(this, warning + "\n仍要关闭并放弃未保存的内容吗？", Text,
            MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
        {
            quit = checking = false;
            return;
        }
        closing = true;
        startup.Cancel();
        view.Dispose();
        status.Text = "正在关闭本地服务…";
        splash.Visible = true;
        try { await StopServices(); }
        finally { closed = true; Close(); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            tray.ContextMenuStrip?.Dispose();
            tray.Dispose();
            backend?.Dispose();
            gateway?.Dispose();
            subscriptionOwner?.Dispose();
            startup.Dispose();
        }
        base.Dispose(disposing);
    }
}

// Indeterminate activity only. Timing has no effect on startup or readiness.
internal sealed class FlowLine : Control
{
    readonly System.Windows.Forms.Timer animation = new() { Interval = 32 };

    public FlowLine()
    {
        DoubleBuffered = true;
        animation.Tick += (_, _) => Invalidate();
        VisibleChanged += (_, _) => animation.Enabled = Visible;
        animation.Start();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        e.Graphics.Clear(Color.FromArgb(217, 228, 223));
        var length = Width / 3;
        var x = (int)((Width + length) * (Environment.TickCount64 % 1450) / 1450) - length;
        using var color = new SolidBrush(Color.FromArgb(16, 99, 87));
        e.Graphics.FillRectangle(color, x, 0, length, Height);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) animation.Dispose();
        base.Dispose(disposing);
    }
}
