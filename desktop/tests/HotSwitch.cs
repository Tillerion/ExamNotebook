using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using Microsoft.Web.WebView2.Core;
using ExamNotebook;

internal sealed class HotSwitch : PersonalHost
{
    readonly Layout layout;
    HotSwitch(Layout plan) : base(plan) { layout = plan; }
    Endpoint? owned;
    int blockedPort;
    readonly string secret = Convert.ToHexString(RandomNumberGenerator.GetBytes(24));
    static int Port()
    {
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        return ((IPEndPoint)listener.LocalEndpoint).Port;
    }

    public override async Task<Endpoint> Prepare(HostMode mode, bool reconfigure, Func<string> password, CancellationToken token, Action? online = null)
    {
        if (reconfigure) return owned!;
        PrivateDirectories();
        var start = new ProcessStartInfo(layout.Python) { WorkingDirectory = layout.Root,
            RedirectStandardInput = true, UseShellExecute = false, CreateNoWindow = true };
        start.Environment["EXAM_CLOUD_ROOT"] = Path.Combine(start.Environment["LOCALAPPDATA"]!, "ExamNotebook-PersonalCloud");
        start.Environment["EXAMNOTEBOOK_CLOUD"] = "1";
        start.Environment["EXAM_CLOUD_PROFILE"] = "personal";
        start.ArgumentList.Add("-B");
        start.ArgumentList.Add("-c");
        start.ArgumentList.Add("from desktop.personal_host import account,ensure_first_key;from pathlib import Path;import os;c=Path(os.environ['LOCALAPPDATA'])/'ExamNotebook';ensure_first_key(c,c/'workspace');account()");
        using var process = Process.Start(start)!;
        await process.StandardInput.WriteLineAsync("\"" + secret + "\"");
        await process.WaitForExitAsync(token);
        if (process.ExitCode != 0) throw new InvalidDataException();
        return owned = new(new Uri($"http://127.0.0.1:{Port()}/"), null, blockedPort == 0 ? Port() : blockedPort);
    }

