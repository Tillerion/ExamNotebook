using System.Diagnostics;
using System.Net;
using FailureCode = ExamNotebook.PersonalStartup.Failure;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ExamNotebook;

[JsonUnmappedMemberHandling(JsonUnmappedMemberHandling.Disallow)]
internal sealed record HostMode(
    [property: JsonRequired] string Mode = "local",
    [property: JsonRequired] bool MinimizeToTray = true,
    [property: JsonRequired] bool AllowSystemProxy = true,
    [property: JsonRequired] bool AllowLocalCodex = true)
{
    [JsonIgnore] public bool Online => Mode == "personal";
    static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    internal static HostMode Load(string file)
    {
        try
        {
            var result = JsonSerializer.Deserialize<HostMode>(File.ReadAllText(file), Json);
            if (result?.Mode is "local" or "personal") return result;
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException) { }
        return new();
    }

    internal HostMode Preference(bool temporaryLocal) => temporaryLocal ? this with { Mode = "personal" } : this;

    internal void Save(string file)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        var temp = file + "." + Guid.NewGuid().ToString("N");
        try
        {
            File.WriteAllText(temp, JsonSerializer.Serialize(this, Json));
            File.Move(temp, file, true);
        }
        finally { File.Delete(temp); }
    }
}

internal record Endpoint(Uri Origin, string? Ip, int WorkerPort = 18311);
internal sealed class HostError(string message, FailureCode code = FailureCode.Error) : Exception(message)
{
    internal FailureCode Code => code;
}

