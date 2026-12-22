using ExamNotebook;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Hidden control, synthetic host resolution and loopback-only test listeners.
internal static class ProxyProbe
{
    internal static void Run(ushort proxy, ushort target, string profile, bool bypass)
    {
        using var context = new ApplicationContext();
        using var control = new WebView2();
        _ = control.Handle;
        async void Probe(object? sender, EventArgs e)
        {
            Application.Idle -= Probe;
            try
            {
                var server = $"127.0.0.1:{proxy}";
                var options = bypass ? WebProxyOptions.Manual(server, "excluded.test", false) :
                    new CoreWebView2EnvironmentOptions { AdditionalBrowserArguments = "--proxy-server=" + server };
                options.AdditionalBrowserArguments += " --disable-background-networking --host-resolver-rules=\"MAP * 127.0.0.1\"";
                var env = await CoreWebView2Environment.CreateAsync(null, profile, options);
                await control.EnsureCoreWebView2Async(env);
                var core = control.CoreWebView2;
                foreach (var host in new[] { "node.demo.ts.net", "excluded.test", "100.64.1.1", "100.127.255.254",
                    "100.128.0.1", "node.ts.net.example.test", "cloud.example.test", "localhost", "127.0.0.1" })
                {
                    var ready = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                    void Loaded(object? s, CoreWebView2NavigationCompletedEventArgs nav) => ready.TrySetResult(nav.IsSuccess);
                    core.NavigationCompleted += Loaded;
                    core.Navigate($"http://{host}:{target}/probe");
                    if (!await ready.Task.WaitAsync(TimeSpan.FromSeconds(6))) throw new Exception("Navigation " + host);
                    core.NavigationCompleted -= Loaded;
                    var result = await core.ExecuteScriptAsync("document.body.innerText.trim()");
                    var direct = host is "localhost" or "127.0.0.1" ||
                        bypass && host is "node.demo.ts.net" or "excluded.test" or "100.64.1.1" or "100.127.255.254";
                    if (result != (direct ? "\"direct\"" : "\"proxy\"")) throw new Exception("Route " + host);
                    Console.WriteLine($"{(bypass ? "bypass" : "control")} {host} {result}");
                }
            }
            catch (Exception error) { Console.Error.WriteLine(error.Message); Environment.ExitCode = 1; }
            finally { context.ExitThread(); }
        }
        Application.Idle += Probe;
        Application.Run(context);
    }
}
