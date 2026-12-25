using System.Diagnostics;
using Microsoft.Web.WebView2.Core;

namespace ExamNotebook;

internal sealed partial class MainWindow
{
    FlowLayoutPanel? downloadNotice;

    internal static bool SavedFile(string path, string actual, long received, ulong? total)
    {
        if (received <= 0 || (total > 0 && total != (ulong)received) ||
            !Path.IsPathFullyQualified(path) || !string.Equals(path, actual, StringComparison.OrdinalIgnoreCase)) return false;
        var file = new FileInfo(path);
        return file.Exists && file.Length == received;
    }

    void DownloadResult(string details, string state, string message, string? path = null)
    {
        try
        {
            var root = new DirectoryInfo(host.Root);
            var logs = new DirectoryInfo(Path.Combine(root.FullName, "logs"));
            var file = new FileInfo(Path.Combine(logs.FullName, "downloads.log"));
            if (root.LinkTarget == null && logs.LinkTarget == null && file.LinkTarget == null)
            {
                logs.Create();
                File.AppendAllText(file.FullName, $"{details} {state}{Environment.NewLine}");
            }
        }
        catch { /* Diagnostics are optional. */ }
        if (closing || IsDisposed) return;
        downloadNotice?.Dispose();
        var bar = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Top, Padding = new Padding(6) };
        downloadNotice = bar;
        bar.Controls.Add(new Label { AutoSize = true, Text = message, Margin = new Padding(6, 7, 6, 0) });
        if (path != null)
        {
            var folder = new Button { Text = "打开所在文件夹", AutoSize = true };
            folder.Click += (_, _) =>
            {
                try
                {
                    var dir = Path.GetDirectoryName(path);
                    if (!Directory.Exists(dir)) throw new DirectoryNotFoundException();
                    Process.Start(new ProcessStartInfo(dir) { UseShellExecute = true });
                }
                catch { Notice("无法打开所在文件夹，请检查目录是否可用。"); }
            };
            bar.Controls.Add(folder);
        }
        var dismiss = new Button { Text = "关闭", AutoSize = true };
        dismiss.Click += (_, _) => bar.Dispose();
        bar.Controls.Add(dismiss);
        Controls.Add(bar);
    }

    void StartDownload(object? sender, CoreWebView2DownloadStartingEventArgs e)
    {
        var deferral = e.GetDeferral();
        e.Handled = true;
        if (closing || IsDisposed || !IsHandleCreated)
        {
            e.Cancel = true;
            deferral.Complete();
            return;
        }
        // Leave the WebView callback before entering the native dialog message loop.
        BeginInvoke(() =>
        {
            var details = "unknown";
            try
            {
                var op = e.DownloadOperation;
                var scheme = Uri.TryCreate(op.Uri, UriKind.Absolute, out var uri) &&
                    uri.Scheme is "http" or "https" or "blob" or "data" ? uri.Scheme : "other";
                var mime = op.MimeType is "image/png" or "image/svg+xml" or "application/pdf" or "text/markdown"
                    ? op.MimeType : "other";
                details = $"{scheme} {mime} {op.TotalBytesToReceive}";
                bool Allowed() => !closing && !switching && Alive && !view.IsDisposed && view.CoreWebView2 != null &&
                    Links.Workspace(origin, view.CoreWebView2.Source) && Links.Download(origin, op.Uri);
                if (!Allowed())
                {
                    e.Cancel = true;
                    DownloadResult(details, "Rejected", "已拒绝下载，请从当前工作区重新导出。");
                    return;
                }
                var path = save(Path.GetFileName(e.ResultFilePath));
                if (path == null || !Allowed())
                {
                    e.Cancel = true;
                    if (path == null) DownloadResult(details, "Cancelled", "已取消保存。");
                    else DownloadResult(details, "RejectedAfterDialog", "工作区已变化，已拒绝下载。");
                    return;
                }
                e.ResultFilePath = path;
                void Finished(object? _, object args)
                {
                    if (op.State == CoreWebView2DownloadState.InProgress) return;
                    op.StateChanged -= Finished;
                    downloads--;
                    try
                    {
                        if (op.State != CoreWebView2DownloadState.Completed)
                            DownloadResult(details, "Interrupted", "下载已中断，请重新导出。");
                        else if (!SavedFile(path, op.ResultFilePath, op.BytesReceived, op.TotalBytesToReceive))
                            DownloadResult(details, "Mismatch", "无法确认文件完整，请检查保存位置和文件大小。");
                        else
                            DownloadResult(details, $"Completed {op.BytesReceived}", "已保存。", path);
                    }
                    catch { DownloadResult(details, "CheckError", "无法核实保存结果，请检查文件。"); }
                }
                op.StateChanged += Finished;
                downloads++;
            }
            catch
            {
                e.Cancel = true;
                DownloadResult(details, "Error", "保存出错，请检查路径与写入权限。");
            }
            finally { deferral.Complete(); }
        });
    }
}
