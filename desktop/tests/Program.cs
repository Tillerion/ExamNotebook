using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using ExamNotebook;
using System.Net;
using Status = Microsoft.Web.WebView2.Core.CoreWebView2WebErrorStatus;

internal static class Checks
{
    static int count;
    static void Check(bool ok, string name)
    {
        if (!ok) throw new InvalidOperationException(name);
        Console.WriteLine($"PASS {++count} {name}");
    }

    static void ContextMenuPolicyChecks()
    {
        static ContextMenuEntry Cmd(string name) => new(name, ContextMenuEntryKind.Command);
        static ContextMenuEntry Sep() => new(string.Empty, ContextMenuEntryKind.Separator);
        static ContextMenuEntry Sub(string name) => new(name, ContextMenuEntryKind.Other);

        // 1. Editable area: keeps only allowed edit commands, strips leading/trailing/duplicate separators
        //    and every forbidden browser/devtools command.
        var editableMenu = new[]
        {
            Sep(),
            Cmd("back"),
            Cmd("forward"),
            Cmd("reload"),
            Sep(),
            Cmd("undo"),
            Cmd("Redo"),
            Sep(),
            Sep(),
            Cmd("cut"),
            Cmd("copy"),
            Cmd("paste"),
            Cmd("pasteAndMatchStyle"),
            Sep(),
            Cmd("selectAll"),
            Sep(),
            Cmd("spellCheck"),
            Sub("copy"),
            Cmd("print"),
            Cmd("saveAs"),
            Cmd("viewSource"),
            Cmd("inspectElement"),
            Cmd("devTools"),
            Cmd("share"),
            Cmd("openLinkInNewWindow"),
            Cmd("copyLinkLocation"),
            Cmd("webCapture"),
            Sep(),
        };
        var editableResult = ContextMenuPolicy.Evaluate(isEditable: true, hasSelection: true, editableMenu);
        Check(!editableResult.ShouldSuppress, "editable menu is not suppressed");
        var editableKept = editableResult.KeepIndices.Select(i => editableMenu[i]).ToArray();
        Check(
            editableKept.Select(x => x.Kind == ContextMenuEntryKind.Separator ? "|" : x.Name.ToLowerInvariant())
                .SequenceEqual(["undo", "redo", "|", "cut", "copy", "paste", "pasteandmatchstyle", "|", "selectall"]),
            "editable menu keeps only whitelisted commands with normalized separators");

        // 2. Read-only area with active selection: keeps only copy & selectAll.
        var selectionMenu = new[]
        {
            Cmd("back"),
            Cmd("undo"),
            Cmd("cut"),
            Cmd("COPY"),
            Sep(),
            Cmd("paste"),
            Cmd("searchWeb"),
            Sep(),
            Cmd("SelectAll"),
            Sep(),
            Cmd("print"),
            Cmd("saveAs"),
            Cmd("inspectElement"),
            Cmd("devTools"),
            Cmd("openLinkInNewWindow"),
        };
        var selectionResult = ContextMenuPolicy.Evaluate(isEditable: false, hasSelection: true, selectionMenu);
        Check(!selectionResult.ShouldSuppress, "read-only selection menu is not suppressed");
        var selectionKept = selectionResult.KeepIndices.Select(i => selectionMenu[i]).ToArray();
        Check(
            selectionKept.Select(x => x.Kind == ContextMenuEntryKind.Separator ? "|" : x.Name.ToLowerInvariant())
                .SequenceEqual(["copy", "|", "selectall"]),
            "read-only selection keeps only copy and selectAll");

        // 3. Blank page / image / link (not editable, no selection): completely suppressed.
        var blankMenu = new[]
        {
            Cmd("back"),
            Cmd("forward"),
            Cmd("reload"),
            Cmd("saveAs"),
            Cmd("print"),
            Cmd("copy"),
            Cmd("selectAll"),
            Cmd("openLinkInNewWindow"),
            Cmd("copyLinkLocation"),
            Cmd("copyImage"),
            Cmd("inspectElement"),
            Cmd("viewSource"),
        };
        var blankResult = ContextMenuPolicy.Evaluate(isEditable: false, hasSelection: false, blankMenu);
        Check(blankResult.ShouldSuppress && blankResult.KeepIndices.Count == 0,
            "blank/link/image context menu is completely suppressed");

        // 4. Forbidden items are 100% stripped in all contexts; empty remaining menu suppresses popup.
        var forbiddenOnly = new[]
        {
            Sep(),
            Cmd("inspectElement"),
            Cmd("devTools"),
            Cmd("viewSource"),
            Cmd("print"),
            Cmd("saveAs"),
            Cmd("reload"),
            Cmd("back"),
            Cmd("forward"),
            Cmd("share"),
            Cmd("openLinkInNewWindow"),
            Cmd("copyLinkLocation"),
            Cmd("webCapture"),
            Sub("copy"),
            Sep(),
        };
        foreach (var (editable, hasSel) in new[] { (true, true), (true, false), (false, true), (false, false) })
        {
            var res = ContextMenuPolicy.Evaluate(editable, hasSel, forbiddenOnly);
            Check(res.ShouldSuppress && res.KeepIndices.Count == 0,
                $"forbidden-only menu suppressed for editable={editable} selection={hasSel}");
        }
    }

