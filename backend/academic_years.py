import logging
from datetime import date

logger = logging.getLogger(__name__)

ACADEMIC_YEARS = ["תשפ\"ו", "תשפ\"ז"]

# The academic year the app opens on by default and every API endpoint falls back to.
# תשפ"ו ended and is kept only for protocol/viewing — the live operational year is תשפ"ז.
DEFAULT_ACADEMIC_YEAR = "תשפ\"ז"

# The academic year the hard-coded goal templates in schools_router (_DEFAULT_GOALS /
# _shift_goal_date / important-date labels) were authored for. Their literal target_date
# values and "תשפ\"ו" label text assume this year; the shift math is relative to it.
# This is deliberately NOT DEFAULT_ACADEMIC_YEAR — moving the landing year must not shift
# every goal's target date by a year. Bump only when the goal template literals are re-authored.
GOAL_TEMPLATE_BASE_YEAR = "תשפ\"ו"

# Hebrew year label -> Gregorian year the academic year STARTS in (Sep 1). Extend by hand
# whenever ACADEMIC_YEARS grows, same manual-maintenance pattern as that list itself.
_ACADEMIC_YEAR_START_GREGORIAN = {"תשפ\"ו": 2025, "תשפ\"ז": 2026}

# Hebrew year label -> the academic year immediately preceding it. Includes one entry older
# than ACADEMIC_YEARS (תשפ"ה) so callers can resolve "the year before the oldest known year"
# too. Extend by hand whenever ACADEMIC_YEARS grows, same manual-maintenance pattern as above.
_ACADEMIC_YEAR_PREVIOUS = {"תשפ\"ו": "תשפ\"ה", "תשפ\"ז": "תשפ\"ו"}


def get_academic_year_date_range(academic_year: str) -> tuple[date, date]:
    """Returns (start, end) as Sep 1 of the academic year's first Gregorian year
    through Aug 31 of the next — falls back to DEFAULT_ACADEMIC_YEAR for unknown labels."""
    start_year = _ACADEMIC_YEAR_START_GREGORIAN.get(academic_year) or _ACADEMIC_YEAR_START_GREGORIAN[DEFAULT_ACADEMIC_YEAR]
    return date(start_year, 9, 1), date(start_year + 1, 8, 31)


def get_closure_window(academic_year: str) -> tuple[date, date]:
    """The date range during which "סגירת שנה" (year closure, both the finance-software
    toggles and the per-division/budget Gefen-system ones) may be marked for this academic
    year: Jun 1 through Dec 31 of the Gregorian year the academic year ENDS in (start + 1).
    Falls back to DEFAULT_ACADEMIC_YEAR for unknown labels, same as get_academic_year_date_range.
    Enforcement of this window is client-side only (SchoolPage.jsx disables the toggle +
    shows a tooltip) — it's a UX guard against the common mistake of closing the wrong
    year, not a security boundary, so there's no corresponding server-side check."""
    start_year = _ACADEMIC_YEAR_START_GREGORIAN.get(academic_year) or _ACADEMIC_YEAR_START_GREGORIAN[DEFAULT_ACADEMIC_YEAR]
    closing_year = start_year + 1
    return date(closing_year, 6, 1), date(closing_year, 12, 31)


def has_academic_year_ended(academic_year: str, today: date | None = None) -> bool:
    """True once `academic_year` is over (today, Israel time, is after its Aug 31). Gates
    "מכתב בקרה" edits: a year's control letter arrives only after the year ends, so its data
    may be written from Sep 1 of the following year. Unknown labels -> False (never open).
    Mirrored by frontend/src/constants/academicYears.js hasAcademicYearEnded."""
    if academic_year not in _ACADEMIC_YEAR_START_GREGORIAN:
        return False
    if today is None:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        today = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    _, end = get_academic_year_date_range(academic_year)
    return today > end


def latest_ended_academic_year(today: date | None = None) -> str | None:
    """The most recent known academic year that has already ended (today: תשפ"ו) — the year
    whose control letter is being handled now. None when none has ended."""
    ended = [y for y in ACADEMIC_YEARS if has_academic_year_ended(y, today)]
    return ended[-1] if ended else None


def get_previous_academic_year(academic_year: str) -> str | None:
    """The academic year immediately preceding `academic_year` (e.g. תשפ"ז -> תשפ"ו).
    Manually maintained — extend _ACADEMIC_YEAR_PREVIOUS when ACADEMIC_YEARS grows.
    Returns None when there is no known preceding year."""
    return _ACADEMIC_YEAR_PREVIOUS.get(academic_year)


def get_academic_year_for_calendar_year(year: int) -> str | None:
    """Reverse lookup: which known academic year's 'שנת לימודים' column value (the
    Gregorian year most of the academic year falls in, i.e. start + 1) equals `year`.
    Used to map a תכנון file's declared year to a Hebrew academic-year label.
    Returns None when `year` doesn't match any known academic year."""
    for academic_year, start in _ACADEMIC_YEAR_START_GREGORIAN.items():
        if start + 1 == year:
            return academic_year
    return None


def get_academic_year_for_date(d: date) -> str | None:
    """Reverse lookup: which known academic year (if any) contains date `d`.

    Returns None when `d` predates the earliest known academic year's start —
    callers MUST treat None as a condition requiring explicit user resolution,
    never silently default it to DEFAULT_ACADEMIC_YEAR."""
    for year in ACADEMIC_YEARS:
        start, end = get_academic_year_date_range(year)
        if start <= d <= end:
            return year
    return None