internal class PersonalHost(Layout layout)
{
    internal readonly string Root = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA")
        ?? throw new DirectoryNotFoundException(), "ExamNotebook-PersonalCloud");

    void Configure(ProcessStartInfo start, string role, HostMode mode, Endpoint? endpoint)
    {
        var env = start.Environment;
        env["EXAMNOTEBOOK_CLOUD"] = "1";
        env["EXAM_CLOUD_PROFILE"] = "personal";
        env["EXAM_CLOUD_ROOT"] = Root;
        env["EXAM_ACCOUNT"] = "owner";
        env["EXAMNOTEBOOK_CONFIG_DIR"] = layout.Config;
        env["EXAMNOTEBOOK_DATA_DIR"] = Layout.ActivePath(layout.Config);
        env["EXAM_PERSONAL_ALLOW_SYSTEM_PROXY"] = mode.AllowSystemProxy ? "1" : "0";
        env["EXAM_PERSONAL_ALLOW_LOCAL_CODEX"] = mode.AllowLocalCodex ? "1" : "0";
        env["EXAM_CLOUD_LOG"] = Path.Combine(Root, "logs", role + ".log");
        env.Remove("EXAM_CLIENT_ORIGINS");
        if (endpoint != null)
        {
            env["EXAM_BACKENDS"] = JsonSerializer.Serialize(new { owner = $"http://127.0.0.1:{endpoint.WorkerPort}" });
            env["EXAM_ORIGIN"] = endpoint.Origin.GetLeftPart(UriPartial.Authority);
        }
    }

    protected void PrivateDirectories()
    {
        using var identity = WindowsIdentity.GetCurrent();
        foreach (var path in new[] { Root, Path.Combine(Root, "tls"), Path.Combine(Root, "logs") })
        {
            var dir = Directory.CreateDirectory(path);
            if (dir.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new IOException();
            var acl = new DirectorySecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new FileSystemAccessRule(identity.User!, FileSystemRights.FullControl,
                InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None,
                AccessControlType.Allow));
            dir.SetAccessControl(acl);
            if (dir.Name == "tls")
            {
                var key = new FileInfo(Path.Combine(path, "node.key"));
                if (!key.Exists) continue;
                if (key.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new IOException();
                var fileAcl = new FileSecurity();
                fileAcl.SetAccessRuleProtection(true, false);
                fileAcl.AddAccessRule(new FileSystemAccessRule(identity.User!, FileSystemRights.FullControl,
                    AccessControlType.Allow));
                key.SetAccessControl(fileAcl);
            }
        }
    }

    internal static void RequireFree(params int[] ports)
    {
        var listeners = System.Net.NetworkInformation.IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners();
        foreach (var listener in listeners)
            if (ports.Contains(listener.Port))
                throw new HostError($"端口 {listener.Port} 被占用。请先关闭占用它的服务再重试。");
    }

    internal async Task ResetPassword(HostMode mode, string password, Func<Task<bool>> current)
    {
        using var pipe = new Backend();
        var (child, _) = await pipe.Launch(layout, ["reset-password"], s => Configure(s, "reset-password", mode, null));
        if (!await current()) throw new OperationCanceledException();
        await child.StandardInput.WriteLineAsync(JsonSerializer.Serialize(password));
        await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(20));
        if (child.ExitCode != 0) throw new HostError("无法重置。请确认已开启过个人联网，并检查密码格式和认证目录权限。");
    }

    public virtual async Task<Endpoint> Prepare(HostMode mode, bool reconfigure, Func<string> password, CancellationToken token, Action? online = null)
    {
        if (!reconfigure) RequireFree(18311, 8443);
        PrivateDirectories();
        using var probe = new Backend();
        var (process, _) = await probe.Launch(layout, [reconfigure ? "reconfigure" : "prepare"], s => Configure(s, "prepare", mode, null));
        // Terminate this probe and its status child even if a pipe read is stuck.
        using var registration = token.Register(probe.Abort);
        var line = await process.StandardOutput.ReadLineAsync(token);
        if (line == "ONLINE")
        {
            token.ThrowIfCancellationRequested();
            online?.Invoke();
            line = await process.StandardOutput.ReadLineAsync(token);
        }
        if (line == "PASSWORD")
        {
            token.ThrowIfCancellationRequested();
            var value = password();
            token.ThrowIfCancellationRequested();
            await process.StandardInput.WriteLineAsync(JsonSerializer.Serialize(value));
            line = await process.StandardOutput.ReadLineAsync(token);
        }
        await process.WaitForExitAsync(token);
        token.ThrowIfCancellationRequested();
        if (process.ExitCode == 0 && line?.Split(' ') is ["READY", var ip, var host])
            return new(new Uri($"https://{host}:8443/"), ip);
        throw new HostError(line switch
        {
            "NETWORK" => Offline,
            "18311" or "8443" => $"端口 {line} 被占用。请先关闭占用它的服务再重试。",
            "AUTH" => "个人账号不可用。请检查密码格式和认证目录权限。",
            "TLS" => "无法验证或续签证书。请检查 Tailscale HTTPS 授权和私钥目录。",
            _ => "请检查工作区位置、待迁移设置、密钥覆盖和 Python 依赖。"
        }, line switch { "NETWORK" => FailureCode.Offline, "TLS" => FailureCode.Tls, _ => FailureCode.Error });
    }

    internal static void ValidateDns(IEnumerable<IPAddress> addresses, string expected)
    {
        var ips = addresses.Select(a => a.IsIPv4MappedToIPv6 ? a.MapToIPv4() : a)
            .Where(a => a.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork).ToArray();
        if (ips.Any(a => a.GetAddressBytes() is [198, 18 or 19, _, _]))
            throw new HostError("MagicDNS 返回了 TUN 虚拟地址。请在代理的 Fake-IP 排除列表加入 *.ts.net，启用 Tailscale DNS 后重试。", FailureCode.FakeIp);
        if (ips.Length != 1 || ips[0].ToString() != expected || ips[0].GetAddressBytes() is not [100, >= 64 and <= 127, _, _])
            throw new HostError("MagicDNS 地址与本机不符，请检查 Tailscale DNS 和代理排除规则。", FailureCode.DnsMismatch);
    }

    public const string Offline = "请确认 Tailscale 已安装并上线，且本机有私网地址和 MagicDNS 名称。";

    public async Task Start(Backend backend, string role, Endpoint endpoint, HostMode mode, CancellationToken token)
    {
        var gateway = role == "gateway";
        var port = gateway ? endpoint.Origin.Port : endpoint.WorkerPort;
        List<string> args = [role, port.ToString()];
        if (gateway && endpoint.Ip != null) args.Add(endpoint.Ip);
        var (process, _) = await backend.Launch(layout, args.ToArray(), s => Configure(s, role, mode, endpoint));
        if ((await process.StandardOutput.ReadLineAsync(token))?.Split(' ') is not ["BOUND", var id, var bound]
            || bound != port.ToString() || !int.TryParse(id, out int pid) || !backend.Owns(pid))
            throw new HostError($"服务 {port} 启动失败，请检查端口、工作区独占锁和配置。");
        if (role == "worker" && mode.AllowLocalCodex)
            _ = backend.ReadCatalogReplies(process.StandardOutput);
        else
            _ = process.StandardOutput.BaseStream.CopyToAsync(Stream.Null);
        backend.MonitorExit();
        if (!gateway) return;
        var uri = endpoint.Origin;
        if (endpoint.Ip != null)
            ValidateDns(await Dns.GetHostAddressesAsync(uri.Host, token), endpoint.Ip);
        using var http = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false });
        using var response = await http.GetAsync(new Uri(uri, "auth/health"), token);
        if (!response.IsSuccessStatusCode || !backend.Alive || !backend.Owns(pid))
            throw new HostError("个人网关未就绪。");
    }
}