    public static void Run(string root, string output, string? python = null)
    {
        var temp = Directory.CreateTempSubdirectory("exam-host-").FullName;
        foreach (var key in Environment.GetEnvironmentVariables().Keys.Cast<string>()
            .Where(k => k.StartsWith("EXAM") || k.StartsWith("WEBVIEW2_")))
            Environment.SetEnvironmentVariable(key, null);
        Environment.SetEnvironmentVariable("LOCALAPPDATA", temp);
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1");
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0");
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW", "0");
        Environment.SetEnvironmentVariable("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "--no-first-run --disable-background-networking --proxy-server=127.0.0.1:1 --proxy-bypass-list=127.0.0.1;localhost");
        var plan = Layout.Resolve(["--dev", root]);
        if (python != null) plan = plan with { Python = python };
        Directory.CreateDirectory(plan.Config);

        Application.EnableVisualStyles();
        var host = new HotSwitch(plan);
        using var window = new MainWindow(plan, external: _ => throw new Exception("unexpected external URL"), personal: host) { StartPosition = FormStartPosition.Manual,
            Location = new Point(-5000, -5000), ShowInTaskbar = false, Size = new Size(1300, 860) };
        window.ConfirmCommand = _ => true;
        Console.WriteLine(temp);
        window.Shown += async (_, _) =>
        {
            try { await host.Exercise(window, output, python != null); }
            catch (Exception e) { Console.Error.WriteLine(e); Environment.Exit(1); }
        };
        Application.Run(window);
        host.CheckLock(false);
        Console.WriteLine("PASS tray exit and workspace release");
        if (python != null) return;
        new HostMode("personal", true, false, false).Save(Path.Combine(plan.Config, "desktop", "host-mode.json"));
        using var restored = new MainWindow(plan, minimized:true, personal:host);
        restored.Shown += async (_,_) =>
        {
            for (var i = 0; i < 240; i++)
            {
                await Task.Delay(200);
                if (restored.Browser.CoreWebView2 is not { } core ||
                    await core.ExecuteScriptAsync("window.__examHost?.online && window.__examNotebookDrafts === 0") != "true") continue;
                if (restored.Visible || !restored.Tray.Visible) Environment.Exit(2);
                Console.WriteLine("PASS minimized personal startup and cookie across restart");
                try { await host.ExerciseRestore(restored, core); }
                catch (Exception e) { Console.Error.WriteLine(e); Environment.Exit(4); }
                restored.Tray.ContextMenuStrip!.Items[^1].PerformClick();
                return;
            }
            Environment.Exit(3);
        };
        Application.Run(restored);
        host.CheckLock(false);
        Console.WriteLine("PASS personal tray exit and workspace release");
    }

    async Task ExerciseRestore(MainWindow window, CoreWebView2 core)
    {
        var handle = window.Handle;
        var stamp = await core.ExecuteScriptAsync("window.__examHost.id");
        using var http = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false })
            { Timeout = TimeSpan.FromSeconds(5) };
        var health = new Uri(owned!.Origin, "auth/health");
        const string settings = "!!document.querySelector('[role=tablist]')";
        for (var i = 0; i < 3; i++)
        {
            if (i == 0) window.Tray.ContextMenuStrip!.Items[1].PerformClick();
            else
                typeof(NotifyIcon).GetMethod(i == 1 ? "OnMouseClick" : "OnMouseDoubleClick", System.Reflection.BindingFlags.Instance |
                    System.Reflection.BindingFlags.NonPublic)!.Invoke(window.Tray,
                        [new MouseEventArgs(MouseButtons.Left, i, 0, 0, 0)]);
            await Task.Yield();
            var view = window.Browser;
            var page = view.RectangleToScreen(view.ClientRectangle);
            var visible = Rectangle.Intersect(page, Screen.FromControl(window).WorkingArea);
            if (!window.Visible || !window.ShowInTaskbar || window.WindowState == FormWindowState.Minimized ||
                !view.Visible || !view.Enabled || visible.Width < 600 || visible.Height < 400)
                throw new Exception($"workspace not usable: {window.Bounds}, page {page}, visible {visible}");
            if (window.Handle != handle || await core.ExecuteScriptAsync("window.__examHost.id") != stamp)
                throw new Exception("window or document replaced");
            using var response = await http.GetAsync(health);
            response.EnsureSuccessStatusCode();
            CheckLock(true);
            if (i == 0)
            {
                await core.ExecuteScriptAsync("[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='设置').click()");
                for (var attempt = 0; attempt < 50 && await core.ExecuteScriptAsync(settings) != "true"; attempt++)
                    await Task.Delay(100);
            }
            if (await core.ExecuteScriptAsync(settings) != "true")
                throw new Exception("settings did not open or survive hide");
            window.Close();
            if (window.Visible || window.IsDisposed) throw new Exception("close did not hide to tray");
            using var hidden = await http.GetAsync(health);
            hidden.EnsureSuccessStatusCode();
        }
        Console.WriteLine("PASS open menu, left click, double click, screen bounds, settings, same document, gateway and lock");
    }

    void CheckLock(bool held)
    {
        var start = new ProcessStartInfo(layout.Python) { WorkingDirectory = layout.Root,
            CreateNoWindow = true, UseShellExecute = false };
        start.ArgumentList.Add("-B");
        start.ArgumentList.Add("-c");
        start.ArgumentList.Add("""
            from backend.workspace.existing import instance_lock
            from backend.workspace.common import WorkspaceError
            from pathlib import Path
            import sys
            try:
                lock = instance_lock(Path(sys.argv[1]))
            except WorkspaceError as exc:
                if exc.code != 'workspace_busy': raise
                sys.exit(42)
            lock.release()
            """);
        start.ArgumentList.Add(Layout.ActivePath(layout.Config));
        using var check = Process.Start(start)!;
        if (!check.WaitForExit(5000) || check.ExitCode != (held ? 42 : 0))
            throw new Exception("workspace lock");
    }

    async Task Exercise(MainWindow window, string output, bool security)
    {
        var view = window.Browser;
        async Task Until(string expression)
        {
            for (int n = 0; n < 240; n++)
            {
                await Task.Delay(200);
                if (view.Visible && await view.CoreWebView2.ExecuteScriptAsync(expression) == "true") return;
            }
            if (view.Visible) Console.WriteLine(await view.CoreWebView2.ExecuteScriptAsync("document.body.innerText.slice(0,180)"));
            throw new TimeoutException(expression);
        }
        async Task Shot(string name)
        {
            await Task.Delay(500);
            using var outputFile = File.Create(Path.Combine(output, name + ".png"));
            await view.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, outputFile);
            Console.WriteLine("PASS " + name);
        }
        async Task Settings()
        {
            await Until("window.__examCanSwitch?.() === true && !!window.__examHost");
            await view.CoreWebView2.ExecuteScriptAsync("[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='设置').click()");
            await Until("!!document.querySelector('[role=tablist]')");
            await view.CoreWebView2.ExecuteScriptAsync("[...document.querySelectorAll('[role=tab]')].find(b=>b.textContent.includes('工作区与账号')).click()");
            await Until("!!document.querySelector('.sn-host-card')");
        }
        await Settings();
        CheckLock(true);
        await Shot("local");
        string diagnostic = "";
        window.Diagnostic = message => diagnostic = message;
        const string reset = "[...document.querySelectorAll('.sn-host-card button')].find(b=>b.textContent==='重置远程访问密码').click()";
        async Task<string> Reset()
        {
            window.ConfirmCommand = _ => true;
            await Until("window.__examCanSwitch?.() === true");
            var replacement = Convert.ToHexString(RandomNumberGenerator.GetBytes(24));
            using var fill = new System.Windows.Forms.Timer { Interval = 80 };
            fill.Tick += (_, _) =>
            {
                var dialog = Application.OpenForms.Cast<Form>().FirstOrDefault(f => f.Text == "重置远程访问密码");
                if (dialog == null) return;
                fill.Stop();
                using (var image = new Bitmap(dialog.Width, dialog.Height))
                {
                    dialog.DrawToBitmap(image, new Rectangle(Point.Empty, image.Size));
                    image.Save(Path.Combine(output, "reset-dialog.png"));
                }
                Console.WriteLine("PASS native reset fields visible");
                var fields = dialog.Controls.OfType<TextBox>().ToArray();
                if (fields.Length != 2 || fields.Any(field => !field.UseSystemPasswordChar))
                    throw new Exception("reset dialog");
                foreach (var field in fields) field.Text = replacement;
                dialog.Controls.OfType<Button>().Single().PerformClick();
            };
            diagnostic = "";
            fill.Start();
            await view.CoreWebView2.ExecuteScriptAsync(reset);
            for (int i = 0; i < 100 && diagnostic.Length == 0; i++) await Task.Delay(100);
            if (!diagnostic.Contains("已重置")) throw new Exception("reset feedback: " + diagnostic);
            return replacement;
        }
        await view.CoreWebView2.ExecuteScriptAsync("sessionStorage.setItem('sn.draft:test','preserve'); document.querySelector('.sn-host-card input').click()");
        await Until("window.__examCanSwitch() === false");
        await Task.Delay(300);
        if (!diagnostic.Contains("草稿") ||
            await view.CoreWebView2.ExecuteScriptAsync("sessionStorage.getItem('sn.draft:test') === 'preserve'") != "true")
            throw new Exception("draft guard failed");
        await view.CoreWebView2.ExecuteScriptAsync("sessionStorage.removeItem('sn.draft:test')");
        Console.WriteLine("PASS cancel with draft");
        using (var occupied = new TcpListener(IPAddress.Loopback, 0))
        {
            occupied.Server.ExclusiveAddressUse = true;
            occupied.Start();
            blockedPort = ((IPEndPoint)occupied.LocalEndpoint).Port;
            var before = await view.CoreWebView2.ExecuteScriptAsync("window.__examHost.id");
            await view.CoreWebView2.ExecuteScriptAsync("document.querySelector('.sn-host-card input').click()");
            await Until($"window.__examHost?.online === false && window.__examHost.id !== {before}");
            if (!diagnostic.Contains("已回到单机") || !occupied.Server.IsBound) throw new Exception("recovery");
            blockedPort = 0;
            Console.WriteLine("PASS occupied worker port and recovery");
        }
        await Settings();
        await view.CoreWebView2.ExecuteScriptAsync("document.querySelector('.sn-host-card input').click()");
        await Until("!!document.querySelector('input[name=password]')");
        await view.CoreWebView2.ExecuteScriptAsync(
            $"if(document.querySelector('[name=name]')) throw Error('unexpected username');document.querySelector('[name=password]').value='{secret}';document.querySelector('form').requestSubmit()");
        await Settings();
        CheckLock(true);
        await Shot("personal");
        if (security)
        {
            if (!window.SubscriptionOwnerRunning) throw new Exception("no desktop subscription owner");
            Console.WriteLine("PASS native subscription owner running in personal mode");
            int prompts = 0, requests = 0, opened = 0;
            bool allow = false;
            window.ConfirmCommand = _ => { prompts++; return allow; };
            window.RequestConsent = (plan, _, token) =>
            {
                requests++;
                return DesktopCommands.Login(plan with { Python = Environment.ProcessPath! }, uri =>
                {
                    if (uri.Query == "?state=pipe-fixture") opened++;
                }, token);
            };
            var core = view.CoreWebView2;
            const string click = "document.querySelector('[data-testid=desktop-consent]').click()";
            var frameSent = await core.ExecuteScriptAsync("""
                window.consentCount=0;
                window.addEventListener('exam-consent-complete',()=>window.consentCount++);
                chrome.webview.postMessage('00000000000000000000000000000000:login');
                chrome.webview.postMessage(window.__examHost.id+':token');
                const frame=document.createElement('iframe');
                document.body.appendChild(frame);
                frame.contentWindow.chrome.webview.postMessage(window.__examHost.id+':login');
                true
                """);
            if (frameSent != "true") throw new Exception("frame unavailable");
            await core.ExecuteScriptAsync(click);
            for (int i=0; i<30 && prompts==0; i++) await Task.Delay(50);
            if (prompts != 1 || requests != 0) throw new Exception("untrusted message or cancel");
            Console.WriteLine("PASS fake nonce, unknown command, frame and declined login denied");
            allow = true;
            await core.ExecuteScriptAsync(click);
            await Until("window.consentCount===1");
            if (prompts != 2 || requests != 1 || opened != 1 || !diagnostic.Contains("登录成功"))
                throw new Exception("desktop consent");
            CheckLock(true);
            Console.WriteLine("PASS private pipe and system browser substitute once, document and workspace retained");
            var started = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var cancelled = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            window.RequestConsent = async (_, _, token) =>
            {
                started.SetResult();
                try { await Task.Delay(Timeout.Infinite, token); }
                catch (OperationCanceledException) { cancelled.SetResult(); }
                return false;
            };
            var oldDoc = await core.ExecuteScriptAsync("window.__examHost.id");
            await core.ExecuteScriptAsync(click);
            await started.Task.WaitAsync(TimeSpan.FromSeconds(3));
            core.Reload();
            await cancelled.Task.WaitAsync(TimeSpan.FromSeconds(3));
            await Until($"window.__examHost?.online && window.__examHost.id !== {oldDoc} && window.__examNotebookDrafts === 0");
            await Settings();
            Console.WriteLine("PASS navigation cancels pending login");

            int resets = 0;
            window.ConfirmCommand = question => { if (question.Contains("重置")) resets++; return false; };
            await core.ExecuteScriptAsync($"chrome.webview.postMessage({oldDoc}+':reset-password');window.__examExternalWorkspace=true;chrome.webview.postMessage(window.__examHost.id+':reset-password')");
            await Task.Delay(350);
            if (resets != 0) throw new Exception("external or stale reset accepted");
            await core.ExecuteScriptAsync($"delete window.__examExternalWorkspace;{reset}");
            for (var i = 0; i < 40 && resets == 0; i++) await Task.Delay(50);
            if (resets != 1) throw new Exception("missing reset confirmation");
            var same = await core.ExecuteScriptAsync("window.__examHost.id");
            await Task.Delay(150);
            if (same != await core.ExecuteScriptAsync("window.__examHost.id")) throw new Exception("cancelled reset reloaded");
            Console.WriteLine("PASS external and stale reset rejected, cancelled reset retained document");
            var replacement = await Reset();
            await Until($"window.__examHost?.online && window.__examHost.id !== {same} && !!document.querySelector('input[name=password]')");
            await Shot("reset-login");
            await core.ExecuteScriptAsync(
                $"document.querySelector('[name=password]').value='{replacement}';document.querySelector('form').requestSubmit()");
            await Settings();
            CheckLock(true);
            Console.WriteLine("PASS reset via masked native input and private pipe, new login, workspace retained");
            window.ConfirmCommand = _ => true;
        }
        var stamp = await view.CoreWebView2.ExecuteScriptAsync("window.__examHost.id");
        await view.CoreWebView2.ExecuteScriptAsync("document.querySelectorAll('.sn-host-card input')[1].click()");
        await Until($"window.__examHost?.online && !window.__examHost.proxy && window.__examHost.id !== {stamp} && window.__examNotebookDrafts === 0");
        Console.WriteLine("PASS online reconfigure");
        await Settings();
        if (security)
        {
            await view.CoreWebView2.ExecuteScriptAsync($"chrome.webview.postMessage({stamp} + ':local')");
            await Task.Delay(400);
            await Until("window.__examHost?.online === true");
            Console.WriteLine("PASS previous document denied");
            await view.CoreWebView2.ExecuteScriptAsync("document.querySelector('[data-testid=desktop-local-settings]').click()");
            await Until("window.__examHost?.online === false && !!document.querySelector('[data-testid=providers-settings-panel]') && window.__examNotebookDrafts === 0");
            if (window.SubscriptionOwnerRunning) throw new Exception("subscription owner still active");
            Console.WriteLine("PASS desktop subscription owner detached before local settings");
            CheckLock(true);
            await Shot("local-settings");
            await view.CoreWebView2.ExecuteScriptAsync("[...document.querySelectorAll('[role=tab]')].find(b=>b.textContent.includes('工作区与账号')).click()");
            await Until("!!document.querySelector('.sn-host-card')");
            var localId = await view.CoreWebView2.ExecuteScriptAsync("window.__examHost.id");
            await Reset();
            await Until($"!window.__examHost.online && window.__examHost.id === {localId}");
            CheckLock(true);
            Console.WriteLine("PASS local reset retained workspace and document");
            window.Tray.ContextMenuStrip!.Items[^1].PerformClick();
            return;
        }
        if (!window.Tray.Visible) throw new Exception("no tray");
        var menu = window.Tray.ContextMenuStrip!;
        if (menu.ShowImageMargin || menu.ShowCheckMargin) throw new Exception("tray margin");
        typeof(ToolStripDropDown).GetMethod("OnOpening", System.Reflection.BindingFlags.Instance |
            System.Reflection.BindingFlags.NonPublic)!.Invoke(menu, [new System.ComponentModel.CancelEventArgs()]);
        menu.Size = menu.GetPreferredSize(Size.Empty);
        menu.PerformLayout();
        menu.Items[1].Select();
        using (var image = new Bitmap(menu.Width, menu.Height))
        {
            menu.DrawToBitmap(image, menu.ClientRectangle);
            image.Save(Path.Combine(output, "menu.png"));
        }

        window.Close();
        if (window.Visible || !window.Tray.Visible) throw new Exception("tray hide");
        window.Restore();
        Console.WriteLine("PASS tray restore");
        var old = await view.CoreWebView2.ExecuteScriptAsync("window.__examHost.id");
        view.CoreWebView2.Reload();
        await Until($"window.__examHost?.online && window.__examHost.id !== {old} && window.__examNotebookDrafts === 0");
        Console.WriteLine("PASS cookie reload");
        await Settings();
        await view.CoreWebView2.ExecuteScriptAsync($"chrome.webview.postMessage({old} + ':mode')");
        await Task.Delay(500);
        if (!view.Enabled || (await view.CoreWebView2.ExecuteScriptAsync("window.__examHost?.online")) != "true")
            throw new Exception("stale command");
        Console.WriteLine("PASS stale document denied");
        window.Tray.ContextMenuStrip!.Items[3].PerformClick();
        await Until("window.__examHost?.online === false && window.__examNotebookDrafts === 0");
        CheckLock(true);
        var saved = HostMode.Load(Path.Combine(layout.Config, "desktop", "host-mode.json"));
        if (saved.Online || saved.AllowSystemProxy) throw new Exception("persisted settings");
        await Shot("returned");
        window.Tray.ContextMenuStrip!.Items[^1].PerformClick();
    }
}
