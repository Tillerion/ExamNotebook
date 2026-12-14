# Render the notebook mark at native shell sizes, using PNG frames in an ICO.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$frames = @()
foreach ($size in 16, 20, 24, 32, 40, 48, 64, 96, 128, 256) {
    $bmp = New-Object Drawing.Bitmap $size, $size
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.ScaleTransform($size / 64.0, $size / 64.0)
    # Mirror frontend/src/workspace/c2.svg on the same 64-unit grid.
    function Draw-RoundedRectangle($color, $x, $y, $w, $h, $d) {
        $path = New-Object Drawing.Drawing2D.GraphicsPath
        $path.AddArc($x, $y, $d, $d, 180, 90)
        $path.AddArc(($x + $w - $d), $y, $d, $d, 270, 90)
        $path.AddArc(($x + $w - $d), ($y + $h - $d), $d, $d, 0, 90)
        $path.AddArc($x, ($y + $h - $d), $d, $d, 90, 90)
        $path.CloseFigure()
        $brush = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($color))
        $g.FillPath($brush, $path)
        $path.Dispose()
        $brush.Dispose()
    }
    Draw-RoundedRectangle '#004f45' 0 0 64 64 28
    Draw-RoundedRectangle '#a7c8bd' 11 10 39 45 10
    Draw-RoundedRectangle '#fffbeb' 13 10 37 40 8
    $spine = [Drawing.Pen]::new([Drawing.ColorTranslator]::FromHtml('#125f53'), 3)
    $g.DrawLine($spine, 18, 10, 18, 50)
    $spine.Dispose()
    $check = [Drawing.Pen]::new([Drawing.ColorTranslator]::FromHtml('#ff641f'), 4.5)
    $check.StartCap = $check.EndCap = $check.LineJoin = 'Round'
    $g.DrawLines($check, [Drawing.Point[]]@([Drawing.Point]::new(35,37), [Drawing.Point]::new(41,43), [Drawing.Point]::new(57,27)))
    $check.Dispose()
    $stream = New-Object IO.MemoryStream
    $bmp.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
    $frames += @{Size=$size % 256; Bytes=$stream.ToArray()}
    $stream.Dispose(); $g.Dispose(); $bmp.Dispose()
}
$file = [IO.BinaryWriter]::new([IO.File]::Create((Join-Path $PSScriptRoot 'obj\ExamNotebook.ico')))
try {
    $file.Write([uint16]0); $file.Write([uint16]1); $file.Write([uint16]$frames.Count)
    $offset = 6 + 16 * $frames.Count
    foreach ($frame in $frames) {
        $file.Write([byte]$frame.Size); $file.Write([byte]$frame.Size); $file.Write([uint16]0)
        $file.Write([uint16]1); $file.Write([uint16]32)
        $file.Write([int]$frame.Bytes.Length); $file.Write([int]$offset)
        $offset += $frame.Bytes.Length
    }
    foreach ($frame in $frames) { $file.Write([byte[]]$frame.Bytes) }
} finally { $file.Dispose() }