    static void ZoomPolicyChecks()
    {
        var req = ZoomPolicy.RequiredSettings;
        Check(!req.IsZoomControlEnabled, "webview2 native zoom control disabled");
        Check(!req.IsPinchZoomEnabled, "webview2 native pinch zoom disabled");
        Check(Math.Abs(req.TargetZoomFactor - 1.0) <= ZoomPolicy.ResetTolerance, "webview2 target zoom factor is 1.0");

        Check(!ZoomPolicy.NeedsReset(1.0), "exact 1.0 zoom does not need reset");
        Check(!ZoomPolicy.NeedsReset(1.0 + 1e-7) && !ZoomPolicy.NeedsReset(1.0 - 1e-7),
            "within tolerance zoom does not trigger recursive reset");

        foreach (var drifted in new[] { 0.5, 0.75, 0.999, 1.001, 1.25, 1.5, 2.0, 0.0, -1.0, double.NaN, double.PositiveInfinity, double.NegativeInfinity })
        {
            Check(ZoomPolicy.NeedsReset(drifted), $"drifted or invalid zoom {drifted} requires reset to 1.0");
        }

        var prevSync = SynchronizationContext.Current;
        try
        {
            using (var freshView = new Microsoft.Web.WebView2.WinForms.WebView2())
            {
                Check(!ZoomPolicy.ResetIfDrifted(freshView), "fresh WebView2 at default 1.0 needs no reset");
                freshView.ZoomFactor = 1.25;
                Check(ZoomPolicy.ResetIfDrifted(freshView) && Math.Abs(freshView.ZoomFactor - 1.0) <= ZoomPolicy.ResetTolerance,
                    "drifted WebView2 resets back to 1.0");
                Check(!ZoomPolicy.ResetIfDrifted(freshView), "already reset WebView2 short-circuits");
            }
            var disposedView = new Microsoft.Web.WebView2.WinForms.WebView2();
            disposedView.Dispose();
            Check(disposedView.IsDisposed && !ZoomPolicy.ResetIfDrifted(disposedView),
                "disposed WebView2 safely short-circuits ResetIfDrifted");
        }
        finally
        {
            SynchronizationContext.SetSynchronizationContext(prevSync);
        }
    }

