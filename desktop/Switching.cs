using Microsoft.Web.WebView2.Core;
using System.Text.Json;
using Stage = ExamNotebook.PersonalStartup.Stage;
using Fault = ExamNotebook.PersonalStartup.Failure;
using Status = Microsoft.Web.WebView2.Core.CoreWebView2WebErrorStatus;

namespace ExamNotebook;

internal sealed partial class MainWindow
{
    readonly PersonalHost host;
    internal NotifyIcon Tray => tray;
    readonly NotifyIcon tray = new();
    readonly bool managed = Environment.GetEnvironmentVariable("EXAM_DESKTOP_GATEWAY") == null;
    readonly string settingsFile = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA")!,
        "ExamNotebook", "desktop", "host-mode.json");
    Backend? backend, gateway, subscriptionOwner;
    internal bool SubscriptionOwnerRunning => subscriptionOwner?.Alive == true;
    Uri origin = new("about:blank");
    HostMode mode = new();
    bool quit, switching, skipped, temporaryLocal;
    Stage stage;
    Status? navigationError;
    ulong navigation;
    string? document;
    CancellationTokenSource? consent;
    internal Func<string, bool>? ConfirmCommand;
    internal Func<Layout, Action<Uri>, CancellationToken, Task<bool>> RequestConsent = DesktopCommands.Login;
    bool confirming;
    CancellationTokenSource? interrupt;
    bool Alive => backend?.Alive == true && (origin.Scheme == "http" && gateway == null || gateway?.Alive == true);
    bool Trusted(string source) => managed && !closing && !failed && Alive && document != null &&
        Links.Workspace(origin, source) && Links.Workspace(origin, view.CoreWebView2.Source);

    sealed class TrayRenderer : ToolStripSystemRenderer
    {
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e) { }
        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            if (e.Item.Selected && e.Item.Enabled)
            {
                using var brush = new SolidBrush(Color.FromArgb(238, 240, 244));
                g.FillRoundedRectangle(brush, new Rectangle(1, 1, e.Item.Width-2, e.Item.Height-2), new Size(6, 6));
            }
            if (e.Item == e.ToolStrip?.Items[1] || e.Item == e.ToolStrip?.Items[^1])
                g.DrawLine(Pens.Gainsboro, 6, 0, e.Item.Width-6, 0);
        }
        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            e.TextColor = e.Item.Enabled ? Color.FromArgb(35,36,40) : Color.DimGray;
            base.OnRenderItemText(e);
        }
    }

    void SetupTray(bool minimized)
    {
        if (minimized) { WindowState = FormWindowState.Minimized; ShowInTaskbar = false; }
        tray.Icon = Icon ?? SystemIcons.Application;
        tray.Text = Text;
        tray.MouseClick += (_, e) => { if (e.Button == MouseButtons.Left) Restore(); };
        tray.MouseDoubleClick += (_, e) => { if (e.Button == MouseButtons.Left) Restore(); };
        var menu = new ContextMenuStrip {
            ShowImageMargin = false, ShowCheckMargin = false, BackColor = Color.White,
            ForeColor = Color.FromArgb(35, 36, 40), Font = new Font("Microsoft YaHei UI", 10),
            Renderer = new TrayRenderer(), Padding = new Padding(6)
        };
        tray.ContextMenuStrip = menu;
        var items = tray.ContextMenuStrip.Items;
        var state = items.Add("");
        state.Enabled = false;
        items.Add("打开 ExamNotebook", null, (_, _) => Restore());
        var copyUrl = items.Add("复制手机网址", null, (_, _) => CopyUrl());
        var toggle = items.Add("", null, async (_, _) => await Switch(mode with { Mode = mode.Online && !failed ? "local" : "personal" }));
        var local = items.Add("重试单机", null, async (_, _) => await Switch(mode with { Mode = "local" }));
        items.Add("完全退出", null, (_, _) => { quit = true; Close(); });
        foreach (ToolStripItem item in items)
            item.Padding = new Padding(10, 6, 10, 6);
        menu.SizeChanged += (_, _) => {
            if (menu.Width < 18 || menu.Height < 18) return;
            using var path = new System.Drawing.Drawing2D.GraphicsPath();
            path.AddRoundedRectangle(new Rectangle(0, 0, menu.Width, menu.Height), new Size(9, 9));
            var previousRegion = menu.Region;
            menu.Region = new Region(path);
            previousRegion?.Dispose();
        };
        tray.ContextMenuStrip.Opening += (_, _) =>
        {
            state.Text = switching ? "正在切换…" : failed ? "服务中断" :
                !managed ? "外部网关" : mode.Online ? "个人联网 · " + origin.AbsoluteUri : "单机";
            copyUrl.Visible = mode.Online && Alive && !switching;
            toggle.Visible = managed;
            toggle.Enabled = !switching && view.CoreWebView2 != null;
            toggle.Text = mode.Online && !failed ? "切回单机" : "开启个人联网";
            local.Visible = managed && failed && !switching && view.CoreWebView2 != null;
        };
    }

    void CopyUrl()
    {
        try { if (mode.Online && Alive) Clipboard.SetText(origin.AbsoluteUri); }
        catch { Notice("剪贴板不可用，请手动复制网址。"); }
    }

    internal Action<string>? Diagnostic;
    void Notice(string message)
    {
        if (Diagnostic != null) { Diagnostic(message); return; }
        if (Visible) MessageBox.Show(this, message, Text);
        else tray.ShowBalloonTip(5000, Text, message, ToolTipIcon.Info);
    }

    string Password() => Password(false);
    string Password(bool reset)
    {
        Restore();
        using var dialog = new Form { Text = reset ? "重置远程访问密码" : "设置远程访问密码", StartPosition = FormStartPosition.CenterParent,
            FormBorderStyle = FormBorderStyle.FixedDialog, ClientSize = new(440, 260), Font = Font,
            MinimizeBox = false, MaximizeBox = false };
        var first = new TextBox { Left = 16, Top = 116, Width = 404, UseSystemPasswordChar = true };
        var second = new TextBox { Left = 16, Top = 156, Width = 404, UseSystemPasswordChar = true };
        var ok = new Button { Left = 300, Top = 204, Width = 120, Height = 36, Text = reset ? "重置密码" : "设置密码", Enabled = false,
            DialogResult = DialogResult.OK };
        void ValidateInput(object? sender, EventArgs e) =>
            ok.Enabled = first.Text == second.Text && first.Text.EnumerateRunes().Count() is >= 15 and <= 256;
        first.TextChanged += ValidateInput;
        second.TextChanged += ValidateInput;
        dialog.Controls.AddRange([new Label { Left = 16, Top = 12, Width = 408, Height = 72,
            Text = "此密码仅保护手机和平板远程访问，不加密电脑本地资料。忘记时可在电脑“设置 → 工作区与账号”免旧密码重置，重置后其他设备需重新登录。" },
            new Label { Text = "请输入两次相同的密码（15–256 个可打印字符）", AutoSize = true,
            Left = 16, Top = 84 }, first, second, ok]);
        dialog.AcceptButton = ok;
        if (dialog.ShowDialog(this) != DialogResult.OK) throw new HostError("已取消设置密码。");
        return first.Text;
    }

    async void DocumentReady(object? sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (closing || !managed || !e.IsSuccess || navigation != e.NavigationId || !Alive ||
            !Links.Workspace(origin, view.CoreWebView2.Source)) return;
        document = Guid.NewGuid().ToString("N");
        try
        {
            var state = JsonSerializer.Serialize(new { id = document, online = gateway != null,
                url = gateway == null ? "" : origin.AbsoluteUri, proxy = mode.AllowSystemProxy,
                codex = mode.AllowLocalCodex, tray = mode.MinimizeToTray });
            await view.CoreWebView2.ExecuteScriptAsync(
                $"if(window===top && !window.__examExternalWorkspace && location.pathname==='/' && !location.search && location.origin === '{origin.GetLeftPart(UriPartial.Authority)}') {{if(!('__examNotebookDesktop' in window)) Object.defineProperty(window,'__examNotebookDesktop',{{value:true}});window.__examHost={state};window.dispatchEvent(new Event('exam-host'))}}");
        }
        catch { if (navigation == e.NavigationId) document = null; }
    }

    void Receive(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (switching || checking || confirming || consent != null || !Trusted(e.Source)) return;
        var source = e.Source;
        var stamp = document;
        string? command;
        try
        {
            command = DesktopCommands.Read(origin, view.CoreWebView2.Source, source, stamp,
                e.TryGetWebMessageAsString(), mode.Online && gateway != null, mode.AllowLocalCodex);
        }
        catch { return; }
        if (command == null) return;
        bool Current() => !switching && !checking && !confirming && stamp == document &&
            Trusted(source) && view.CoreWebView2.Source == source;
        BeginInvoke(async () =>
        {
            if (!Current() || consent != null) return;
            async Task<bool> LocalDocument() => Current() && managed &&
                (mode.Online ? gateway != null : gateway == null && origin.IsLoopback) &&
                await view.CoreWebView2.ExecuteScriptAsync(
                    $"window === top && !window.__examExternalWorkspace && window.__examHost?.id === '{stamp}'")
                    .WaitAsync(TimeSpan.FromSeconds(3)) == "true" && Current();
            if (command.Split(':') is ["catalog" or "verify", var ticket])
            {
                var worker = backend;
                try
                {
                    if (!await LocalDocument() || !mode.Online || !mode.AllowLocalCodex ||
                        worker == null || worker != backend || consent != null) return;
                    bool ok;
                    try { ok = await worker.Catalog(command); }
                    catch { ok = false; }
                    if (worker != backend || !await LocalDocument() || consent != null) return;
                    var result = ok ? "ok" : "error";
                    await view.CoreWebView2.ExecuteScriptAsync(
                        $"if (window === top && !window.__examExternalWorkspace && window.__examHost?.id === '{stamp}') " +
                        $"window.dispatchEvent(new CustomEvent('exam-directory', {{detail:'{command}:{result}'}}))");
                }
                catch { /* Navigation or shutdown invalidated this document. */ }
                return;
            }
            if (command.Split(':') is ["openSourceLocal" or "syncSourceLocal", var localTicket, _, _])
            {
                var worker = backend;
                try
                {
                    if (!await LocalDocument() || !mode.Online || worker == null || worker != backend || consent != null) return;
                    string? rawJson;
                    try { rawJson = await worker.SourceLocal(command); }
                    catch { rawJson = null; }
                    if (worker != backend || !await LocalDocument() || consent != null) return;
                    string safeDetail;
                    try
                    {
                        using var parsed = JsonDocument.Parse(rawJson ?? "");
                        safeDetail = JsonSerializer.Serialize(parsed.RootElement);
                    }
                    catch
                    {
                        safeDetail = JsonSerializer.Serialize(new { ticket = localTicket, ok = false, code = "local_bridge_error" });
                    }
                    await view.CoreWebView2.ExecuteScriptAsync(
                        $"if (window === top && !window.__examExternalWorkspace && window.__examHost?.id === '{stamp}') " +
                        $"window.dispatchEvent(new CustomEvent('exam-source-local', {{detail:{safeDetail}}}))");
                }
                catch { /* Navigation or shutdown invalidated this document. */ }
                return;
            }
            if (command == "reset-password")
            {
                try { if (!await LocalDocument() || consent != null) return; }
                catch { return; }
            }
            if (DesktopCommands.Question(command, mode) is string question)
            {
                confirming = true;
                try
                {
                    if (!(ConfirmCommand?.Invoke(question) ?? (MessageBox.Show(this, question, Text,
                        MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes))) return;
                }
                finally { confirming = false; }
                if (!Current()) return;
            }
            if (command == "reset-password")
            {
                using var pending = consent = new();
                try
                {
                    // Closing either native dialog returns focus to WebView and may
                    // trigger /auth/me. Recheck idle/drafts after that read settles.
                    async Task<bool> ReadyForPassword()
                    {
                        for (int attempt = 0; attempt < 20; attempt++)
                        {
                            if (!await LocalDocument()) return false;
                            try { await Guard(); return await LocalDocument(); }
                            catch (HostError) { await Task.Delay(100); }
                        }
                        throw new HostError("未重置密码。请保存草稿、等待请求和下载完成后重试。");
                    }
                    if (!await ReadyForPassword()) return;
                    confirming = true;
                    string value;
                    try { value = Password(true); }
                    finally { confirming = false; }
                    if (!await LocalDocument()) return;
                    await host.ResetPassword(mode, value, ReadyForPassword);
                    if (!Current()) return;
                    if (mode.Online) view.CoreWebView2.Reload();
                    Notice("远程访问密码已重置。请使用新密码重新登录。");
                }
                catch (HostError error) { if (Current()) Notice(error.Message); }
                catch { if (Current()) Notice("无法确认重置结果，请重新登录核对。"); }
                finally { consent = null; }
                return;
            }
            if (command == "login")
            {
                using var pending = consent = new(TimeSpan.FromMinutes(11));
                try
                {
                    var ok = await RequestConsent(layout, link =>
                    {
                        if (!Current()) throw new OperationCanceledException();
                        open(link);
                    }, pending.Token);
                    if (!Current()) return;
                    if (ok) await view.CoreWebView2.ExecuteScriptAsync(
                        $"if (window.__examHost?.id === '{stamp}') window.dispatchEvent(new Event('exam-consent-complete'))");
                    if (Current()) Notice(ok ? "Codex 订阅登录成功。" : "未完成订阅授权，请检查网络和原登录账号。");
                }
                catch { if (Current()) Notice("无法完成订阅登录，请在电脑端重试。"); }
                finally { consent = null; }
                return;
            }
            if (command == "logs" && ((mode.Online && gateway != null) || (gateway == null && !mode.Online && origin.IsLoopback)))
            {
                try
                {
                    if (!await LocalDocument() || consent != null) return;
                    var root = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA")!, "ExamNotebook-PersonalCloud");
                    var logs = Path.Combine(root, "logs");
                    if (!Directory.Exists(logs) || new DirectoryInfo(root).LinkTarget != null ||
                        new DirectoryInfo(logs).LinkTarget != null) { Notice("暂无本机日志目录。"); return; }
                    System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(logs) { UseShellExecute = true });
                }
                catch { Notice("无法打开日志目录。"); }
                return;
            }
            if (command == "copy") { CopyUrl(); return; }
            var next = command switch
            {
                "local" => mode with { Mode = "local" },
                "mode" => mode with { Mode = mode.Online ? "local" : "personal" },
                "tray" => mode with { MinimizeToTray = !mode.MinimizeToTray },
                "proxy" => mode with { AllowSystemProxy = !mode.AllowSystemProxy },
                "codex" => mode with { AllowLocalCodex = !mode.AllowLocalCodex },
                _ => null
            };
            if (next != null) await Switch(next, requestDocument: stamp, settings: command == "local");
        });
    }

    async Task Guard(bool detach = false)
    {
        if (!opened) return;
        var stamp = document;
        if (downloads != 0 || (stamp == null && !failed) ||
            await view.CoreWebView2.ExecuteScriptAsync($"window.__examCanSwitch?.({Bool(detach)}) === true")
                .WaitAsync(TimeSpan.FromSeconds(3)) != "true" || stamp != document)
            throw new HostError("已取消切换。请先保存草稿、完成请求和下载，或从外部工作区返回本机。");
    }

    Task shutdown = Task.CompletedTask;
    Task StopServices() => shutdown.IsCompleted ? shutdown = StopOwned() : shutdown;

    async Task StopOwned()
    {
        document = null;
        consent?.Cancel();
        var old = new[] { gateway, backend, subscriptionOwner };
        gateway = backend = subscriptionOwner = null;
        foreach (var service in old)
        {
            if (service == null) continue;
            try { await service.StopAsync(); }
            catch { /* Dispose closes only this job. New writers must still acquire the workspace lock. */ }
            finally { service.Dispose(); }
        }
    }

    void Watch(Backend service)
    {
        service.Exited += () =>
        {
            if (!IsHandleCreated || closing) return;
            BeginInvoke(() =>
            {
                if (!closing && !switching && !failed && (service == backend || service == gateway))
                {
                    document = null;
                    failed = true;
                    _ = StopServices();
                    Notice("服务已中断。请先复制未保存的内容，再通过托盘重试。");
                }
            });
        };
    }

    async Task Launch(HostMode target, Endpoint? endpoint, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        failed = false;
        stage = endpoint == null ? Stage.Local : Stage.Worker;
        backend = new();
        Watch(backend);
        if (endpoint == null) origin = await backend.StartAsync(layout, token);
        else
        {
            await host.Start(backend, "worker", endpoint, target, token);
            stage = Stage.Gateway;
            gateway = new();
            Watch(gateway);
            await host.Start(gateway, "gateway", endpoint, target, token);
            origin = endpoint.Origin;
            if (managed && target.AllowLocalCodex)
            {
                // Separate owned job, without the gateway/worker environment,
                // workspace access or a request channel from either process.
                subscriptionOwner = new();
                await subscriptionOwner.Launch(layout, ["maintain-subscription"]);
            }
        }
        stage = Stage.Navigation;
        mode = target;
        var core = view.CoreWebView2;
        var ready = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        void Loaded(object? sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            if (navigation != e.NavigationId || ready.Task.IsCompleted) return;
            if (!e.IsSuccess) navigationError = e.WebErrorStatus;
            ready.TrySetResult(e.IsSuccess);
        }
        core.NavigationCompleted += Loaded;
        try
        {
            core.Navigate(origin.AbsoluteUri);
            if (!await ready.Task.WaitAsync(token))
                throw new HostError(PersonalStartup.Navigation(navigationError ?? Status.Unknown));
            if (!Alive || !Links.Workspace(origin, core.Source))
                throw new InvalidDataException();
        }
        finally { core.NavigationCompleted -= Loaded; }
        opened = true;
        view.Visible = true;
        view.BringToFront();
        splash.Visible = false;
        view.Focus();
    }

    async Task Switch(HostMode target, bool initial = false, string? requestDocument = null, bool settings = false)
    {
        if (switching || checking || closing || confirming) return;
        if (consent != null) { Notice("请先完成订阅登录或刷新页面取消登录。"); return; }
        switching = true;
        skipped = false;
        navigationError = null;
        stage = Stage.Prepare;
        bool detecting = false;
        var title = Text;
        using var cancel = interrupt = new();
        var previous = initial ? target : mode;
        var detached = initial || !opened;
        try
        {
            view.Enabled = false;
            await shutdown;
            await Guard();
            if (requestDocument != null && requestDocument != document) return;
            if (!initial && !failed && target.Online == mode.Online &&
                (!mode.Online || (target with { MinimizeToTray = mode.MinimizeToTray }) == mode))
            {
                stage = Stage.Preference;
                target.Preference(temporaryLocal).Save(settingsFile);
                mode = target;
                await view.CoreWebView2.ExecuteScriptAsync(
                    $"Object.assign(window.__examHost,{{tray:{Bool(mode.MinimizeToTray)},proxy:{Bool(mode.AllowSystemProxy)},codex:{Bool(mode.AllowLocalCodex)}}});window.dispatchEvent(new Event('exam-host'))");
                return;
            }
            Endpoint? endpoint = null;
            if (target.Online)
            {
                status.Text = "正在检查 Tailscale 和证书…";
                Text = "ExamNotebook · " + status.Text;
                if (initial)
                {
                    detecting = true;
                    skip.Visible = true;
                    try
                    {
                        endpoint = await PersonalStartup.Detect(backgroundStart, cancel,
                            connected => host.Prepare(target, false, Password, cancel.Token, connected),
                            () =>
                            {
                                detecting = false;
                                skip.Visible = false;
                                status.Text = "Tailscale 已连接，正在检查证书和账号…";
                            });
                        detecting = false;
                    }
                    finally { skip.Visible = false; }
                }
                else
                {
                    cancel.CancelAfter(TimeSpan.FromSeconds(65));
                    endpoint = await host.Prepare(target, gateway != null && Alive, Password, cancel.Token);
                }
            }
            cancel.Token.ThrowIfCancellationRequested();
            if (requestDocument != null && requestDocument != document) return;
            await Guard(true);
            opened = false;
            view.Visible = false;
            splash.Visible = true;
            status.Text = "正在交接工作区…";
            detached = true;
            await StopServices();
            cancel.CancelAfter(TimeSpan.FromSeconds(65));
            await Launch(target, endpoint, cancel.Token);
            if (settings && gateway == null && Alive && Links.Workspace(origin, view.CoreWebView2.Source))
                await view.CoreWebView2.ExecuteScriptAsync(
                    "window.__examOpenModelSettings=true;window.dispatchEvent(new Event('exam-local-settings'))");
            temporaryLocal = false;
            stage = Stage.Preference;
            if (!initial)
            {
                try { target.Save(settingsFile); }
                catch when (!target.Online)
                {
                    Notice("已切回单机，但无法写入偏好。重启前请检查配置目录权限。");
                }
            }
        }
        catch (Exception error)
        {
            var fault = skipped ? Fault.Skip : cancel.IsCancellationRequested ? Fault.Timeout : error switch
            {
                HostError known => known.Code,
                System.Net.Sockets.SocketException => Fault.Dns,
                HttpRequestException http => http.HttpRequestError switch
                {
                    HttpRequestError.SecureConnectionError => Fault.Tls,
                    HttpRequestError.NameResolutionError => Fault.Dns,
                    _ => Fault.Connection
                },
                _ => Fault.Error
            };
            if (target.Online && !quit) PersonalStartup.Log(host.Root, stage, fault, navigationError);
            var reason = fault switch
            {
                Fault.Skip => "已跳过 Tailscale 检查。",
                Fault.Offline when initial => "Tailscale 离线。",
                Fault.Timeout when detecting => "Tailscale 离线或检测超时。",
                Fault.Timeout => stage == Stage.Navigation ? "工作区页面加载超时，请检查代理绕过规则。" :
                    stage == Stage.Gateway ? "个人网关启动或健康检查超时。" : "服务准备超时，请重试。",
                Fault.Dns => "个人网关 DNS 解析失败，请检查 MagicDNS。",
                Fault.Connection => "个人网关健康检查无法连接，请检查端口和防火墙。",
                Fault.Tls when error is HttpRequestException => "个人网关 HTTPS 校验失败，请检查证书和信任链。",
                _ when error is HostError => error.Message,
                _ when stage == Stage.Preference => "无法写入桌面偏好，请检查配置目录权限。",
                _ => "请检查工作区独占锁、配置权限、端口、DNS 和 HTTPS 证书。"
            };
            if (detached)
            {
                await StopServices();
                opened = false;
                mode = previous with { Mode = "local" };
                if (quit) return;
                try
                {
                    if (initial && !target.Online) throw new InvalidOperationException();
                    using var recovery = new CancellationTokenSource(TimeSpan.FromSeconds(60));
                    await Launch(mode, null, recovery.Token);
                    temporaryLocal = previous.Online || temporaryLocal;
                    reason += temporaryLocal ? " 已暂以单机打开，Tailscale 上线后可通过托盘或“工作区与账号”切回个人联网。" : " 已回到单机。";
                }
                catch
                {
                    await StopServices();
                    if (target.Online) PersonalStartup.Log(host.Root, Stage.Recovery, Fault.Error);
                    Failure(reason + " 单机启动也未成功，请从托盘重试。", "HOST");
                    return;
                }
            }
            if (!quit) Notice(reason);
        }
        finally
        {
            Text = title;
            view.Enabled = true;
            if (opened && ContainsFocus && view.CanFocus) view.Focus();
            switching = false;
            interrupt = null;
            if (quit) BeginInvoke(Close);
        }
    }

    static string Bool(bool value) => value ? "true" : "false";
}
