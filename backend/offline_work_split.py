"""Offline work ("עבודה עצמאית") reported once, split around the meeting's calls.

A user reports one span ("10:00–10:55") — a block, kept in meetings.offline_work_blocks.
meetings.offline_work_entries holds what is counted: legacy entries (no block_id) as they
were, plus each block's parts left after removing the times of the meeting's calls in which
one of the block's users took part. Every reader of offline work (totals, auto-completion,
rounds, performance, exports) reads the entries, so call minutes are never counted twice.

Rounding never double counts: a part ends at the minute its call started (rounded down) and
the next one starts at the minute the call ended (rounded up). Parts under a minute are
dropped. Pure functions — no DB.

A block may carry `holes` ([[start, end], ...]): times the user removed from that one span
("רק השורה הזו"). A hole is cut like a call, so the rest keeps re-splitting around calls that
arrive later.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_IL = ZoneInfo("Asia/Jerusalem")
SEGMENT_FIELDS = ("notes", "created_by", "user_ids", "created_at", "kind")

# What the reported time was ("סוג" of the row): counted the same way; the label only. A report
# with no kind (everything before it, the end-of-meeting popup) is "offline" = "עבודה עצמאית".
KINDS = ("offline", "whatsapp", "zoom", "anydesk", "other")


def hm_to_seconds(value) -> int | None:
    try:
        h, m = (int(x) for x in str(value).split(":")[:2])
    except (TypeError, ValueError):
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 3600 + m * 60


def _seconds_to_hm(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}"


def normalize_hm(value) -> str | None:
    """"9:5" → "09:05" (times are compared and sorted as strings); None when not a time."""
    seconds = hm_to_seconds(value)
    return None if seconds is None else _seconds_to_hm(seconds)


def call_interval(link: dict, meeting_date: str | None) -> tuple[int, int] | None:
    """The call as [start, end) seconds of the Israel day, or None when it isn't on meeting_date."""
    raw = link.get("call_time")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(_IL)
    if meeting_date and local.date().isoformat() != str(meeting_date)[:10]:
        return None
    start = local.hour * 3600 + local.minute * 60 + local.second
    duration = int(link.get("duration_seconds") or 0)
    if duration <= 0:
        return None
    return start, start + duration


def call_intervals_for_block(links: list[dict], user_ids, meeting_date: str | None) -> list[tuple[int, int]]:
    """Calls in which one of the block's users was a side (either end)."""
    users = {str(u) for u in (user_ids or []) if u}
    out = []
    for link in links or []:
        sides = {str(link.get("advisor_id") or ""), str(link.get("counterpart_user_id") or "")}
        if not users & sides:
            continue
        interval = call_interval(link, meeting_date)
        if interval:
            out.append(interval)
    return out


def _merged(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for start, end in sorted(intervals):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(s, e) for s, e in out]