    static async Task NetworkChecks(string root, string path)
    {
        using (var child = new Backend())
        {
            var fixture = new Layout(root, Environment.ProcessPath!, root, "fixture");
            var (process, _) = await child.Launch(fixture, ["catalog-fixture"]);
            var reader = child.ReadCatalogReplies(process.StandardOutput);
            var first = child.Catalog("catalog:" + new string('a', 32));
            var other = child.Catalog("catalog:" + new string('b', 32));
            var results = await Task.WhenAll(first, other).WaitAsync(TimeSpan.FromSeconds(5));
            Check(results is [true, false], "private pipe correlates out-of-order replies");
            Check(await child.Catalog("verify:" + new string('a', 32)).WaitAsync(TimeSpan.FromSeconds(5)),
                "private pipe accepts second stage with same ticket");
            var nbId = "11111111-2222-3333-4444-555555555555";
            var srcId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
            var openTicket = new string('d', 32);
            var syncTicket = new string('e', 32);
            var openReply = await child.SourceLocal($"openSourceLocal:{openTicket}:{nbId}:{srcId}").WaitAsync(TimeSpan.FromSeconds(5));
            Check(openReply != null && openReply.Contains("\"opened\":true", StringComparison.Ordinal),
                "private pipe handles openSourceLocal");
            var syncReply = await child.SourceLocal($"syncSourceLocal:{syncTicket}:{nbId}:{srcId}").WaitAsync(TimeSpan.FromSeconds(5));
            Check(syncReply != null && syncReply.Contains("\"changed\":true", StringComparison.Ordinal),
                "private pipe handles syncSourceLocal");
            await child.StopAsync().WaitAsync(TimeSpan.FromSeconds(5));
            await reader;
            Check(!await child.Catalog("catalog:" + new string('c', 32)), "closed pipe refuses refresh");
            Check(await child.SourceLocal($"openSourceLocal:{new string('f', 32)}:{nbId}:{srcId}") == null, "closed pipe refuses source local");
        }
        var args = WebProxyOptions.Manual("http=localhost:8000;https=localhost:8001",
            "<local>;*.example.test;<-loopback>", false).AdditionalBrowserArguments;
        Check(args == "--proxy-server=http=localhost:8000;https=localhost:8001 --proxy-bypass-list=<local>;*.example.test;localhost;127.0.0.1;[::1];*.ts.net;100.64.0.0/10",
            "manual per-protocol proxy, original exclusions and implicit loopback");
        Check(new[] { WebProxyOptions.Manual(null, null, false), WebProxyOptions.Manual("localhost:80", null, true),
            WebProxyOptions.Manual("http://user:pass@localhost", null, false),
            WebProxyOptions.Manual("localhost:80 --bad", null, false) }
            .All(o => string.IsNullOrEmpty(o.AdditionalBrowserArguments)), "native discovery, PAC and unsafe inputs");
        var ip = "100.64.1.1";
        PersonalHost.ValidateDns([IPAddress.Parse(ip)], ip);
        foreach (var address in new[] { "198.18.0.0", "198.19.255.255", "100.64.1.2", "127.0.0.1" })
        {
            try { PersonalHost.ValidateDns([IPAddress.Parse(address)], ip); throw new Exception(); }
            catch (HostError e) { Check(e.Message.Contains("Fake-IP") == address.StartsWith("198."), "reject " + address); }
        }
        Directory.CreateDirectory(Path.Combine(root, "logs"));
        var stderr = Path.Combine(root, "logs", "stderr.log");
        var noise = Encoding.UTF8.GetBytes("ERROR: https://private.invalid/password\n" +
            "  File C:/private/sentinel, in relay\nTimeoutError: Bearer secret 对话\n" +
            new string('x', 2_000_000) + "\nConnectionResetError: sentinel\n");
        foreach (var output in new string?[] { stderr, root, null })
        {
            using var input = new MemoryStream(noise);
            await Backend.DrainErrors(input, output).WaitAsync(TimeSpan.FromSeconds(3));
            Check(input.Position == input.Length, "stderr drained to EOF even without a writable log");
        }
        Check(File.ReadAllLines(stderr).SequenceEqual(new[] { "sidecar stderr server-error",
            "sidecar stderr frame relay", "sidecar stderr timeout", "sidecar stderr reset" }),
            "stderr only records fixed categories and safe frames");
        var diagLog = Path.Combine(root, "logs", "codex-diag.log");
        var diagNoise = Encoding.UTF8.GetBytes(
            "WARNING:backend.subscription:CODEX_DIAG phase=responses kind=stream_disconnected exc=RemoteProtocolError elapsed=12.5s events=4 bytes=512 thinking=100 text=200 last=response.output_text.delta token=sk-secret path=C:/private/file\n" +
            "WARNING:backend.subscription:CODEX_DIAG badonly=1\n" +
            "WARNING:backend.subscription:unrelated warning Bearer secret\n");
        using (var diagInput = new MemoryStream(diagNoise))
        {
            await Backend.DrainErrors(diagInput, diagLog).WaitAsync(TimeSpan.FromSeconds(3));
        }
        Check(File.ReadAllLines(diagLog).SequenceEqual(new[] {
            "sidecar stderr CODEX_DIAG phase=responses kind=stream_disconnected exc=RemoteProtocolError elapsed=12.5s events=4 bytes=512 thinking=100 text=200 last=response.output_text.delta"
        }), "stderr records only allowlisted sanitized CODEX_DIAG tokens");
        var codes = new[] { Status.ValidProxyAuthenticationRequired, Status.CannotConnect, Status.Timeout,
            Status.CertificateExpired, Status.HostNameNotResolved };
        foreach (var code in codes)
        {
            Check(PersonalStartup.Navigation(code).Contains(code.ToString()), "navigation " + code);
            PersonalStartup.Log(root, PersonalStartup.Stage.Navigation, PersonalStartup.Failure.Error, code);
        }
        Check(File.ReadAllLines(Path.Combine(root, "logs", "desktop.log"))
            .SequenceEqual(codes.Select(code => "Navigation " + code)), "diagnostics only contain stage and code");

        // Exercise a real stalled stdout pipe and Job Object without running Python or Tailscale.
        var oldLocal = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        Environment.SetEnvironmentVariable("LOCALAPPDATA", root);
        var host = new PersonalHost(new Layout(root, Environment.ProcessPath!, root, "fixture"));
        Environment.SetEnvironmentVariable("LOCALAPPDATA", oldLocal);
        var watch = Stopwatch.StartNew();
        using var foreground = new CancellationTokenSource();
        int attempts = 0;
        try
        {
            await PersonalStartup.Detect(false, foreground, async connected =>
            {
                if (++attempts == 1) throw new HostError(PersonalHost.Offline);
                return await host.Prepare(new HostMode("personal"), true, () => throw new Exception(),
                    foreground.Token, connected);
            }, () => throw new Exception());
            throw new Exception();
        }
        catch (OperationCanceledException)
        {
            Check(attempts == 2 && watch.ElapsedMilliseconds is >= 3400 and < 4000,
                $"foreground retry and stalled probe {watch.ElapsedMilliseconds} ms");
        }
        var local = HostMode.Load(path) with { Mode = "local" };
        local.Preference(true).Save(path);
        Check(!local.Online && HostMode.Load(path).Online, "temporary local retains personal preference");
        using var background = new CancellationTokenSource();
        watch.Restart();
        var pending = new TaskCompletionSource<Endpoint>(TaskCreationOptions.RunContinuationsAsynchronously);
        var detection = PersonalStartup.Detect(true, background, _ => pending.Task, () => throw new Exception());
        Check(PersonalStartup.Budget(true).TotalSeconds == 90 && !detection.IsCompleted, "background waiting window");
        background.Cancel();
        pending.SetResult(new Endpoint(new Uri("https://example.test"), null));
        try { await detection; throw new Exception(); }
        catch (OperationCanceledException) { Check(watch.ElapsedMilliseconds < 1000, "skip rejects late success"); }
    }

