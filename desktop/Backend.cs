using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace ExamNotebook;

internal sealed class ChildJob : IDisposable
{
    public readonly string Name = @"Local\ExamNotebook.Job." + Guid.NewGuid().ToString("N");
    readonly SafeFileHandle handle;

    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimits
    {
        public long ProcessTime, JobTime;
        public uint Flags;
        public nuint MinWorkingSet, MaxWorkingSet;
        public uint ActiveProcesses;
        public nuint Affinity;
        public uint Priority, Scheduling;
        public ulong Reads, Writes, Other, ReadBytes, WriteBytes, OtherBytes;
        public nuint ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
    }

    [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern SafeFileHandle CreateJobObject(nint attributes, string name);
    [DllImport("kernel32", SetLastError = true)]
    static extern bool SetInformationJobObject(SafeFileHandle job, int kind, ref ExtendedLimits data, int length);
    [DllImport("kernel32", SetLastError = true)]
    static extern bool AssignProcessToJobObject(SafeFileHandle job, SafeProcessHandle process);
    [DllImport("kernel32", SetLastError = true)]
    static extern bool IsProcessInJob(SafeProcessHandle process, SafeFileHandle job, out bool inside);

    public ChildJob()
    {
        handle = CreateJobObject(0, Name);
        var limits = new ExtendedLimits { Flags = 0x2000 }; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (handle.IsInvalid || !SetInformationJobObject(handle, 9, ref limits, Marshal.SizeOf<ExtendedLimits>()))
        {
            var error = new Win32Exception();
            handle.Dispose();
            throw error;
        }
    }

    public void Attach(Process process)
    {
        if (!AssignProcessToJobObject(handle, process.SafeHandle)) throw new Win32Exception();
    }

    public bool Contains(Process process) =>
        IsProcessInJob(process.SafeHandle, handle, out var inside) && inside;

    public void Dispose() => handle.Dispose();
}

internal sealed class Backend : IDisposable
{
    readonly ChildJob job = new();
    Process? child;
    Task? stopping;
    readonly System.Collections.Concurrent.ConcurrentDictionary<string, TaskCompletionSource<bool>> catalogReplies = new();
    readonly System.Collections.Concurrent.ConcurrentDictionary<string, TaskCompletionSource<string>> sourceLocalReplies = new();

    internal async Task ReadCatalogReplies(StreamReader reader)
    {
        try
        {
            while (await reader.ReadLineAsync() is string line)
            {
                if (line.Split(' ') is ["DIRECTORY", var ticket, var result] &&
                    catalogReplies.TryGetValue(ticket, out var reply))
                {
                    reply.TrySetResult(result == "ok");
                    continue;
                }
                if (line.StartsWith("SOURCE_LOCAL ", StringComparison.Ordinal))
                {
                    var parts = line.Split(' ', 3);
                    if (parts.Length == 3 && sourceLocalReplies.TryGetValue(parts[1], out var localReply))
                        localReply.TrySetResult(parts[2]);
                }
            }
        }
        catch (IOException) { }
        catch (ObjectDisposedException) { }
        finally
        {
            foreach (var reply in catalogReplies.Values) reply.TrySetResult(false);
            foreach (var (ticket, reply) in sourceLocalReplies)
                reply.TrySetResult($"{{\"ticket\":\"{ticket}\",\"ok\":false,\"code\":\"pipe_closed\"}}");
        }
    }

    internal async Task<bool> Catalog(string command)
    {
        if (!Alive || child == null) return false;
        var ticket = command.Split(':')[1];
        var reply = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (!catalogReplies.TryAdd(ticket, reply)) return false;
        try
        {
            await child.StandardInput.WriteLineAsync(command);
            return await reply.Task.WaitAsync(TimeSpan.FromSeconds(25)) && Alive;
        }
        finally { catalogReplies.TryRemove(ticket, out _); }
    }

    internal async Task<string?> SourceLocal(string command)
    {
        if (!Alive || child == null) return null;
        var parts = command.Split(':');
        if (parts.Length != 4) return null;
        var ticket = parts[1];
        var reply = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (!sourceLocalReplies.TryAdd(ticket, reply)) return null;
        try
        {
            await child.StandardInput.WriteLineAsync(command);
            var json = await reply.Task.WaitAsync(TimeSpan.FromSeconds(25));
            return Alive ? json : null;
        }
        finally { sourceLocalReplies.TryRemove(ticket, out _); }
    }
    public event Action? Exited;

