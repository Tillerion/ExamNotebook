namespace ExamNotebook;

internal static class DesktopCommands
{
    static bool IsLowerHex32(string value) =>
        value.Length == 32 && value.All(c => c is (>= '0' and <= '9') or (>= 'a' and <= 'f'));

    static bool IsLowerUuid(string value) =>
        value.Length == 36 &&
        Guid.TryParseExact(value, "D", out _) &&
        value.All(c => c is (>= '0' and <= '9') or (>= 'a' and <= 'f') or '-');

    // Called only from CoreWebView2.WebMessageReceived (top document).
    // Frame.WebMessageReceived is deliberately not registered.
    internal static string? Read(Uri origin, string current, string source, string? document,
        string message, bool online, bool codex)
    {
        if (document == null || document.Length != 32 || current != source ||
            !Links.Workspace(origin, current) || message.Length > 160 ||
            !message.StartsWith(document + ":", StringComparison.Ordinal)) return null;
        var command = message[33..];
        if (online && codex && command.Split(':') is ["catalog" or "verify", var ticket]
            && IsLowerHex32(ticket))
            return command;
        if (online && command.Split(':') is ["openSourceLocal" or "syncSourceLocal", var localTicket, var notebookId, var sourceId]
            && IsLowerHex32(localTicket) && IsLowerUuid(notebookId) && IsLowerUuid(sourceId))
            return command;
        return command switch
        {
            "reset-password" when online || origin.IsLoopback => command,
            "mode" or "tray" or "proxy" or "codex" => command,
            "copy" or "local" when online => command,
            "login" when online && codex => command,
            "logs" when online || origin.IsLoopback => command,
            _ => null
        };
    }

    internal static string? Question(string command, HostMode mode) => command switch
    {
        "reset-password" => "重置远程访问密码并让所有设备退出登录？请先同步离线内容并保存草稿。",
        "login" => "在系统浏览器中重新登录这台电脑的 Codex 订阅？完成后，旧登录下的请求将取消。",
        "local" => "切回单机并打开本机模型和密钥设置？其他设备的连接将暂停。完成后可从系统托盘一键恢复个人联网。",
        "mode" when mode.Online => "停止个人联网并切回单机？手机和平板将断开。",
        "mode" => "开启个人联网，允许通过 Tailscale 访问本机工作区？",
        "tray" => mode.MinimizeToTray ? "关闭窗口时完全退出并停止联网服务？" : "关闭窗口时保留联网服务并最小化到托盘？",
        "proxy" => mode.AllowSystemProxy ? "停用联网服务的系统代理？" : "允许联网服务使用这台电脑的系统代理？",
        "codex" => mode.AllowLocalCodex ? "停止向个人联网设备提供订阅推理？" : "允许个人联网设备使用本机 Codex 订阅进行推理？",
        _ => null
    };

    internal static Uri? ConsentUrl(string? line) =>
        line is { Length: > 44 and <= 8192 } &&
        line.StartsWith("https://auth.openai.com/api/accounts/authorize?", StringComparison.Ordinal) &&
        !line.Any(c => char.IsWhiteSpace(c) || char.IsControl(c) || c is '#' or '\\' or '"') &&
        Uri.TryCreate(line, UriKind.Absolute, out var uri) && uri.Query.Length > 1 ? uri : null;

    internal static async Task<bool> Login(Layout layout, Action<Uri> open, CancellationToken token)
    {
        using var process = new Backend();
        var (child, _) = await process.Launch(layout, ["consent"]);
        using var cancel = token.Register(process.Abort);
        var link = ConsentUrl(await child.StandardOutput.ReadLineAsync(token));
        if (link == null) return false;
        token.ThrowIfCancellationRequested();
        open(link);
        await child.WaitForExitAsync(token);
        return child.ExitCode == 0;
    }
}
