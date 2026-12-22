using Microsoft.Web.WebView2.Core;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

namespace ExamNotebook;

internal static class WebProxyOptions
{
    [StructLayout(LayoutKind.Sequential)]
    struct UserProxy
    {
        public int AutoDetect;
        public nint Script, Server, Bypass;
    }

    [DllImport("winhttp.dll")]
    static extern bool WinHttpGetIEProxyConfigForCurrentUser(out UserProxy config);
    [DllImport("kernel32.dll")]
    static extern nint GlobalFree(nint pointer);

    internal static CoreWebView2EnvironmentOptions Current()
    {
        if (!WinHttpGetIEProxyConfigForCurrentUser(out var config)) return new();
        try
        {
            return Manual(Marshal.PtrToStringUni(config.Server), Marshal.PtrToStringUni(config.Bypass),
                config.Script != 0);
        }
        finally
        {
            GlobalFree(config.Script);
            GlobalFree(config.Server);
            GlobalFree(config.Bypass);
        }
    }

    // Never pass credentials or untrusted argument delimiters to Chromium.
    // With no explicit server or an explicit PAC, retain native proxy discovery.
    internal static CoreWebView2EnvironmentOptions Manual(string? server, string? bypass, bool pac)
    {
        var options = new CoreWebView2EnvironmentOptions();
        if (pac || string.IsNullOrWhiteSpace(server)) return options;
        var servers = server.Split([';', ' '], StringSplitOptions.RemoveEmptyEntries);
        if (servers.Length == 0 || servers.Any(s => s.StartsWith("--") || !Regex.IsMatch(s,
            @"\A(?:(?:http|https|ftp|socks)=)?(?:(?:http|https|socks[45]?)://)?(?:[a-z0-9._-]+|\[[a-f0-9:]+\])(?::[0-9]+)?\z",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))) return options;
        var rules = (bypass ?? "").Split([';', ',', ' '], StringSplitOptions.RemoveEmptyEntries)
            .Where(s => !s.Equals("<-loopback>", StringComparison.OrdinalIgnoreCase)).ToList();
        if (rules.Any(s => !Regex.IsMatch(s, @"\A[\p{L}\p{N}._*:/<>\[\]%-]+\z"))) return options;
        rules.AddRange(["localhost", "127.0.0.1", "[::1]", "*.ts.net", "100.64.0.0/10"]);
        options.AdditionalBrowserArguments =
            $"--proxy-server={string.Join(';', servers)} --proxy-bypass-list={string.Join(';', rules)}";
        return options;
    }
}
