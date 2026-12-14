using System.Diagnostics;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ExamNotebook;

internal sealed class MainWindow : Form
{
    readonly Layout layout;
    readonly Backend backend = new();
    readonly CancellationTokenSource startup = new(TimeSpan.FromSeconds(60));
    readonly WebView2 view = new() { Dock = DockStyle.Fill, Visible = false, AllowExternalDrop = false };
    readonly Label status = new() { AutoSize = true, Text = "正在打开本地工作区…", Margin = new(0, 12, 0, 12) };
    readonly FlowLine activity = new() { Width = 292, Height = 4, Margin = new(0, 16, 0, 0) };
    readonly Button copy = new() { AutoSize = true, Text = "复制诊断信息", Visible = false };
    readonly FlowLayoutPanel splash = new() { AutoSize = true, WrapContents = false, FlowDirection = FlowDirection.TopDown };
    readonly Action<Uri> open;
    readonly Func<string, string?> save;
    bool checking, closing, closed, opened, failed;
    int downloads;

    public MainWindow(Layout layout, Action<Uri>? external = null, Func<string, string?>? selectFile = null)
    {
        this.layout = layout;
        open = external ?? (uri => Process.Start(new ProcessStartInfo(uri.OriginalString) { UseShellExecute = true }));
        save = selectFile ?? ChooseFile;
#if C31_PREVIEW
        Text = "ExamNotebook · C3.1 开发体验版";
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
        Shown += async (_, _) => await Start();
        FormClosing += ConfirmClose;
    }

    public void Restore()
    {
        if (closing || IsDisposed) return;
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Show();
        Activate();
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
            stage = "本地服务启动失败，请检查工作区路径、写入权限及 Python 依赖。";
            status.Text = "正在启动本地服务并检查数据目录…";
            var origin = await backend.StartAsync(layout, startup.Token);
            backend.Exited += () =>
            {
                if (IsHandleCreated) BeginInvoke(() =>
                {
                    if (!closing && !failed) Failure("本地服务已中断，请重新启动工作台。", "STOP");
                });
            };
            stage = "无法初始化 WebView2，请检查运行时和用户目录权限。";
            status.Text = "正在初始化阅读窗口…";
            var env = await CoreWebView2Environment.CreateAsync(null, layout.CommittedProfile()).WaitAsync(startup.Token);
            await view.EnsureCoreWebView2Async(env).WaitAsync(startup.Token);
            var core = view.CoreWebView2;
            Configure(core, origin);
            // javascript: anchors can execute without NavigationStarting. Keep
            // sandboxed preview frames separate from this top-document guard.
            await core.AddScriptToExecuteOnDocumentCreatedAsync("""
                if (window === window.top) {
                  Object.defineProperty(window, "__examNotebookDesktop", { value: true });
                  const guard = event => {
                    const a = event.composedPath().find(n => n instanceof HTMLAnchorElement);
                    if (a && !['http:', 'https:', 'obsidian:'].includes(a.protocol) &&
                        !(a.protocol === 'blob:' && a.hasAttribute('download'))) {
                      event.preventDefault();
                      event.stopImmediatePropagation();
                    }
                  };
                  addEventListener('click', guard, true);
                  addEventListener('auxclick', guard, true);
                }
                """).WaitAsync(startup.Token);
            stage = "工作台页面加载失败，请检查前端构建。";
            var ready = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            void Loaded(object? sender, CoreWebView2NavigationCompletedEventArgs args) => ready.TrySetResult(args.IsSuccess);
            core.NavigationCompleted += Loaded;
            status.Text = "正在载入工作台…";
            core.Navigate(origin.AbsoluteUri);
            if (!await ready.Task.WaitAsync(startup.Token) || !Links.Workspace(origin, core.Source))
                throw new InvalidDataException();
            core.NavigationCompleted -= Loaded;
            if (failed || closing) return;
            opened = true;
            view.Visible = true;
            view.BringToFront();
            splash.Visible = false;
            view.Focus();
        }
        catch (Exception error) when (!closing)
        {
            Failure(stage, error.HResult.ToString("X8"));
            await backend.StopAsync();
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
        try { open(external); }
        catch (Exception) { MessageBox.Show(this, "无法打开链接，请检查默认浏览器或 Obsidian 是否已安装。", Text); }
    }

    void Configure(CoreWebView2 core, Uri origin)
    {
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsWebMessageEnabled = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsBuiltInErrorPageEnabled = false;
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.NavigationStarting += (_, e) =>
        {
            if (!failed && Links.Workspace(origin, e.Uri)) return;
            e.Cancel = true;
            if (!failed && e.IsUserInitiated && !e.IsRedirected && Links.Workspace(origin, core.Source))
                OpenExternal(origin, e.Uri);
        };
        core.NewWindowRequested += (_, e) =>
        {
            e.Handled = true;
            if (!failed && e.IsUserInitiated && Links.Workspace(origin, e.OriginalSourceFrameInfo?.Source))
                OpenExternal(origin, e.Uri);
        };
        core.LaunchingExternalUriScheme += (_, e) => e.Cancel = true;
        core.DownloadStarting += (_, e) =>
        {
            var deferral = e.GetDeferral();
            e.Handled = true;
            // Defer native modal UI until after the WebView callback has returned.
            BeginInvoke(() =>
            {
                try
                {
                    var op = e.DownloadOperation;
                    if (closing || !Links.Workspace(origin, core.Source) || !Links.Download(origin, op.Uri) ||
                        save(Path.GetFileName(e.ResultFilePath)) is not string path)
                    {
                        e.Cancel = true;
                        return;
                    }
                    e.ResultFilePath = path;
                    downloads++;
                    void Finished(object? sender, object args)
                    {
                        if (op.State == CoreWebView2DownloadState.InProgress) return;
                        op.StateChanged -= Finished;
                        downloads--;
                        if (!closing && op.State != CoreWebView2DownloadState.Completed)
                            MessageBox.Show(this, "下载未完成，请重新导出。", Text);
                    }
                    op.StateChanged += Finished;
                }
                catch (Exception) { e.Cancel = true; }
                finally { deferral.Complete(); }
            });
        };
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
            var flags = await view.CoreWebView2.ExecuteScriptAsync("window.__examNotebookDrafts")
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
        if (checking) return;
        checking = true;
        await Task.Yield();
        var warning = await Warning();
        if (downloads > 0) warning += "仍有文件正在下载。";
        if (warning != null && MessageBox.Show(this, warning + "\n仍要关闭并放弃未保存的内容吗？", Text,
            MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
        {
            checking = false;
            return;
        }
        closing = true;
        startup.Cancel();
        view.Dispose();
        status.Text = "正在关闭本地服务…";
        splash.Visible = true;
        try { await backend.StopAsync(); }
        finally { closed = true; Close(); }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) { backend.Dispose(); startup.Dispose(); }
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
