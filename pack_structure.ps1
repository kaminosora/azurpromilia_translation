# One catalog pass and one decoder pass for all physical files in a plan.
if ($p.action -eq 'catalog') {
    $out = @{}
    $groups = Get-Content -Raw -Encoding utf8 -LiteralPath $p.jobs | ConvertFrom-Json -AsHashtable
    foreach ($group in $groups) {
        $mf = [AzurPromiliaJP2TC.Core.YooManifest]::ParseFile($group.manifest)
        if ($mf.PackageName -cne 'default_package') { throw 'Unexpected resource package' }
        foreach ($entry in $group.entries) {
            $indices = @(for ($i = 0; $i -lt $mf.Packs.Count; $i++) {
                if ($mf.Packs[$i].Name -ceq $entry.name) { $i }
            })
            if (!$indices.Count -and $entry.optional) { continue }
            if ($indices.Count -ne 1) { throw "Official pack record is missing or ambiguous: $($entry.name)" }
            $pack = $mf.Packs[$indices[0]]
            $out[$entry.path] = @{size=$pack.Size; crc=$pack.Crc; segments=@(
                foreach ($s in $mf.GetSegments($indices[0])) {
                    @{offset=$s.Offset; size=$s.Size; crc=$s.Crc}
                }
            )}
        }
    }
    ConvertTo-Json -InputObject $out -Depth 6 -Compress
} elseif ($p.action -eq 'decode') {
    $jobs = Get-Content -Raw -Encoding utf8 -LiteralPath $p.jobs | ConvertFrom-Json -AsHashtable
    $out = @{}
    foreach ($job in $jobs) {
        $raw = [IO.File]::ReadAllBytes($job.path)
        try {
            $bundle = [AzurPromiliaJP2TC.Core.UnityBundleCodec]::Unpack($raw)
        } catch {
            $out[$job.id] = @{error=$_.Exception.GetBaseException().Message}
            continue
        }
        $n = 0
        $md5 = [Security.Cryptography.IncrementalHash]::CreateHash([Security.Cryptography.HashAlgorithmName]::MD5)
        try {
            $nodes = @(foreach ($node in $bundle.Nodes) {
                $md5.AppendData($node.Data)
                if ($node.Flags -band 4) {
                    [IO.File]::WriteAllBytes("$($job.path).$n", $node.Data)
                }
                @{name=$node.Name; flags=[int]$node.Flags; size=$node.Data.Length;
                  sha=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($node.Data))}
                $n++
            })
            $out[$job.id] = @{nodes=$nodes; content=[Convert]::ToHexString($md5.GetHashAndReset())}
        } finally { $md5.Dispose() }
    }
    ConvertTo-Json -InputObject $out -Depth 6 -Compress
} else { throw 'Unknown pack audit action' }
