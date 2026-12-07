"""Recognize client-reported pack rejection without treating every CRC warning as a failure."""

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import zlib

from translate import atomic_write


_FILE = r"[A-Za-z0-9_-]+\.r"
_REL = re.compile(rf"(?:\.res/[a-z0-9_]+_package/BundleFiles/|StreamingAssets/\.res/[a-z0-9_]+_package/){_FILE}", re.I)
_LOG = re.compile(r"MJLog_(\d{4}_\d{4}_\d{4}_\d{2})\.log")
_PREFIX = r"\[(\d\d:\d\d:\d\d\.\d{3})\]\[(\d+)\]\[Error\]\s*"
_CRC = re.compile(_PREFIX + r"File CRC Error:\s*(.+?),\s*crc:\s*(\d{1,10}),\s*fileCRC:\s*(\d{1,10})\s*", re.I)
_DELETE = re.compile(_PREFIX + rf"Find corrupted asset bundle file and delete\s*:\s*({_FILE})\s*", re.I)
_MARKER = re.compile(br"File CRC Error:|Find corrupted asset bundle file and delete", re.I)
_SHA = re.compile(r"[0-9a-f]{64}")
_LOG_BYTES = 32 * 1024 * 1024
_TOTAL_BYTES = 128 * 1024 * 1024


