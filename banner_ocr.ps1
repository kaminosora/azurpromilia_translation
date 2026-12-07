# Read two local, cropped banner images with the installed Windows language packs.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    $taskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and
        $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await-Result($operation, $type) {
        $task = $taskMethod.MakeGenericMethod($type).Invoke($null, @($operation))
        if (!$task.Wait(5000)) { throw 'OCR timeout' }
        $task.Result
    }
    $pages = [Collections.ArrayList]::new()
    foreach ($job in ([Console]::In.ReadToEnd() | ConvertFrom-Json)) {
        $language = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]::new($job.language)
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
        if (!$engine) { throw 'Missing OCR language' }
        $file = Await-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($job.file)) ([Windows.Storage.StorageFile])
        $stream = Await-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $result = Await-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $words = @(foreach ($line in $result.Lines) {
                    foreach ($word in $line.Words) {
                        $b = $word.BoundingRect
                        @{text=$word.Text; box=@([int]$b.X, [int]$b.Y, [int]$b.Width, [int]$b.Height)}
                    }
                })
                $null = $pages.Add($words)
            } finally { $bitmap.Dispose() }
        } finally { $stream.Dispose() }
    }
    [Console]::WriteLine((@{pages=$pages} | ConvertTo-Json -Depth 8 -Compress))
} catch {
    [Console]::WriteLine('{"error":"OCR unavailable"}')
    exit 1
}
