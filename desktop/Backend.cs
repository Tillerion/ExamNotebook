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
    public event Action? Exited;

    internal static bool Matches(byte[] key, int port, string nonce, string proof)
    {
        var expected = HMACSHA256.HashData(key, Encoding.ASCII.GetBytes($"{port}:{nonce}"));
        return proof.Length == 64 && CryptographicOperations.FixedTimeEquals(
            Encoding.ASCII.GetBytes(Convert.ToHexStringLower(expected)), Encoding.ASCII.GetBytes(proof));
    }

    public async Task<Uri> StartAsync(Layout layout, CancellationToken cancel)
    {
        var start = new ProcessStartInfo(layout.Python)
        {
            WorkingDirectory = layout.Root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
        };
        foreach (var arg in new[] { "-I", "-B", "-X", "utf8", Path.Combine(layout.Root, "desktop", "sidecar.py") })
            start.ArgumentList.Add(arg);
        child = Process.Start(start) ?? throw new InvalidOperationException();
        job.Attach(child);
        _ = child.StandardError.BaseStream.CopyToAsync(Stream.Null);
        var key = RandomNumberGenerator.GetBytes(32);
        await child.StandardInput.WriteLineAsync($"{job.Name} {Convert.ToHexString(key)}");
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
                child.Exited += (_, _) => Exited?.Invoke();
                child.EnableRaisingEvents = true;
                return origin;
            }
            catch (HttpRequestException) when (!child.HasExited)
            {
                await Task.Delay(120, cancel);
            }
        }
        throw new InvalidOperationException();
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
        await WaitForExit(child, job, TimeSpan.FromSeconds(10));
    }

    public void Dispose()
    {
        job.Dispose();
        child?.Dispose();
    }
}
