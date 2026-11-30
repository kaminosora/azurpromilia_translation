# Internal actions invoked by local_catalog.reader_command with the pinned reader loaded.
if ($p.action -eq 'pool') {
    $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($p.manifest)
    $entry = @($mf.Assets | Where-Object PathKey -eq 1)
    if ($entry.Count -ne 1) { throw 'Ambiguous string pool in manifest' }
    $pack = $mf.Packs[$mf.Bundles[$entry[0].BundleIndex].PackId]
    $path = [AzurPromiliaJP2TC.Core.YooManifest]::ResolvePackFilePath($p.data, $mf.PackageName, $pack.Name, $p.active)
    @{path=$path; size=$pack.Size; crc=$pack.Crc} | ConvertTo-Json -Compress
} elseif ($p.action -eq 'locate') {
    $pool = [AzurPromiliaJP2TC.Core.VStringPool]::new([AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.pool))
    $items = @(
        foreach ($job in $p.jobs) {
            $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($job.manifest)
            $match = $mf.FindAssetByPath($pool, $job.logical)
            if (!$match) { continue }
            $bundle, $pack = $match.Item1, $match.Item2
            $path = [AzurPromiliaJP2TC.Core.YooManifest]::ResolvePackFilePath($p.data, $mf.PackageName, $pack.Name, $p.active)
            if ($path) {
                @{kind=$job.kind; path=$path; size=$pack.Size; crc=$pack.Crc; offset=$bundle.Offset
                  slot=$bundle.Size; slot_crc=$bundle.Crc; version=$mf.Version}
            }
        }
    )
    @{items=$items} | ConvertTo-Json -Depth 4 -Compress
} elseif ($p.action -eq 'unpack') {
    $bundle = [AzurPromiliaJP2TC.Core.UnityBundleCodec]::Unpack([IO.File]::ReadAllBytes($p.segment))
    $index = 0
    $nodes = @(
        foreach ($node in $bundle.Nodes) {
            [IO.File]::WriteAllBytes([IO.Path]::Combine($p.dir, "$index.node"), $node.Data)
            @{name=$node.Name; flags=$node.Flags; index=$index; length=$node.Data.Length}
            $index++
        }
    )
    @{nodes=$nodes} | ConvertTo-Json -Depth 4 -Compress
} elseif ($p.action -eq 'compress') {
    # Build ordinary LZ4 blocks. No integrity values from the source bundle are copied.
    $inputFile = [IO.File]::OpenRead($p.input)
    $outputFile = [IO.File]::Create($p.output)
    try {
        $blocks = @(while ($inputFile.Position -lt $inputFile.Length) {
            $chunk = [byte[]]::new([int][Math]::Min(131072L,$inputFile.Length-$inputFile.Position))
            $inputFile.ReadExactly($chunk)
            $encoded = [AzurPromiliaJP2TC.Core.Lz4Codec]::CompressBlockHC($chunk)
            $flag = 3
            if ($encoded.Length -ge $chunk.Length) { $encoded = $chunk; $flag = 0 }
            $outputFile.Write($encoded)
            @{u=$chunk.Length; c=$encoded.Length; f=$flag}
        })
        @{blocks=$blocks} | ConvertTo-Json -Depth 3 -Compress
    } finally {
        $outputFile.Dispose()
        $inputFile.Dispose()
    }
} else {
    throw 'Unknown static UI action'
}