    [STAThread]
    static void Main(string[] args)
    {
        if (args is ["--webview-probe", var proxy, var target, var profile, var bypass])
        {
            ProxyProbe.Run(ushort.Parse(proxy), ushort.Parse(target), profile, bool.Parse(bypass));
            return;
        }
        if (args is ["--proxy-fixture", var portText] && ushort.TryParse(portText, out var proxyPort))
        {
            Console.WriteLine(WebProxyOptions.Manual($"127.0.0.1:{proxyPort}", "excluded.test", false).AdditionalBrowserArguments);
            return;
        }
        if (args is ["--hotswitch", var project, var evidence])
        {
            HotSwitch.Run(project, evidence);
            return;
        }
        if (args is ["--security", var tree, var outputDir, var python])
        {
            HotSwitch.Run(tree, outputDir, python);
            return;
        }
        if (args is ["-I", "-B", "-X", "utf8", _, "catalog-fixture"])
        {
            Console.ReadLine();
            var a = Console.ReadLine()!.Split(':')[1];
            var b = Console.ReadLine()!.Split(':')[1];
            Console.WriteLine($"DIRECTORY {b} error");
            Console.WriteLine($"DIRECTORY {a} ok");
            if (Console.ReadLine() == "verify:" + a) Console.WriteLine($"DIRECTORY {a} ok");
            var openLine = Console.ReadLine();
            if (openLine != null && openLine.StartsWith("openSourceLocal:", StringComparison.Ordinal))
            {
                var t = openLine.Split(':')[1];
                Console.WriteLine($"SOURCE_LOCAL {t} {{\"ticket\":\"{t}\",\"ok\":true,\"opened\":true,\"filename\":\"lecture.pptx\"}}");
            }
            var syncLine = Console.ReadLine();
            if (syncLine != null && syncLine.StartsWith("syncSourceLocal:", StringComparison.Ordinal))
            {
                var t = syncLine.Split(':')[1];
                Console.WriteLine($"SOURCE_LOCAL {t} {{\"ticket\":\"{t}\",\"ok\":true,\"changed\":true,\"version\":2,\"size\":128,\"sha256\":\"abc\"}}");
            }
            Console.ReadLine();
            return;
        }
        if (args is ["-I", "-B", "-X", "utf8", _, "reconfigure"])
        {
            Console.ReadLine();
            Thread.Sleep(10000);
            return;
        }
        if (args is ["-I", "-B", "-X", "utf8", _, "consent"])
        {
            Console.ReadLine();
            Console.WriteLine("https://auth.openai.com/api/accounts/authorize?state=pipe-fixture");
            Console.Out.Flush();
            Thread.Sleep(300);
            return;
        }
        if (args is ["--wait"]) { Thread.Sleep(10000); return; }
        if (args is ["--exports", var directory, var interpreter, var destination])
        {
            Application.EnableVisualStyles();
            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            var isolated = Layout.Resolve(["--dev", directory]) with { Python = interpreter };
            Application.Run(new MainWindow(isolated, _ => throw new InvalidOperationException(),
                destination == "native" ? null : name => Path.Combine(destination, Path.GetFileName(name))));
            return;
        }
        if (args is ["--window", var root, var output])
        {
            // Integration fixture: exercise the real WebView, intercept only the
            // final OS handoffs so the test never opens a user's vault/browser.
            Application.EnableVisualStyles();
            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            Application.Run(new MainWindow(Layout.Resolve(["--dev", root]),
                uri => File.AppendAllText(Path.Combine(output, "routes.txt"), (uri.Host == "auth.openai.com" ? uri.GetLeftPart(UriPartial.Path) : uri.OriginalString) + "\n"),
                name => Path.Combine(output, Path.GetFileName(name))));
            return;
        }
        ContextMenuPolicyChecks();
        ZoomPolicyChecks();
        using (var occupied = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0))
        {
            occupied.Start();
            int port = ((System.Net.IPEndPoint)occupied.LocalEndpoint).Port;
            try { PersonalHost.RequireFree(port); throw new Exception("missed occupied port"); }
            catch (HostError) { Check(occupied.Server.IsBound, "foreign listener left intact"); }
        }
        var origin = new Uri("http://127.0.0.1:49152/");
        var nonce = Guid.NewGuid().ToString("N");
        var home = origin.AbsoluteUri;
        string? Read(string command, string? url = null, string? expected = null, bool online = true, bool codex = true) =>
            DesktopCommands.Read(origin, home, url ?? home, expected ?? nonce, nonce + ":" + command, online, codex);
        foreach (var command in new[] {"login", "local", "proxy", "codex", "tray", "mode"})
            Check(Read(command) == command && DesktopCommands.Question(command, new("personal")) != null, "confirmed " + command);
        Check(Read("logs", online:false) == "logs" && Read("logs", online:true) == "logs" && Read("logs:x") == null,
            "local and online desktop logs command");
        foreach (var command in new[] {"login:x", "Login", "logout", "status", "refresh", "open", "write", "token"})
            Check(Read(command) == null, "no online command " + command);
        var validNb = "11111111-2222-3333-4444-555555555555";
        var validSrc = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
        foreach (var action in new[] { "openSourceLocal", "syncSourceLocal" })
        {
            var ticket = Guid.NewGuid().ToString("N");
            var req = $"{action}:{ticket}:{validNb}:{validSrc}";
            Check(Read(req, online:true, codex:false) == req, "private source local " + action);
            Check(Read(req, online:false, codex:true) == null, "offline rejects source local " + action);
            Check(Read(req, expected:Guid.NewGuid().ToString("N")) == null, "stale document rejects " + action);
            Check(Read(req, "https://foreign.test/") == null && Read(req, home + "preview") == null,
                "foreign origin rejects " + action);
            foreach (var bad in new[] {
                $"{action}:{ticket}:../etc/passwd:{validSrc}",
                $"{action}:{ticket}:{validNb}:not-a-uuid",
                $"{action}:{ticket}:{validNb}:{validSrc.ToUpperInvariant()}",
                $"{action}:short:{validNb}:{validSrc}",
                $"{action}:{ticket}:{validNb}:{validSrc}:extra",
            })
                Check(Read(bad, online:true, codex:true) == null, "malformed source local rejected " + bad);
        }
        Check(Read("reset-password", online:false) == "reset-password" && Read("reset-password") == "reset-password" &&
            DesktopCommands.Question("reset-password", new()) != null, "local and online reset requires confirmation");
        Check(Read("reset-password", "https://foreign.test/") == null &&
            Read("reset-password", expected:Guid.NewGuid().ToString("N")) == null &&
            Read("reset-password:x") == null, "reject foreign, stale or malformed password command");
        Check(Read("login", online:false) == null && Read("login", codex:false) == null, "no unmanaged or disabled login");
        Check(Read("login", expected:Guid.NewGuid().ToString("N")) == null, "previous document rejected");
        foreach (var url in new[] {home + "#other", home + "preview", home + "?query", "https://example.test/", "http://127.0.0.1:49151/"})
            Check(Read("login", url) == null, "reject mismatched source " + url);
        foreach (var action in new[] { "catalog", "verify" })
        {
            var request = action + ":" + Guid.NewGuid().ToString("N");
            Check(Read(request) == request, "private directory " + action);
            Check(Read(request, online:false) == null && Read(request, codex:false) == null &&
                Read(request, expected:Guid.NewGuid().ToString("N")) == null, "disabled or stale " + action);
            Check(Read(request, home + "preview") == null && Read(request, "https://foreign.test/") == null &&
                Read(request + "x") == null && Read(action) == null && Read(request[..^1] + "'") == null,
                "foreign or malformed " + action);
        }
        const string authorize = "https://auth.openai.com/api/accounts/authorize?state=synthetic";
        Check(DesktopCommands.ConsentUrl(authorize) != null, "official system browser handoff");
        foreach (var url in new[] {authorize + "#x", authorize.Replace(".com/", ".com.example/"),
            authorize.Replace("https:", "http:"), authorize.Replace("authorize", "token"), "file:///test"})
            Check(DesktopCommands.ConsentUrl(url) == null, "reject non-consent target");
        Check(Links.Workspace(origin, origin + "#a"), "workspace");
        Check(!Links.Workspace(origin, origin + "api/v1/anything"), "no top-level document preview");
        Check(!Links.Workspace(origin, "file:///C:/lesson.pdf"), "reject file navigation");
        Check(Links.Download(origin, "blob:" + origin + "file"), "own blob");
        Check(!Links.Download(origin, "blob:http://127.0.0.1:49153/file"), "foreign blob");
        Check(Links.External(origin, "https://docs.example.org/path") != null, "web");
        Check(Links.External(origin, "obsidian://open?vault=%E8%AF%BE&file=a/b.md") != null, "vault");
        foreach (var link in new[] { "file:///C:/a", "javascript:alert(1)", "data:text/html,hi", "https://u:p@x/",
            "shell:AppsFolder", "obsidian://new?vault=x&file=y", "obsidian://open?path=/tmp/a",
            "obsidian://open?vault=x&file=..%2fx", "obsidian://open?vault=x&file=a%00b",
            "obsidian://open?vault=x&file=x&file=y", "obsidian://open?vault=x&file=a&append=true",
            "obsidian://open?vault=x&file=%252e%252e/a.md", origin + "a" })
            Check(Links.External(origin, link) == null, "reject " + link);

        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var path = Path.Combine(dir.FullName, "mode.json");
            Check(!Links.Download(origin, "data:image/png;base64,AAAA") &&
                !Links.Workspace(origin, "data:text/html,test"), "data navigation and download denied");
            Check(!MainWindow.SavedFile(path, path, 1, null), "missing file");
            File.WriteAllBytes(path, [1, 2]);
            Check(MainWindow.SavedFile(path, path, 2, 2) && !MainWindow.SavedFile(path, path, 0, null) &&
                !MainWindow.SavedFile(path, path, 1, 1) && !MainWindow.SavedFile(path, path, 2, 3) &&
                !MainWindow.SavedFile(path, path + ".other", 2, 2), "verify selected path, disk and transfer sizes");
            var online = new HostMode("personal", false, true, false);
            online.Save(path);
            NetworkChecks(dir.FullName, path).GetAwaiter().GetResult();
            Check(HostMode.Load(path) == online, "atomic preference round trip");
            File.WriteAllText(path, "{\"mode\":\"personal\"}");
            Check(HostMode.Load(path) == new HostMode(), "partial preferences fail closed");
            var managed = new Uri("https://node.example.ts.net:8443/");
            Check(!Links.Workspace(managed,"https://node.example.ts.net/") &&
                !Links.Workspace(managed,"https://node.example.ts.net.evil.test:8443/") &&
                !Links.Workspace(managed,"http://node.example.ts.net:8443/"), "exact origin");
            var data = Path.Combine(dir.FullName, "Data");
            var id = Layout.ScopeFor(data);
            Directory.CreateDirectory(data);
            Check(Layout.ScopeFor(data.ToUpperInvariant() + @"\.") == id, "stable normalized path");
            using var first = new SingleInstance(id);
            using var second = new SingleInstance(id);
            using var other = new SingleInstance(Layout.ScopeFor(dir.FullName));
            Check(first.Primary && !second.Primary && other.Primary, "scoped single instance");
            using var signalled = new ManualResetEventSlim();
            _ = first.Listen(signalled.Set);
            second.Notify();
            Check(signalled.Wait(3000), "activation");
        }
        finally { dir.Delete(true); }

        byte[] secret = RandomNumberGenerator.GetBytes(32);
        var proof = Convert.ToHexStringLower(HMACSHA256.HashData(secret, Encoding.ASCII.GetBytes("1234:abc")));
        Check(Backend.Matches(secret, 1234, "abc", proof), "identity");
        Check(!Backend.Matches(secret, 1234, "def", proof) && !Backend.Matches(secret, 1235, "abc", proof)
              && !Backend.Matches(new byte[32], 1234, "abc", proof), "reject mismatch");

        using var job = new ChildJob();
        using var owned = Process.Start(new ProcessStartInfo(Environment.ProcessPath!, "--wait")
            { UseShellExecute = false, CreateNoWindow = true })!;
        job.Attach(owned);
        Check(job.Contains(owned) && !job.Contains(Process.GetCurrentProcess()), "ownership");
        Check(!Backend.WaitForExit(owned, job, TimeSpan.FromMilliseconds(150)).GetAwaiter().GetResult()
              && owned.WaitForExit(3000), "timeout reaps child");
    }
}