def _regular(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024


def _stamp(base, clock):
    t = datetime.strptime(clock, "%H:%M:%S.%f").time()
    day = base.date() + timedelta(days=t < base.time())
    return datetime.combine(day, t).timestamp()


def _events(raw, jp, start):
    prefix = jp.as_posix().rstrip("/") + "/"
    pending = {}
    for match in _MARKER.finditer(raw):
        minimum = max(0, match.start() - 256)
        begin = raw.rfind(b"\n", minimum, match.start()) + 1
        if minimum and not begin:
            continue
        end = raw.find(b"\n", match.end(), match.end() + 8192)
        if end < 0:
            end = min(len(raw), match.end() + 8192)
        line = raw[begin:end].decode("utf-8", errors="replace")
        record = _CRC.fullmatch(line)
        if record:
            clock, thread, logged_path, actual, expected = record.groups()
            absolute = logged_path.replace("\\", "/")
            key = (thread, absolute.rsplit("/", 1)[-1].casefold())
            if not absolute.casefold().startswith(prefix.casefold()):
                pending.pop(key, None)
                continue
            name = absolute[len(prefix):]
            actual, expected = int(actual), int(expected)
            if not _REL.fullmatch(name) or actual == expected or max(actual, expected) > 0xffffffff:
                pending.pop(key, None)
                continue
            try:
                timestamp = _stamp(start, clock)
            except ValueError:
                continue
            # A filename-only deletion cannot disambiguate two fresh CRC errors
            # for distinct paths (or distinct contents) on the same thread.
            prior = pending.get(key)
            verdict = (name, expected, actual)
            ambiguous = bool(prior and 0 <= timestamp - prior[0] <= 3 and begin - prior[1] <= 128 * 1024
                             and (prior[2] != verdict or prior[3]))
            pending[key] = (timestamp, begin, verdict, ambiguous)
            continue
        deleted = _DELETE.fullmatch(line)
        if deleted:
            clock, thread, leaf = deleted.groups()
            crc = pending.pop((thread, leaf.casefold()), None)
            if crc is None or crc[3] or begin - crc[1] > 128 * 1024:
                continue
            try:
                when = _stamp(start, clock)
            except ValueError:
                continue
            if 0 <= when - crc[0] <= 3:
                event = f"{start.isoformat()}/{clock}/{thread}/{crc[2]!r}".encode("utf-8")
                yield (*crc[2], when, hashlib.sha256(event).hexdigest())


def _scan(jp):
    folder = jp.parent / "PersistentDataPath/Log"
    if folder.resolve() != folder:
        return
    try:
        files = sorted((p for p in folder.iterdir() if _LOG.fullmatch(p.name)), reverse=True)
    except FileNotFoundError:
        return
    remaining = _TOTAL_BYTES
    for path in files[:32]:
        if not remaining:
            break
        try:
            if not _regular(path):
                continue
            start = datetime.strptime(_LOG.fullmatch(path.name)[1], "%Y_%m%d_%H%M_%S")
            with path.open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                take = min(size, remaining, _LOG_BYTES)
                stream.seek(size - take)
                raw = stream.read(take)
            remaining -= take
            if size > take:
                raw = raw.partition(b"\n")[2]
            yield from _events(raw, jp, start)
        except (FileNotFoundError, PermissionError, ValueError):
            continue


def _crc_file(path):
    crc = 0
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            crc = zlib.crc32(chunk, crc)
    return crc


def _sha_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def receipt_checksums(entries, original_path, patched_path):
    """CRC pairs accompany installed SHA-256 values in this installation's receipt."""
    return {row["path"]: [_crc_file(original_path(row["path"])), _crc_file(patched_path(row["path"]))]
            for row in entries if row["original_sha256"] != row["patched_sha256"] and _REL.fullmatch(row["path"])}


def _valid_crc(value):
    return type(value) is int and 0 <= value <= 0xffffffff


def _record(data):
    if not isinstance(data, dict):
        return None
    path = data.get("path")
    keys = ("original_crc32", "rejected_crc32")
    if (not isinstance(path, str) or not _REL.fullmatch(path)
            or not all(_valid_crc(data.get(k)) for k in keys) or data[keys[0]] == data[keys[1]]):
        return None
    result = {k: data[k] for k in ("path", *keys)}
    for key in ("original_sha256", "rejected_sha256"):
        if key in data:
            if not isinstance(data[key], str) or not _SHA.fullmatch(data[key]):
                return None
            result[key] = data[key]
    return result


def _crc_identity(row):
    return row["path"].casefold(), row["original_crc32"], row["rejected_crc32"]


def _receipt(state, location):
    path = state / "receipt.json"
    try:
        if not _regular(path) or path.stat().st_size > 16 * 1024 * 1024:
            return {}
        record = json.loads(path.read_bytes())
        if (isinstance(record, dict) and record.get("installation") == location
                and record.get("phase") == "installed" and isinstance(record.get("entries"), list)
                and isinstance(record.get("pack_checksums"), dict)
                and type(record.get("applied_at")) in (float, int)):
            return record
    except (FileNotFoundError, ValueError):
        pass
    return {}


def _serialized(location, event, row):
    return json.dumps({"installation": location, "event": event, "incident": row},
                      ensure_ascii=True, sort_keys=True).encode("ascii")


def read_incidents(jp, native_state=None):
    """Return the stable, deduplicated evidence, optionally persisting it outside the game."""
    jp = Path(jp).resolve()
    location = os.path.normcase(str(jp))
    history = None
    receipt = {}
    records = {}
    if native_state is not None:
        state = Path(native_state).absolute()
        expected_id = hashlib.sha256(location.encode()).hexdigest()[:24]
        history = state / "pack-incidents"
        if (state.name != "native" or state.parent.name != expected_id or state.is_relative_to(jp.parent)
                or history.resolve() != history):
            raise ValueError("资源失败记录目录与所选日服安装不匹配")
        receipt = _receipt(state, location)
        for path in history.glob("*.json"):
            if not _SHA.fullmatch(path.stem):
                continue
            if not _regular(path) or path.stat().st_size > 2048:
                raise ValueError("助手的资源失败记录格式异常")
            raw = path.read_bytes()
            data = json.loads(raw)
            row = _record(data.get("incident")) if isinstance(data, dict) else None
            event = data.get("event") if row else None
            if (hashlib.sha256(raw).hexdigest() != path.stem or not row or data.get("installation") != location
                    or not isinstance(event, str) or not _SHA.fullmatch(event)):
                raise ValueError("助手的资源失败记录校验不符")
            records[path.stem] = (event, row)
    entries = {i["path"].casefold(): i for i in receipt.get("entries", []) if isinstance(i, dict)
               and isinstance(i.get("path"), str)}
    strengthened = {event for event, row in records.values() if "rejected_sha256" in row}
    for name, original, actual, when, event in _scan(jp):
        row = {"path": name, "original_crc32": original, "rejected_crc32": actual}
        installed = entries.get(name.casefold())
        if (installed and 0 < receipt["applied_at"] <= when
                and receipt["pack_checksums"].get(installed["path"]) == [original, actual]):
            candidate = _record({**row, "original_sha256": installed.get("original_sha256"),
                                 "rejected_sha256": installed.get("patched_sha256")})
            if candidate:
                row = candidate
        if "rejected_sha256" in row:
            strengthened.add(event)
        elif event in strengthened:
            continue
        raw = _serialized(location, event, row)
        key = hashlib.sha256(raw).hexdigest()
        if key not in records and history is not None:
            atomic_write(history / (key + ".json"), raw)
        records[key] = (event, row)
    # Identical evidence in several sessions changes neither policy nor cache.
    unique = {(*_crc_identity(r), r.get("original_sha256", ""), r.get("rejected_sha256", "")): r
              for event, r in records.values() if event not in strengthened or "rejected_sha256" in r}
    return [unique[k] for k in sorted(unique)]


def _matching_original(path, rows):
    crc = _crc_file(path)
    candidates = [row for row in rows if row["original_crc32"] == crc]
    if not any("original_sha256" in row for row in candidates):
        return candidates
    sha = _sha_file(path)
    return [row for row in candidates if row.get("original_sha256", sha) == sha]


def retained_originals(jp, incidents, *, original_path=None):
    grouped = {}
    for row in incidents:
        grouped.setdefault(row["path"].casefold(), []).append(row)
    directories = {}
    retained = {}
    for folded, rows in grouped.items():
        if not _REL.fullmatch(folded):
            continue
        path = Path(jp)
        # Windows logs need not use the casing stored on disk. Producers use
        # the physical resource name; enumerate each directory only once.
        for part in folded.split("/"):
            if path not in directories:
                names = {}
                try:
                    with os.scandir(path) as listing:
                        for entry in listing:
                            key = entry.name.casefold()
                            names[key] = entry.name if key not in names else None
                except (FileNotFoundError, NotADirectoryError):
                    pass
                directories[path] = names
            if part not in directories[path]:
                break
            actual = directories[path][part]
            if actual is None:
                raise ValueError(f"无法区分仅大小写不同的日服资源路径：{path / part}")
            path = path / actual
        else:
            source = original_path(path) if original_path is not None else path
            if Path(source).is_file() and _matching_original(source, rows):
                name = path.relative_to(jp).as_posix()
                retained[name] = "本机日服曾在同一路径删除与此原版校验值不符的文件。按所选策略保留当前原件。"
    return retained


def rejected_candidate(relative, original_file, candidate_file, incidents, *, candidate_sha256=None):
    rows = [row for row in incidents if row["path"].casefold() == relative.casefold()]
    if not rows:
        return None
    rows = _matching_original(original_file, rows)
    if not rows:
        return None
    actual = _crc_file(candidate_file)
    matches = [row for row in rows if row["rejected_crc32"] == actual]
    if not matches:
        return None
    strong = {row["rejected_sha256"] for row in matches if "rejected_sha256" in row}
    if strong:
        if candidate_sha256 is None:
            candidate_sha256 = _sha_file(candidate_file)
        if candidate_sha256 in strong:
            return "当前候选的 SHA-256 与本机日服日志及安装收据确认的已拒载内容一致。"
        if all("rejected_sha256" in row for row in matches):
            return None
    return (f"同一路径和原件下，候选 CRC {actual} 与本机日服当时校验后删除的文件一致；"
            "该次日志未提供能区分内容的 SHA-256，已保留原件。")
