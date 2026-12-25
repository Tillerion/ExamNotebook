using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ExamNotebook;

internal readonly record struct WebViewZoomSettings(
    bool IsZoomControlEnabled,
    bool IsPinchZoomEnabled,
    double TargetZoomFactor);

internal static class ZoomPolicy
{
    internal const double DefaultZoomFactor = 1.0;
    internal const double ResetTolerance = 1e-6;

    internal static WebViewZoomSettings RequiredSettings =>
        new(
            IsZoomControlEnabled: false,
            IsPinchZoomEnabled: false,
            TargetZoomFactor: DefaultZoomFactor);

    internal static bool NeedsReset(double zoomFactor) =>
        !double.IsFinite(zoomFactor) || Math.Abs(zoomFactor - DefaultZoomFactor) > ResetTolerance;

    internal static void Apply(CoreWebView2Settings settings)
    {
        settings.IsZoomControlEnabled = RequiredSettings.IsZoomControlEnabled;
        settings.IsPinchZoomEnabled = RequiredSettings.IsPinchZoomEnabled;
    }

    internal static bool ResetIfDrifted(WebView2 view)
    {
        if (view.IsDisposed || view.Disposing) return false;
        if (!NeedsReset(view.ZoomFactor)) return false;
        view.ZoomFactor = DefaultZoomFactor;
        return true;
    }
}