def resolve_requested_upload_years(meeting: dict) -> list[str]:
    """Which academic year(s) the secretary is asked to upload files for. Deliberately
    LAZY — meetings created via the one-click "add meeting" paths (SchoolPage.jsx /
    AdminMeetingsTab.jsx / PersonalMeetingsTab.jsx / AdvisorFinderModal) have no
    meeting_date at all until it's set afterward via inline edit, so baking in a default
    at creation time would go stale the moment a real date is picked. Order of resolution:
    1. meeting.requested_upload_years, if explicitly set (multi-year request, or a
       DirectCoordinationModal/TaskCreateWizard booking that chose it up front).
    2. The academic year of the meeting's actual date (get_academic_year_for_date) —
       NOT meeting.academic_year, which (see create_meeting) is whatever UI tab was open
       at creation time and is not reconciled against the real date.
    3. meeting.academic_year, then DEFAULT_ACADEMIC_YEAR, if the date is missing/unmapped."""
    explicit = meeting.get("requested_upload_years")
    if explicit:
        return explicit
    meeting_date = meeting.get("meeting_date")
    if meeting_date:
        try:
            year = get_academic_year_for_date(date.fromisoformat(meeting_date))
        except (ValueError, TypeError):
            year = None
        if year:
            return [year]
    return [meeting.get("academic_year") or DEFAULT_ACADEMIC_YEAR]


# ---------------------------------------------------------------------------
# Year-scoped admin data inheritance (school_year_admin_data)
# ---------------------------------------------------------------------------
# A school's client_status / service_type carry forward from one academic year to the
# next automatically. There is NO per-year data copy: a year simply has no row until the
# org explicitly sets something for it. When reading these fields for year N, fall back
# (per field) to the most recent EARLIER year that has a non-empty value. Writing any
# value for year N (upsert_year_admin_data) creates that year's row and from then on it
# overrides — per field, so an inherited field stays inherited until year N's own row
# carries a non-empty value for it.
INHERITED_YEAR_ADMIN_FIELDS = ("client_status", "service_type")
_INHERIT_CHUNK_SIZE = 150


def resolve_inherited_year_admin(db, school_ids, academic_year: str) -> dict[str, dict]:
    """Returns {school_id: {field: value}} for INHERITED_YEAR_ADMIN_FIELDS, resolved with
    the carry-forward rule above. Only years up to and including `academic_year` (in
    ACADEMIC_YEARS order) are considered. Non-fatal: on any query failure returns {} and
    callers keep whatever they read directly from the target year."""
    school_ids = [s for s in dict.fromkeys(school_ids)]  # dedupe, keep order
    if not school_ids:
        return {}
    try:
        idx = ACADEMIC_YEARS.index(academic_year)
        years_oldest_first = ACADEMIC_YEARS[: idx + 1]
    except ValueError:
        years_oldest_first = [academic_year]
    # Chunked: a single `school_id=in.(...)` with ~600+ UUIDs pushes the request URL past the
    # API gateway's length limit (400 Bad Request), which used to silently disable inheritance
    # for the whole call. Chunks also keep each response well under PostgREST's 1,000-row cap
    # (chunk size × number of years).
    rows: list = []
    try:
        for i in range(0, len(school_ids), _INHERIT_CHUNK_SIZE):
            rows.extend(
                db.table("school_year_admin_data")
                .select("school_id, academic_year, " + ", ".join(INHERITED_YEAR_ADMIN_FIELDS))
                .in_("school_id", school_ids[i:i + _INHERIT_CHUNK_SIZE])
                .in_("academic_year", years_oldest_first)
                .execute()
                .data
                or []
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("resolve_inherited_year_admin query failed (non-fatal): %s", exc)
        return {}

    by_school: dict[str, dict[str, dict]] = {}
    for r in rows:
        by_school.setdefault(r["school_id"], {})[r["academic_year"]] = r

    resolved: dict[str, dict] = {}
    for sid in school_ids:
        yr_rows = by_school.get(sid, {})
        out: dict = {}
        for field in INHERITED_YEAR_ADMIN_FIELDS:
            value = None
            for y in reversed(years_oldest_first):  # newest -> oldest
                cand = yr_rows.get(y, {}).get(field)
                if cand not in (None, ""):
                    value = cand
                    break
            out[field] = value
        resolved[sid] = out
    return resolved


def merge_inherited_year_admin(target_map: dict, resolved: dict, academic_year: str) -> dict:
    """Merges `resolved` (from resolve_inherited_year_admin) into `target_map`
    ({school_id: row}). For each school, fills only INHERITED_YEAR_ADMIN_FIELDS that are
    missing/empty in the existing row; creates a minimal synthetic row for a school that
    has no target-year row at all. Mutates and returns `target_map`."""
    for sid, fields in resolved.items():
        entry = target_map.get(sid)
        if entry is None:
            entry = {"school_id": sid, "academic_year": academic_year}
            target_map[sid] = entry
        for f in INHERITED_YEAR_ADMIN_FIELDS:
            if entry.get(f) in (None, "") and fields.get(f) not in (None, ""):
                entry[f] = fields[f]
    return target_map
