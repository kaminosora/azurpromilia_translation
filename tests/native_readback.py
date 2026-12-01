"""Read every patched gameplay row through the independent .NET resource reader."""

import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from extra_words import existing_interaction_keys
from gameplay import IndexedPool
from local_catalog import prepare, reader_command
from translate import DEFAULTS, data_dir


_CHECK = r"""
$old = [IO.File]::ReadAllBytes($p.old_table)
$cn = [IO.File]::ReadAllBytes($p.cn_table)
$new = [AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.new_table)
$src = [AzurPromiliaJP2TC.Core.VStringPool]::new([IO.File]::ReadAllBytes($p.old_pool))
$donor = [AzurPromiliaJP2TC.Core.VStringPool]::new([IO.File]::ReadAllBytes($p.cn_pool))
$dest = [AzurPromiliaJP2TC.Core.VStringPool]::new([AzurPromiliaJP2TC.Core.MmapCodec]::DecodeFile($p.new_pool))
$oi = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadIndex($old)
$ci = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadIndex($cn)
$ni = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadIndex($new)
$names = $oi.LangTables['jp']
if ($names.Count -ne $ni.LangTables['jp'].Count) { throw 'JP table count changed' }
$counts = @{rows=0; same_id=0; interaction=0; kept=0; tables=$names.Count}
$examples = @{}
$shops = @{}
$audit = @{}
foreach ($kind in @('retained','relaxed')) {
    if (!$p[$kind]) { continue }
    foreach ($line in [IO.File]::ReadLines($p[$kind])) {
        $entry = ConvertFrom-Json -AsHashtable $line
        $audit.Add("$($entry.table)/$($entry.id)", $(if ($kind -eq 'relaxed') { $entry.cn } else { $entry.jp }))
    }
}
foreach ($name in $names.Keys) {
    if ($names[$name] -ne $ni.LangTables['jp'][$name]) { throw 'JP table was relocated' }
    $before = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadRows($old, $names[$name])
    $after = [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadRows($new, $names[$name])
    $shop = $name -in 'mall_recharge_diamond','mall_web'
    if ($shop) { $shops[$name]=@{rows=$before.Count; changed=0; kept=0} }
    if ($before.Count -ne $after.Count) { throw 'JP row count changed' }
    $keys = [Collections.Generic.Dictionary[long,uint32]]::new()
    if ($ci.LangTables['chs'].ContainsKey($name)) {
        foreach($row in [AzurPromiliaJP2TC.Core.LanguageTableCodec]::ReadRows($cn, $ci.LangTables['chs'][$name])) {
            $keys.Add($row.Id, $row.VStringKey)
        }
    }
    for ($i=0; $i -lt $before.Count; $i++) {
        $a=$before[$i]; $b=$after[$i]
        if ($a.Id -ne $b.Id) { throw 'JP row ID changed' }
        $counts.rows++
        $ja=$src.GetString($a.VStringKey); $zh=$dest.GetString($b.VStringKey)
        $key = "$name/$($a.Id)"
        if ($audit.ContainsKey($key)) {
            if (![string]::Equals($zh,$audit[$key],[StringComparison]::Ordinal)) { throw "Audit differs from output: $key" }
            $audit.Remove($key)
        }
        if ([string]::Equals($ja,$zh,[StringComparison]::Ordinal)) {
            $counts.kept++
            if ($shop) { $shops[$name].kept++ }
            continue
        }
        if ($shop) { $shops[$name].changed++ }
        if ($keys.ContainsKey($a.Id) -and [string]::Equals($zh,$donor.GetString($keys[$a.Id]),[StringComparison]::Ordinal)) {
            $counts.same_id++
        } elseif ($name -ceq 'words' -and $p.labels.ContainsKey($ja) -and $zh -ceq $p.labels[$ja]) {
            $counts.interaction++
        } else { throw "Patched text has no corresponding donor: $name/$($a.Id)" }
        if ($name -in 'story_text','task','common_item','skill','achievement' -and !$examples.ContainsKey($name) -and $zh.Length -lt 30) {
            $examples[$name]=@{id=$a.Id.ToString();jp=$ja;cn=$zh}
        }
    }
}
if ($audit.Count) { throw 'Audit references absent JP language rows' }
@{counts=$counts;examples=$examples;shops=$shops} | ConvertTo-Json -Depth 4 -Compress
"""


def verify(stage, jp, cn):
    report = json.loads((stage / "report.json").read_bytes())
    mode = json.loads((stage / "plan.json").read_bytes()).get("mode")
    with tempfile.TemporaryDirectory(prefix="azp-native-readback-") as tmp:
        root = Path(tmp)
        meta = prepare(jp, "JP", "active", root/"JP")
        prepare(cn, "CN", "active", root/"CN")
        labels = {} if mode else existing_interaction_keys(IndexedPool((root/"CN/pool.bin").read_bytes()))
        params = {"old_table": root/"JP/table.bin", "cn_table": root/"CN/table.bin",
                  "old_pool": root/"JP/pool.bin", "cn_pool": root/"CN/pool.bin",
                  "new_table": stage/"files"/meta["table"]["path"], "new_pool": stage/"files"/meta["pool"]["path"],
                  "retained": stage / "retained-active.jsonl",
                  "relaxed": stage / "relaxed-active.jsonl" if mode == "relaxed" else None,
                  "labels": {ja: pair[1] for ja, pair in labels.items()}}
        result = reader_command(_CHECK, params)
    section = report["active"]
    counts = result["counts"]
    if (counts["rows"], counts["tables"], counts["same_id"], counts["interaction"]) != (
            section["rows"], section["tables"], section["counts"]["translated"], section["counts"].get("reviewed_interaction", 0)):
        raise ValueError("独立语言表回读统计与生成报告不一致")
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="只读验证日服补丁主表中的每一行。")
    cli.add_argument("--stage", required=True, type=Path)
    cli.add_argument("--jp", default=DEFAULTS["JP"], type=Path)
    cli.add_argument("--cn", default=DEFAULTS["CN"], type=Path)
    args = cli.parse_args()
    print(json.dumps(verify(args.stage.resolve(), data_dir(args.jp, "JP"), data_dir(args.cn, "CN")), ensure_ascii=False, indent=2))