    internal static bool Matches(byte[] key, int port, string nonce, string proof)
    {
        var expected = HMACSHA256.HashData(key, Encoding.ASCII.GetBytes($"{port}:{nonce}"));
        return proof.Length == 64 && CryptographicOperations.FixedTimeEquals(
            Encoding.ASCII.GetBytes(Convert.ToHexStringLower(expected)), Encoding.ASCII.GetBytes(proof));
    }

    public bool Alive => child is { HasExited: false } && stopping is null;

    static readonly HashSet<string> CodexDiagKeys = new(StringComparer.Ordinal)
    {
        "phase", "kind", "exc", "elapsed", "events", "bytes", "thinking", "text", "last"
    };

    static bool IsSafeDiagValue(ReadOnlySpan<char> value)
    {
        if (value.IsEmpty || value.Length > 48) return false;
        foreach (var ch in value)
        {
            if (!((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                  (ch >= '0' && ch <= '9') || ch is '_' or '-' or '.'))
                return false;
        }
        return true;
    }

    internal static string? SanitizeCodexDiag(string text)
    {
        var idx = text.IndexOf("CODEX_DIAG ", StringComparison.Ordinal);
        if (idx < 0) return null;
        var tokens = text[idx..].Split(' ', StringSplitOptions.RemoveEmptyEntries);
        if (tokens.Length < 3 || tokens[0] != "CODEX_DIAG") return null;
        var safe = new List<string>(tokens.Length) { "CODEX_DIAG" };
        var seen = new HashSet<string>(StringComparer.Ordinal);
        for (var i = 1; i < tokens.Length; ++i)
        {
            var sep = tokens[i].IndexOf('=');
            if (sep <= 0 || sep >= tokens[i].Length - 1) continue;
            var key = tokens[i][..sep];
            if (!CodexDiagKeys.Contains(key) || !seen.Add(key)) continue;
            var val = tokens[i].AsSpan(sep + 1);
            if (!IsSafeDiagValue(val)) continue;
            safe.Add(tokens[i]);
        }
        if (!seen.Contains("phase") || !seen.Contains("kind")) return null;
        return string.Join(' ', safe);
    }

    // Ignore arbitrary text (including traceback paths and exception messages).
    // Bound both unfinished lines and writes, even for a noisy or broken worker.
    internal static async Task DrainErrors(Stream source, string? log)
    {
        const int MaxCodexDiagLines = 200;
        var buffer = new byte[8192];
        var line = new byte[512];
        int length = 0;
        int diagCount = 0;
        var recorded = new HashSet<string>();
        try
        {
            int n;
            while ((n = await source.ReadAsync(buffer).ConfigureAwait(false)) > 0)
            {
                for (var i = 0; i < n; ++i)
                {
                    if (buffer[i] != '\n')
                    {
                        if (length < line.Length) line[length++] = buffer[i];
                        continue;
                    }
                    var text = Encoding.ASCII.GetString(line, 0, length).TrimEnd('\r');
                    length = 0;
                    if (log is null) continue;
                    var diag = SanitizeCodexDiag(text);
                    if (diag is not null)
                    {
                        if (diagCount >= MaxCodexDiagLines) continue;
                        ++diagCount;
                        try
                        {
                            if (new FileInfo(log).LinkTarget is not null) continue;
                            await File.AppendAllTextAsync(log, $"sidecar stderr {diag}\n").ConfigureAwait(false);
                        }
                        catch (Exception) { log = null; } // Keep draining after a failed write.
                        continue;
                    }
                    var code = text switch
                    {
                        _ when text.StartsWith("TimeoutError:", StringComparison.Ordinal) => "timeout",
                        _ when text.StartsWith("httpx.RemoteProtocolError:", StringComparison.Ordinal) => "transport",
                        _ when text.StartsWith("ConnectionResetError:", StringComparison.Ordinal) => "reset",
                        _ when text.StartsWith("ERROR:", StringComparison.Ordinal) => "server-error",
                        _ when text.EndsWith(", in stream_run", StringComparison.Ordinal) => "frame stream_run",
                        _ when text.EndsWith(", in relay", StringComparison.Ordinal) => "frame relay",
                        _ when text.EndsWith(", in proxy", StringComparison.Ordinal) => "frame proxy",
                        _ => null
                    };
                    if (code is null || !recorded.Add(code)) continue;
                    try
                    {
                        if (new FileInfo(log).LinkTarget is not null) continue;
                        await File.AppendAllTextAsync(log, $"sidecar stderr {code}\n").ConfigureAwait(false);
                    }
                    catch (Exception) { log = null; } // Keep draining after a failed write.
                }
            }
        }
        catch (Exception ex) when (ex is IOException or ObjectDisposedException) { }
    }

    internal async Task<(Process Process, byte[] Key)> Launch(Layout layout, string[] args,
        Action<ProcessStartInfo>? configure = null)
    {
        var start = new ProcessStartInfo(layout.Python)
        {
            WorkingDirectory = layout.Root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
        };
        foreach (var arg in new[] { "-I", "-B", "-X", "utf8", Path.Combine(layout.Root, "desktop", "sidecar.py") })
            start.ArgumentList.Add(arg);
        foreach (var arg in args) start.ArgumentList.Add(arg);
        if (args.Length == 0)
        {
            start.Environment["EXAMNOTEBOOK_CONFIG_DIR"] = layout.Config;
            start.Environment["EXAMNOTEBOOK_DATA_DIR"] = Layout.ActivePath(layout.Config);
        }
        configure?.Invoke(start);
        child = Process.Start(start) ?? throw new InvalidOperationException();
        job.Attach(child);
        var diagnostics = args.Length > 0 && args[0] is "gateway" or "worker"
            ? start.Environment["EXAM_CLOUD_LOG"] : null;
        _ = DrainErrors(child.StandardError.BaseStream, diagnostics);
        var key = RandomNumberGenerator.GetBytes(32);
        await child.StandardInput.WriteLineAsync($"{job.Name} {Convert.ToHexString(key)}");
        return (child, key);
    }

    internal void Abort() => job.Dispose();

    internal void MonitorExit()
    {
        child!.Exited += (_, _) => Exited?.Invoke();
        child.EnableRaisingEvents = true;
    }

    public async Task<Uri> StartAsync(Layout layout, CancellationToken cancel)
    {
        var (child, key) = await Launch(layout, []);
        var line = await child.StandardOutput.ReadLineAsync(cancel);
        var parts = line?.Split(' ');
        if (parts is not ["EXAM/1", var portStr, var pidStr] ||
            !int.TryParse(portStr, out var port) || port is < 1 or > 65535 || !int.TryParse(pidStr, out var pid))
            throw new InvalidDataException();
        _ = child.StandardOutput.BaseStream.CopyToAsync(Stream.Null);
        using var python = Process.GetProcessById(pid);
        if (!job.Contains(python)) throw new InvalidDataException();
        var origin = new Uri($"http://127.0.0.1:{port}/");
        using var http = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false });
        while (!child.HasExited && !python.HasExited)
        {
            cancel.ThrowIfCancellationRequested();
            var nonce = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            using var request = new HttpRequestMessage(HttpMethod.Get, new Uri(origin, "_desktop/identity"));
            request.Headers.Add("X-Exam-Challenge", nonce);
            try
            {
                using var reply = await http.SendAsync(request, cancel);
                if (reply.StatusCode != System.Net.HttpStatusCode.OK ||
                    !Matches(key, port, nonce, await reply.Content.ReadAsStringAsync(cancel)) ||
                    child.HasExited || python.HasExited)
                    throw new InvalidDataException();
                MonitorExit();
                return origin;
            }
            catch (HttpRequestException) when (!child.HasExited)
            {
                await Task.Delay(120, cancel);
            }
        }
        throw new InvalidOperationException();
    }

    internal bool Owns(int pid)
    {
        using var python = Process.GetProcessById(pid);
        return job.Contains(python) && !python.HasExited;
    }

    internal static async Task<bool> WaitForExit(Process child, ChildJob job, TimeSpan timeout)
    {
        using var deadline = new CancellationTokenSource(timeout);
        try { await child.WaitForExitAsync(deadline.Token); return true; }
        catch (OperationCanceledException) { job.Dispose(); return false; }
    }

    public Task StopAsync() => stopping ??= Shutdown();

    async Task Shutdown()
    {
        if (child is null || child.HasExited) return;
        try { child.StandardInput.Close(); } // private EOF, no remotely callable stop endpoint
        catch (IOException) { } // broken pipe during concurrent child exit
        if (!await WaitForExit(child, job, TimeSpan.FromSeconds(25)))
            await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(5));
    }

    public void Dispose()
    {
        job.Dispose();
        child?.Dispose();
    }
}
