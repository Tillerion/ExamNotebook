# Bounded local Windows.Media.Ocr WinRT worker.
# Reads a single JSON object from UTF-8 stdin and writes a single JSON line to UTF-8 stdout.
# Performs zero network access and disposes all WinRT streams and bitmaps deterministically.

$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Emit-Json($payload) {
    $json = $payload | ConvertTo-Json -Depth 7 -Compress
    [Console]::Out.WriteLine($json)
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]
} catch {
    Emit-Json @{
        available = $false
        reason = 'winrt_ocr_unavailable'
        language = $null
        available_languages = @()
        results = @()
    }
    exit 0
}

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

if ($null -eq $asTaskGeneric) {
    Emit-Json @{
        available = $false
        reason = 'winrt_async_bridge_unavailable'
        language = $null
        available_languages = @()
        results = @()
    }
    exit 0
}

function Await-WinRT($op, $resultType) {
    $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

try {
    $rawInput = [Console]::In.ReadToEnd()
    $req = if ([string]::IsNullOrWhiteSpace($rawInput)) { @{} } else { $rawInput | ConvertFrom-Json }
} catch {
    Emit-Json @{
        available = $false
        reason = 'invalid_worker_input'
        language = $null
        available_languages = @()
        results = @()
    }
    exit 1
}

$preferred = @()
if ($null -ne $req.preferred_languages) {
    $preferred = @($req.preferred_languages)
}
if ($preferred.Count -eq 0) {
    $preferred = @('zh-Hans-CN', 'en-US')
}

$availableLangs = @()
try {
    $availableLangs = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
} catch {
    $availableLangs = @()
}

$engine = $null
foreach ($pref in $preferred) {
    if ($availableLangs -contains $pref) {
        try {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new([string]$pref))
        } catch {
            $engine = $null
        }
        if ($null -ne $engine) { break }
    }
}
if ($null -eq $engine) {
    try {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    } catch {
        $engine = $null
    }
}
if ($null -eq $engine -and $availableLangs.Count -gt 0) {
    try {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new([string]$availableLangs[0]))
    } catch {
        $engine = $null
    }
}

if ($null -eq $engine) {
    Emit-Json @{
        available = $false
        reason = 'no_ocr_language_installed'
        language = $null
        available_languages = @($availableLangs)
        results = @()
    }
    exit 0
}

$activeLanguage = $null
if ($null -ne $engine.RecognizerLanguage) {
    $activeLanguage = [string]$engine.RecognizerLanguage.LanguageTag
}

if ($req.mode -eq 'probe') {
    Emit-Json @{
        available = $true
        reason = $null
        language = $activeLanguage
        available_languages = @($availableLangs)
        max_image_dimension = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
        results = @()
    }
    exit 0
}

$paths = @()
if ($null -ne $req.paths) {
    $paths = @($req.paths)
}

$maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
$results = @()

foreach ($imgPath in $paths) {
    $itemPath = [string]$imgPath
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($itemPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $pxW = [int]$bitmap.PixelWidth
                $pxH = [int]$bitmap.PixelHeight
                if ($pxW -le 0 -or $pxH -le 0 -or $pxW -gt $maxDim -or $pxH -gt $maxDim) {
                    $results += @{
                        path = $itemPath
                        ok = $false
                        error = 'image_dimension_out_of_bounds'
                        width = $pxW
                        height = $pxH
                        text = ''
                        lines = @()
                    }
                    continue
                }
                $ocrRes = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $linesOut = @()
                foreach ($line in $ocrRes.Lines) {
                    $wordsOut = @()
                    foreach ($w in $line.Words) {
                        $r = $w.BoundingRect
                        $wordsOut += @{
                            text = [string]$w.Text
                            x = [math]::Round([double]$r.X, 1)
                            y = [math]::Round([double]$r.Y, 1)
                            width = [math]::Round([double]$r.Width, 1)
                            height = [math]::Round([double]$r.Height, 1)
                        }
                    }
                    $linesOut += @{
                        text = [string]$line.Text
                        words = @($wordsOut)
                    }
                }
                $results += @{
                    path = $itemPath
                    ok = $true
                    error = $null
                    width = $pxW
                    height = $pxH
                    text = [string]$ocrRes.Text
                    lines = @($linesOut)
                }
            } finally {
                $bitmap.Dispose()
            }
        } finally {
            $stream.Dispose()
        }
    } catch {
        $results += @{
            path = $itemPath
            ok = $false
            error = 'ocr_image_failed'
            width = 0
            height = 0
            text = ''
            lines = @()
        }
    }
}

Emit-Json @{
    available = $true
    reason = $null
    language = $activeLanguage
    available_languages = @($availableLangs)
    results = @($results)
}
exit 0
