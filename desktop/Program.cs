using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;

namespace ExamNotebook;

internal record Layout(string Root, string Python, string Config, string Scope)
{
    public static Layout Resolve(string[] args)
    {
#if C31_PREVIEW
        // Explicit preview builds never default to the daily workspace, even
        // when launched directly from Explorer or a configured developer shell.
        var localRoot = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (string.IsNullOrWhiteSpace(localRoot) || !Path.IsPathFullyQualified(localRoot))
            throw new DirectoryNotFoundException();
        var preview = Path.Combine(localRoot, "ExamNotebook-C31-Dev");
        var previewConfig = Path.Combine(preview, "config");
        Environment.SetEnvironmentVariable("LOCALAPPDATA", preview);
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_CONFIG_DIR", previewConfig);
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_DATA_DIR", Path.Combine(preview, "workspace"));
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_DATA_DIR", ActivePath(previewConfig));
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_SECRET_KEY", null);
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", null);
        Environment.SetEnvironmentVariable("EXAMNOTEBOOK_MODEL_DIR", null);
        Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER", null);
#endif
        var home = AppContext.BaseDirectory;
        var portable = File.Exists(Path.Combine(home, "portable.json")) ||
                       Directory.Exists(Path.Combine(home, "runtime", "python"));
        var root = home;
        if (!portable)
        {
            if (args is ["--dev", var path]) root = Path.GetFullPath(path);
            else
            {
                var dir = new DirectoryInfo(home);
                while (dir != null && !File.Exists(Path.Combine(dir.FullName, "desktop", "ExamNotebook.csproj")))
                    dir = dir.Parent;
                root = dir?.FullName ?? throw new DirectoryNotFoundException();
            }
        }
        var python = Path.Combine(root, portable ? @"runtime\python\python.exe" : @".venv\Scripts\python.exe");
        string? Env(string name) => Environment.GetEnvironmentVariable(name)?.Trim() is { Length: > 0 } s ? s : null;
        var local = Env("LOCALAPPDATA") ?? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var config = Env("EXAMNOTEBOOK_CONFIG_DIR") ?? Path.Combine(local, "ExamNotebook");
        if (!Path.IsPathFullyQualified(config)) throw new InvalidDataException();
        var data = ActivePath(config);
        var pending = Path.Combine(config, "workspace-next.json");
        if (File.Exists(pending))
        {
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(pending));
                var next = doc.RootElement.GetProperty("path").GetString();
                if (Path.IsPathFullyQualified(next ?? "") && File.Exists(Path.Combine(next!, "workspace.sqlite3")))
                    data = next!;
            }
            catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException or IOException) { }
        }
        return new(root, python, config, ScopeFor(data));
    }

    internal static string ActivePath(string config)
    {
        var location = Path.Combine(config, "workspace-location.json");
        var data = Environment.GetEnvironmentVariable("EXAMNOTEBOOK_DATA_DIR")?.Trim();
        if (string.IsNullOrEmpty(data)) data = Path.Combine(config, "workspace");
        if (File.Exists(location))
        {
            using var doc = JsonDocument.Parse(File.ReadAllText(location));
            data = doc.RootElement.GetProperty("path").GetString()?.Trim() ?? throw new InvalidDataException();
        }
        return data;
    }

    // Python may have rejected the scheduled workspace. Only the committed path
    // determines the WebView profile, never the unverified request.
    public string CommittedProfile() => Path.Combine(Config, "desktop", ScopeFor(ActivePath(Config)));

    [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern SafeFileHandle CreateFile(string path, uint access, uint share, nint security,
        uint mode, uint flags, nint template);
    [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint length, uint flags);

    internal static string ScopeFor(string data)
    {
        if (!Path.IsPathFullyQualified(data)) throw new InvalidDataException();
        var dir = new DirectoryInfo(Path.GetFullPath(data));
        var rest = new Stack<string>();
        while (!dir.Exists)
        {
            rest.Push(dir.Name);
            dir = dir.Parent ?? throw new DirectoryNotFoundException();
        }
        // Resolve junctions even when creating the last components for the first time.
        using var file = CreateFile(dir.FullName, 0, 7, 0, 3, 0x02000000, 0);
        var buffer = new StringBuilder(32768);
        if (file.IsInvalid || GetFinalPathNameByHandle(file, buffer, (uint)buffer.Capacity, 0) is 0 or >= 32768)
            throw new IOException();
        var full = Path.Combine([buffer.ToString(), .. rest]);
        full = Path.TrimEndingDirectorySeparator(full).ToUpperInvariant();
        return Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(full)))[..32];
    }
}

internal sealed class SingleInstance : IDisposable
{
    readonly Mutex mutex;
    readonly string pipe;
    readonly CancellationTokenSource stop = new();
    public bool Primary { get; }

    public SingleInstance(string scope)
    {
        pipe = $"ExamNotebook.{System.Diagnostics.Process.GetCurrentProcess().SessionId}.{scope}";
        mutex = new Mutex(false, @"Local\" + pipe, out bool created);
        Primary = created; // lifetime is the open handle, not thread ownership
    }

    [DllImport("user32")]
    static extern bool AllowSetForegroundWindow(uint processId);

    public void Notify()
    {
        using var client = new NamedPipeClientStream(".", pipe, PipeDirection.InOut,
            PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
        client.Connect(5000);
        var bytes = new byte[4];
        using var timeout = new CancellationTokenSource(2000);
        client.ReadExactlyAsync(bytes, timeout.Token).AsTask().GetAwaiter().GetResult();
        AllowSetForegroundWindow(BitConverter.ToUInt32(bytes));
        client.WriteByte(1);
    }

    public async Task Listen(Action activate)
    {
        while (!stop.IsCancellationRequested)
        {
            using var server = new NamedPipeServerStream(pipe, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
            try
            {
                await server.WaitForConnectionAsync(stop.Token);
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stop.Token);
                timeout.CancelAfter(2000);
                await server.WriteAsync(BitConverter.GetBytes(Environment.ProcessId), timeout.Token);
                byte[] message = new byte[1];
                if (await server.ReadAsync(message, timeout.Token) == 1 && message[0] == 1) activate();
            }
            catch (IOException) { }
            catch (OperationCanceledException) { }
        }
    }

    public void Dispose()
    {
        stop.Cancel();
        mutex.Dispose();
    }
}

internal static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        try
        {
            var layout = Layout.Resolve(args.Where(x => x != "--minimized").ToArray());
            using var instance = new SingleInstance(layout.Scope);
            if (!instance.Primary) { instance.Notify(); return 0; }
            using var form = new MainWindow(layout, minimized: args.Contains("--minimized"));
            form.Shown += (_, _) => _ = instance.Listen(form.Restore);
            Application.Run(form);
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show($"无法启动。请检查工作区位置和目录权限，或稍后重试。\n诊断编号  EN-{error.HResult:X8}",
                "ExamNotebook", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
