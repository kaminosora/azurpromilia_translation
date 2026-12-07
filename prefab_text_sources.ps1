# Read only the official UI segments selected by the caller. The short ASCII key
# search reduces transfer volume. Python checks the named fields using the type tree.
if ($p.action -eq "pool") {
    $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p.manifest)
    if ($mf.PackageName -cne "raw_base_package") { throw "Unexpected string pool package" }
    $candidates = @($mf.Assets | Where-Object PathKey -eq 1)
    if ($candidates.Count -ne 1) { throw "Ambiguous string pool" }
    $pack = $mf.Packs[$mf.Bundles[$candidates[0].BundleIndex].PackId]
    @{name=$pack.Name; size=$pack.Size; crc=$pack.Crc} | ConvertTo-Json -Compress
} elseif ($p.action -eq "catalog") {
    $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p.manifest)
    if ($mf.PackageName -cne "default_package") { throw "Unexpected UI package" }
    $pool = [AzurPromiliaJP2TC.Core.VStringPool]::new([AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.pool))
    if ($pool.GetString(1) -cne 'Assets/ResourcesAssets/Config/VString/vstring.bytes') { throw "Wrong string pool" }
    $seen = @{}
    $rows = @(foreach ($asset in $mf.Assets) {
        if ($seen.ContainsKey($asset.BundleIndex)) { continue }
        $name = $pool.GetString($asset.PathKey)
        if (!$name -or !$name.StartsWith('Assets/ResourcesAssets/UI/Pages/', [StringComparison]::Ordinal) -or
                !$name.EndsWith('.prefab', [StringComparison]::OrdinalIgnoreCase)) { continue }
        $seen[$asset.BundleIndex] = $true
        $bundle = $mf.Bundles[$asset.BundleIndex]
        $pack = $mf.Packs[$bundle.PackId]
        @{asset=$name; name=$pack.Name; size=$pack.Size; crc=$pack.Crc; offset=$bundle.Offset;
          length=$bundle.Size; segment_crc=$bundle.Crc; id=$asset.BundleIndex}
    })
    @{segments=$rows} | ConvertTo-Json -Depth 4 -Compress
} elseif ($p.action -eq "scan") {
    $inputData = Get-Content -Encoding utf8 -Raw -LiteralPath $p.jobs | ConvertFrom-Json -AsHashtable
    $wanted = [Collections.Generic.HashSet[string]]::new([string[]]$inputData.keysWanted, [StringComparer]::Ordinal)
    $pattern = [regex]'[0-9A-F]{8}(?:\+[1-9][0-9]*)?'
    function Write-Entry($zip, $label, [byte[]]$bytes, [int]$length) {
        $entry = $zip.CreateEntry($label, [IO.Compression.CompressionLevel]::Fastest)
        $stream = $entry.Open()
        try { $stream.Write($bytes, 0, $length) } finally { $stream.Dispose() }
    }
    $archive = [IO.Compression.ZipFile]::Open($p.output, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($pack in $inputData.packs) {
            try {
                $bytes = [IO.File]::ReadAllBytes($pack.path)
                if ($bytes.LongLength -ne $pack.size -or [AzurPromiliaJP2TC.Core.Crc32Util]::Compute($bytes) -ne $pack.crc) { continue }
            } catch [IO.IOException] { continue }
            foreach ($segment in $pack.segments) {
                try {
                    if ($segment.offset -lt 0 -or $segment.length -le 0 -or $segment.offset + $segment.length -gt $bytes.Length) { continue }
                    $raw = [byte[]]::new($segment.length)
                    [Array]::Copy($bytes, $segment.offset, $raw, 0, $raw.Length)
                    if ([AzurPromiliaJP2TC.Core.Crc32Util]::Compute($raw) -ne $segment.segment_crc) { continue }
                    $ub = [AzurPromiliaJP2TC.Core.UnityBundleCodec]::Unpack($raw)
                    $nodes = @($ub.Nodes | Where-Object { $_.Flags -band 4 })
                    if ($nodes.Count -ne 1) { continue }
                    $doc = [AzurPromiliaJP2TC.Core.SerializedFileDoc]::Parse($nodes[0].Data)
                    if ($doc.Version -ne 22) { continue }
                    $matchesInSegment = @(foreach ($obj in $doc.Objects) {
                        if ($obj.ClassId -ne 114) { continue }
                        $str = [Text.Encoding]::Latin1.GetString($obj.Data)
                        foreach ($match in $pattern.Matches($str)) {
                            if ($wanted.Contains($match.Value)) { $obj; break }
                        }
                    })
                } catch { continue }
                if (!$matchesInSegment.Count) { continue }
                $prefix = "$($segment.id)/"
                Write-Entry $archive ($prefix + "types") $doc.RawBytes (48 + $doc.MetadataSize)
                foreach ($obj in $matchesInSegment) {
                    Write-Entry $archive ($prefix + "$($obj.TypeIndex).$($obj.PathId)") $obj.Data $obj.Data.Length
                }
            }
        }
    } finally { $archive.Dispose() }
    @{done=$true} | ConvertTo-Json -Compress
} else { throw "Unknown prefab source action" }
