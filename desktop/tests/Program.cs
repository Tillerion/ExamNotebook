using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using ExamNotebook;

internal static class Checks
{
    static int count;
    static void Check(bool ok, string name)
    {
        if (!ok) throw new InvalidOperationException(name);
        Console.WriteLine($"PASS {++count} {name}");
    }

    [STAThread]
    static void Main(string[] args)
    {
        if (args is ["--wait"]) { Thread.Sleep(10000); return; }
        if (args is ["--window", var root, var output])
        {
            // Integration fixture: exercise the real WebView, intercept only the
            // final OS handoffs so the test never opens a user's vault/browser.
            Application.EnableVisualStyles();
            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            Application.Run(new MainWindow(Layout.Resolve(["--dev", root]),
                uri => File.AppendAllText(Path.Combine(output, "routes.txt"), uri.OriginalString + "\n"),
                name => Path.Combine(output, Path.GetFileName(name))));
            return;
        }
        var origin = new Uri("http://127.0.0.1:49152/");
        Check(Links.Workspace(origin, origin + "#a"), "workspace");
        Check(!Links.Workspace(origin, origin + "api/v1/anything"), "no top-level document preview");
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
