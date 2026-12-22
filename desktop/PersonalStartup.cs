using Status = Microsoft.Web.WebView2.Core.CoreWebView2WebErrorStatus;

namespace ExamNotebook;

internal static class PersonalStartup
{
    internal static TimeSpan Budget(bool minimized) => TimeSpan.FromMilliseconds(minimized ? 90000 : 3500);

    // One deadline covers the child process, every retry and the gaps between attempts.
    internal static async Task<Endpoint> Detect(bool minimized, CancellationTokenSource cancel,
        Func<Action, Task<Endpoint>> prepare, Action online)
    {
        cancel.CancelAfter(Budget(minimized));
        bool connected = false;
        void Connected()
        {
            cancel.Token.ThrowIfCancellationRequested();
            connected = true;
            cancel.CancelAfter(TimeSpan.FromSeconds(65));
            online();
        }
        for (int attempt = 0; ; attempt++)
        {
            cancel.Token.ThrowIfCancellationRequested();
            try
            {
                var endpoint = await prepare(Connected);
                cancel.Token.ThrowIfCancellationRequested();
                return endpoint;
            }
            catch (HostError error) when (!connected && error.Message == PersonalHost.Offline &&
                (minimized || attempt == 0))
            {
                await Task.Delay(minimized ? 2500 : 450, cancel.Token);
            }
        }
    }

    internal static string Navigation(Status code)
    {
        var hint = code switch
        {
            Status.ValidProxyAuthenticationRequired => "代理要求身份验证，请检查代理排除列表。",
            Status.HostNameNotResolved => "DNS 解析失败，请检查 MagicDNS 和代理 DNS 设置。",
            Status.Timeout => "连接超时，请检查代理、VPN 和防火墙。",
            Status.CertificateCommonNameIsIncorrect or Status.CertificateExpired or Status.CertificateRevoked
                or Status.CertificateIsInvalid or Status.ClientCertificateContainsErrors =>
                "HTTPS 证书验证失败，请检查证书、系统时间和信任链。",
            Status.ServerUnreachable or Status.CannotConnect or Status.ConnectionReset or Status.Disconnected
                or Status.ConnectionAborted => "无法连接服务，请检查代理绕过规则和网络连接。",
            _ => "请检查服务状态和网络设置。"
        };
        return $"工作区页面加载失败（{code}）。{hint}";
    }

    internal enum Stage { Prepare, Worker, Gateway, Local, Navigation, Preference, Recovery }
    internal enum Failure { Error, Timeout, Offline, Skip, DnsMismatch, FakeIp, Tls, Dns, Connection }

    internal static void Log(string root, Stage stage, Failure failure, Status? code = null)
    {
        try
        {
            var logs = Path.Combine(root, "logs");
            var file = Path.Combine(logs, "desktop.log");
            if (!Directory.Exists(logs) || new DirectoryInfo(root).LinkTarget != null ||
                new DirectoryInfo(logs).LinkTarget != null || new FileInfo(file).LinkTarget != null) return;
            File.AppendAllText(file, $"{stage} {code?.ToString() ?? failure.ToString()}{Environment.NewLine}");
        }
        catch { /* A diagnostic must never interrupt recovery. */ }
    }
}