def split_block(block: dict, intervals: list[tuple[int, int]]) -> list[dict]:
    """The block's parts left outside the calls, as offline entries (with block_id)."""
    bs, be = hm_to_seconds(block.get("start_time")), hm_to_seconds(block.get("end_time"))
    if bs is None or be is None or be <= bs:
        return []
    spans = []
    cursor = bs
    for cs, ce in _merged(list(intervals) + hole_intervals(block)):
        if ce <= bs or cs >= be:
            continue
        cut_start = (cs // 60) * 60
        cut_end = -(-ce // 60) * 60
        if cut_start > cursor:
            spans.append((cursor, min(cut_start, be)))
        cursor = max(cursor, cut_end)
        if cursor >= be:
            break
    if cursor < be:
        spans.append((cursor, be))
    parts = []
    for start, end in spans:
        if end - start < 60:
            continue
        part = {
            "id": f"{block['id']}:{len(parts)}",
            "block_id": block["id"],
            "start_time": _seconds_to_hm(start),
            "end_time": _seconds_to_hm(end),
        }
        for field in SEGMENT_FIELDS:
            part[field] = block.get(field)
        parts.append(part)
    return parts


def hole_intervals(block: dict) -> list[tuple[int, int]]:
    out = []
    for hole in block.get("holes") or []:
        try:
            start, end = hm_to_seconds(hole[0]), hm_to_seconds(hole[1])
        except (TypeError, IndexError):
            continue
        if start is not None and end is not None and end > start:
            out.append((start, end))
    return out


def with_hole(block: dict, start_time: str, end_time: str) -> dict:
    """The block with [start_time, end_time] removed from it."""
    return {**block, "holes": [*(block.get("holes") or []), [normalize_hm(start_time), normalize_hm(end_time)]]}


def reported_spans(item: dict) -> list[tuple[int, int]]:
    """What a user reported in a block / legacy entry: its span minus its holes (calls don't count
    here — the user reported that time)."""
    return [(hm_to_seconds(p["start_time"]), hm_to_seconds(p["end_time"])) for p in split_block({**item, "id": item.get("id") or "-"}, [])]


def users_of(item: dict) -> set[str]:
    return {str(u) for u in (item.get("user_ids") or []) if u} or ({str(item["created_by"])} if item.get("created_by") else set())


def reported_items(entries: list[dict] | None, blocks: list[dict] | None) -> list[dict]:
    """A meeting's reports: its blocks + its legacy entries (parts are a block's, never twice)."""
    return [e for e in (entries or []) if not e.get("block_id")] + list(blocks or [])


def first_overlap(item: dict, others: list[dict], prefer_user: str | None = None) -> dict | None:
    """The earliest report in `others` that shares a user with `item` and overlaps its time:
    {"other", "user_id", "start_time", "end_time"} (the other report's overlapping piece), or None.
    Touching (one ends at 10:55, the other starts at 10:55) is not an overlap."""
    users = users_of(item)
    mine = reported_spans(item)
    found = None
    for other in others:
        shared = users & users_of(other)
        if not shared:
            continue
        for os_, oe in reported_spans(other):
            if any(s < oe and os_ < e for s, e in mine) and (found is None or os_ < found[0]):
                found = (os_, oe, other, prefer_user if prefer_user in shared else sorted(shared)[0])
    if not found:
        return None
    return {"other": found[2], "user_id": found[3],
            "start_time": _seconds_to_hm(found[0]), "end_time": _seconds_to_hm(found[1])}


def rebuild_entries(entries: list[dict] | None, blocks: list[dict] | None, links: list[dict] | None,
                    meeting_date: str | None) -> list[dict]:
    """Legacy entries kept as they are + every block's parts, ordered by start time."""
    legacy = [e for e in (entries or []) if not e.get("block_id")]
    parts = []
    for block in blocks or []:
        parts.extend(split_block(block, call_intervals_for_block(links, block.get("user_ids"), meeting_date)))
    return sorted(legacy + parts, key=lambda e: (str(e.get("start_time") or ""), str(e.get("id") or "")))


def part_position(entry_id: str, entries: list[dict] | None) -> tuple[bool, bool] | None:
    """(is first part, is last part) of its block, or None when entry_id isn't a part."""
    part = next((e for e in (entries or []) if e.get("id") == entry_id and e.get("block_id")), None)
    if not part:
        return None
    siblings = sorted((e for e in entries if e.get("block_id") == part["block_id"]), key=lambda e: str(e.get("start_time")))
    return siblings[0] is part, siblings[-1] is part


def block_of_entry(entry_id: str, entries: list[dict] | None, blocks: list[dict] | None) -> dict | None:
    """The block an id names: the block itself, or the block of one of its parts."""
    for block in blocks or []:
        if block.get("id") == entry_id:
            return block
    part = next((e for e in (entries or []) if e.get("id") == entry_id and e.get("block_id")), None)
    if part:
        return next((b for b in (blocks or []) if b.get("id") == part["block_id"]), None)
    return None
