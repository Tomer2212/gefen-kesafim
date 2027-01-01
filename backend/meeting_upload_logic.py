import html
import logging
import secrets
from datetime import datetime, timedelta, timezone

from academic_years import DEFAULT_ACADEMIC_YEAR

logger = logging.getLogger(__name__)

UPLOAD_TOKEN_GRACE_DAYS = 3


def get_or_create_upload_token(db, meeting_id: str, meeting_date: str, grace_days: int = UPLOAD_TOKEN_GRACE_DAYS,
                               recipient_email: str | None = None, recipient_name: str | None = None,
                               division_scope: list[str] | None = None) -> str:
    """Reuses an unexpired token for this meeting + recipient + division scope if one exists,
    otherwise creates a new one. Tokens are reusable (not single-use). Each recipient gets
    their own link, showing only their divisions (division_scope; None = the whole meeting).
    Links from before per-recipient tokens have no recipient and keep working."""
    email = (recipient_email or "").strip().lower() or None
    scope = division_scope or None
    existing = (
        db.table("meeting_upload_tokens")
        .select("token, expires_at, recipient_email, division_scope")
        .eq("meeting_id", meeting_id)
        .order("created_at", desc=True)
        .execute()
    )
    now = datetime.now(timezone.utc)
    meeting_dt = datetime.fromisoformat(meeting_date).replace(tzinfo=timezone.utc)
    expires_at = meeting_dt + timedelta(days=grace_days)
    for row in existing.data or []:
        if row.get("recipient_email") == email and (row.get("division_scope") or None) == scope:
            current = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
            if current > now:
                # A postponed meeting reuses the link sent for its old date — extend it to the
                # new date, or it could expire before the meeting.
                if current < expires_at:
                    db.table("meeting_upload_tokens").update({"expires_at": expires_at.isoformat()}) \
                        .eq("token", row["token"]).execute()
                return row["token"]
            break

    token = secrets.token_urlsafe(32)
    db.table("meeting_upload_tokens").insert({
        "meeting_id": meeting_id,
        "token": token,
        "expires_at": expires_at.isoformat(),
        "recipient_email": email,
        "recipient_name": recipient_name,
        "division_scope": scope,
    }).execute()
    return token

DIVISION_LABELS = {
    "tikkon": "חטיבה עליונה",
    "beinayim": "חטיבת ביניים",
    "yesodi": "יסודי",
    "combined": "חשבון משולב",
    "other": "אחר",
}
BOTH_DIVISIONS_LABEL = "שתי החטיבות"

FINANCE_SOFTWARE_ONLY_KINDS = ("kesafim2000", "payscool", "schoolcash")

FINANCE_SOFTWARE_LABELS = {
    "kesafim2000": "כספים2000",
    "payscool": "פייסקול",
    "schoolcash": "סקולקאש",
}

# gefen_files_responsible slot -> school divisions. A six-year school's data can also hold a
# "yesodi" division, which belongs with the חט"ב responsible.
_SLOT_DIVISIONS = {"tichon": ["tikkon"], "beinayim": ["beinayim", "yesodi"]}


def recipient_division_scope(slots: list[str]) -> list[str] | None:
    """The divisions a file-request recipient answers for, given the responsible slots they
    hold on this meeting. None = the whole meeting: a school with no division split, or one
    person responsible for both divisions."""
    distinct = set(slots)
    if len(distinct) != 1:
        return None
    return _SLOT_DIVISIONS.get(distinct.pop())


def _division_key(division: str | None) -> str | None:
    # The file classifier only knows tikkon/beinayim (from report codes).
    return "beinayim" if division == "yesodi" else division


def file_divisions(uploaded_file: dict) -> set[str] | None:
    """Which divisions an uploaded file serves: what was detected from its content plus any
    advisor-confirmed extras. None = unknown (e.g. uploaded before files were classified)."""
    detected = uploaded_file.get("division_type")
    covered = {"tikkon", "beinayim"} if detected == "both" else ({detected} if detected else set())
    covered |= set(uploaded_file.get("covers_divisions") or [])
    return covered or None


def file_matches_scope(uploaded_file: dict, division_scope: list[str] | None) -> bool:
    """Whether a file is relevant to a recipient's divisions. Files are one shared pool per
    meeting, so this ignores who uploaded them. An unknown file is shown rather than hidden."""
    if not division_scope:
        return True
    covered = file_divisions(uploaded_file)
    return covered is None or bool(covered & {_division_key(d) for d in division_scope})


def _known_finance_software(fs: str | None) -> bool:
    # schools.finance_software may also be "other" (free-text software the file classifier
    # can't identify) — treated like "unknown" so the checklist falls back to the generic
    # finance item instead of a "(other)" item that could never be marked as received.
    return fs in FINANCE_SOFTWARE_ONLY_KINDS


# Item names. "{budget}" in a label_template is where several budgets' items are joined into one
# email line ("גפן, תקומה"); the budget's own label has its name there.
BUDGET_SLOT = "{budget}"


def _with_budget(template: str, budget: str | None) -> str:
    return template.replace(f" {BUDGET_SLOT}", f" {budget}" if budget else "")


def _tikhnun_label(suffix: str = "") -> str:
    return f"קובץ אקסל תכנון תקציב{suffix}"


def _gefen_template(suffix: str = "") -> str:
    return f"קובץ אקסל דיווח ביצוע {BUDGET_SLOT}{suffix}"


def _finance_template(fs: str | None, suffix: str = "") -> str:
    software = f" ({FINANCE_SOFTWARE_LABELS[fs]})" if fs in FINANCE_SOFTWARE_LABELS else ""
    return f"קובץ אקסל פירוט הוצאות {BUDGET_SLOT} מתוכנת הכספים{software}{suffix}"


def _item(kind: str, template: str, division: str | None, budget: str | None = None, **extra) -> dict:
    return {"label": _with_budget(template, budget), "label_template": template, "kind": kind,
            "division_type": division, "budget_name": budget, **extra}


def _finance_items(fs: str | None, budgets: list[str], division: str | None, suffix: str = "") -> list[dict]:
    """Kesafim2000 exports one file per budget, so it gets one item per known budget; the other
    software exports every budget in one file."""
    template = _finance_template(fs, suffix)
    if fs == "kesafim2000" and budgets:
        return [_item("finance", template, division, b, finance_software=fs) for b in budgets]
    return [_item("finance", template, division, finance_software=fs)]


def _generic_checklist(school: dict, accounts: list[dict], division_scope: list[str] | None, multi_division: bool) -> dict:
    """No check history to go by for these divisions — ask generically."""
    scoped_accounts = [a for a in accounts if not division_scope or a.get("division_type") in division_scope]
    finance_softwares = sorted({a["finance_software"] for a in scoped_accounts if _known_finance_software(a.get("finance_software"))})
    if not finance_softwares and _known_finance_software(school.get("finance_software")):
        finance_softwares = [school["finance_software"]]

    item_division = division_scope[0] if division_scope else None
    if item_division:
        suffix = f" - {DIVISION_LABELS.get(item_division, item_division)}"
    else:
        suffix = " (כלל החטיבות)" if multi_division else ""

    items = [
        _item("tikhnun", _tikhnun_label(suffix), item_division),
        _item("gefen", _gefen_template(suffix), item_division),
    ]
    # Neither gefen_accounts nor the school itself has a finance_software on record — still ask
    # for *something*, generically, rather than silently dropping the requirement.
    for fs in finance_softwares or [None]:
        items += _finance_items(fs, [], item_division, suffix)
    return {
        "items": items,
        "no_baseline_this_year": True,
        "divisions": [a["division_type"] for a in scoped_accounts],
        "multi_division": multi_division,
    }


def build_upload_checklist(db, school: dict, academic_year: str | None = None, division_scope: list[str] | None = None) -> dict:
    """Builds the checklist of expected files for a school's meeting-upload
    request. Falls back to a generic checklist when there's no check_metrics
    data for the given academic_year yet (budgets can differ year to year,
    so history from other years is not used as a substitute). division_scope limits it to
    one recipient's divisions; None = the whole school."""
    academic_year = academic_year or DEFAULT_ACADEMIC_YEAR
    school_id = school["id"]

    accounts_res = db.table("gefen_accounts").select("division_type, finance_software").eq("school_id", school_id).execute()
    accounts = accounts_res.data or []

    metrics_res = (
        db.table("check_metrics")
        .select("division_type, budget_name")
        .eq("school_id", school_id)
        .eq("academic_year", academic_year)
        .execute()
    )
    metrics = metrics_res.data or []

    # A scope exists only at a six-year school, whose one-division list must still tell files
    # of the other division apart, even if only one division has check history so far.
    all_divisions = {m["division_type"] for m in metrics if m.get("division_type")} or {a["division_type"] for a in accounts}
    multi_division = bool(division_scope) or len(all_divisions) > 1

    scoped_metrics = [m for m in metrics if not division_scope or m.get("division_type") in division_scope]
    if not scoped_metrics:
        return _generic_checklist(school, accounts, division_scope, multi_division)

    divisions = sorted({m["division_type"] for m in scoped_metrics if m.get("division_type")})
    show_suffix = len(divisions) > 1

    items = []
    for div in divisions:
        suffix = f" - {DIVISION_LABELS.get(div, div)}" if show_suffix else ""
        budgets = sorted({m["budget_name"] for m in scoped_metrics if m.get("division_type") == div and m.get("budget_name")})
        items.append(_item("tikhnun", _tikhnun_label(suffix), div))
        for b in budgets:
            items.append(_item("gefen", _gefen_template(suffix), div, b))

    # A whole-school finance item stays division-free; a scoped one must be answered for its own division.
    finance_division = divisions[0] if division_scope and divisions else None
    all_budgets = sorted({m["budget_name"] for m in scoped_metrics if m.get("budget_name")})
    finance_softwares = {a["finance_software"] for a in accounts if a.get("division_type") in divisions and _known_finance_software(a.get("finance_software"))}
    if not finance_softwares and _known_finance_software(school.get("finance_software")):
        finance_softwares = {school["finance_software"]}
    for fs in sorted(finance_softwares) or [None]:
        items += _finance_items(fs, all_budgets, finance_division)

    return {"items": items, "no_baseline_this_year": False, "divisions": divisions, "multi_division": multi_division}


# ---------------------------------------------------------------------------
# What the school is told about each file — computed when shown, never stored, so a check file
# request's saved list (requested_items) gets it too.
# ---------------------------------------------------------------------------

GUIDE_KEYS = ("tikhnun", "gefen", "kesafim2000", "payscool", "schoolcash", "finance_unknown")


def item_key(item: dict) -> str:
    return "|".join(str(item.get(k) or "") for k in ("kind", "finance_software", "division_type", "budget_name"))


def can_mark_no_expenses(item: dict) -> bool:
    """Only a Kesafim2000 file of one budget: a budget with no expenses yet may have nothing to export."""
    return item.get("kind") == "finance" and item.get("finance_software") == "kesafim2000" and bool(item.get("budget_name"))


def _budget_group(item: dict) -> tuple | None:
    """Items of one file kind that differ only by budget (one line in an email)."""
    if not (item.get("label_template") and item.get("budget_name")):
        return None
    return item.get("kind"), item.get("finance_software"), item.get("division_type"), item["label_template"]


def item_guidance(item: dict, multi_division: bool = False, budgets_in_group: int = 2) -> dict:
    """{hint, guide}: the one line said about the file (email + upload page) and which "איך
    מורידים?" explanation the page opens. An item with no division at a school with several
    divisions is downloaded once per division. budgets_in_group = how many budgets of the same
    file are asked for: with only one, "a separate file per budget" would only confuse."""
    kind = item.get("kind")
    every_division = multi_division and not item.get("division_type")
    and_division = " ולכל חטיבה" if every_division else ""
    one_budget = bool(item.get("budget_name")) and budgets_in_group < 2
    if kind == "tikhnun":
        once = "פעם אחת בלבד לכל חטיבה" if every_division else "פעם אחת בלבד"
        return {"guide": "tikhnun", "hint": f"מורידים {once}, גם אם יש כמה תקציבים"}
    if kind == "gefen":
        if one_budget:
            hint = None
        elif item.get("budget_name"):
            hint = "קובץ נפרד לכל תקציב"
        else:
            hint = f"מורידים בנפרד לכל תקציב{and_division}, ומעלים את כולם"
        return {"guide": "gefen", "hint": hint}
    if kind == "finance":
        fs = item.get("finance_software")
        if fs == "kesafim2000":
            if one_budget:
                hint = "מסננים לפי סוג התקציב לפני ההורדה"
            elif item.get("budget_name"):
                hint = "קובץ נפרד לכל סוג תקציב"
            else:
                hint = f"מורידים בנפרד לכל סוג תקציב{and_division}, ומעלים את כולם"
            return {"guide": "kesafim2000", "hint": hint}
        if fs == "payscool":
            return {"guide": "payscool", "hint": 'מורידים פעם אחת, אחרי סימון "קבץ לפי סוג תקציב"'}
        if fs == "schoolcash":
            return {"guide": "schoolcash", "hint": "מורידים לפי סוג תקציב"}
        return {"guide": "finance_unknown", "hint": "מורידים לפי סוג תקציב"}
    return {"guide": None, "hint": None}


def _group_sizes(items: list[dict]) -> dict[tuple, int]:
    sizes: dict[tuple, int] = {}
    for item in items:
        group = _budget_group(item)
        if group:
            sizes[group] = sizes.get(group, 0) + 1
    return sizes


def _division_label(item: dict) -> str | None:
    """Which division the item's own name says it is for — read from the label, so a request saved
    before this existed (requested_items) shows the same thing its name always said."""
    label = item.get("label") or ""
    division = DIVISION_LABELS.get(item.get("division_type") or "")
    if division and f" - {division}" in label:
        return division
    if "(כלל החטיבות)" in label:
        return "כלל החטיבות"
    return None


def public_items(comparison: dict, multi_division: bool = False) -> list[dict]:
    """The checklist as the school's upload page shows it. kind / finance_software / budget_name /
    division_label let the page group the files by kind (one title per kind, a row per budget)."""
    sizes = _group_sizes(comparison["items"])
    return [{
        "label": i["label"],
        "received": i["received"],
        "no_expenses": bool(i.get("no_expenses")),
        "item_key": item_key(i),
        "can_mark_no_expenses": can_mark_no_expenses(i),
        "kind": i.get("kind"),
        "finance_software": i.get("finance_software") if i.get("finance_software") in FINANCE_SOFTWARE_LABELS else None,
        "budget_name": i.get("budget_name"),
        "division_label": _division_label(i),
        **item_guidance(i, multi_division, sizes.get(_budget_group(i), 0)),
    } for i in comparison["items"]]


def email_lines(items: list[dict], multi_division: bool = False) -> list[tuple[str, str | None]]:
    """[(label, hint)] for an email: one budget's items of the same file kind are joined into one
    line ("קובץ אקסל דיווח ביצוע גפן, תקומה"), so the email stays short."""
    sizes = _group_sizes(items)
    lines: list[tuple[str, str | None]] = []
    groups: dict[tuple, int] = {}
    budgets: dict[int, list[str]] = {}
    for item in items:
        group = _budget_group(item)
        if not group:
            lines.append((item["label"], item_guidance(item, multi_division)["hint"]))
            continue
        if group not in groups:
            groups[group] = len(lines)
            lines.append(("", item_guidance(item, multi_division, sizes[group])["hint"]))
            budgets[groups[group]] = []
        index = groups[group]
        budgets[index].append(item["budget_name"])
        lines[index] = (_with_budget(group[3], ", ".join(budgets[index])), lines[index][1])
    return lines


def files_list_email_html(lines: list[tuple[str, str | None]]) -> str:
    """The file list of a file-request email: each file in bold, its download hint under it."""
    rows = "".join(
        "<li style='margin-bottom:8px'>"
        f"<b>{html.escape(label, quote=False)}</b>"
        + (f"<br><span style='font-size:13px; color:#64748b;'>{html.escape(hint, quote=False)}</span>" if hint else "")
        + "</li>"
        for label, hint in lines
    )
    return f"<ul style='margin: 4px 0 12px 0; padding: 0 22px 0 0; color: #334155;'>{rows}</ul>"


HOW_TO_DOWNLOAD_NOTE = "לא בטוחים איך מורידים? בקישור יש הסבר עם צילומי מסך לכל קובץ."


def fetch_no_expenses(db, source: str, ref_id: str, academic_year: str | None = None) -> dict[str, set[str]]:
    """{academic_year: item keys} the school marked "אין הוצאות בתקציב זה" (source = "meeting" |
    "check", ref_id = meeting id | batch id). Non-fatal: a failed read just shows nothing marked."""
    try:
        query = db.table("upload_no_expenses").select("academic_year, item_key").eq("source", source).eq("ref_id", ref_id)
        if academic_year:
            query = query.eq("academic_year", academic_year)
        out: dict[str, set[str]] = {}
        for r in query.execute().data or []:
            out.setdefault(r["academic_year"], set()).add(r["item_key"])
        return out
    except Exception as exc:
        logger.warning("upload_no_expenses read failed (non-fatal): %s", exc)
        return {}


def file_type_label(identified_type: str | None, division_type: str | None, budgets: list[str] | None, multi_division: bool = False) -> str:
    """Human-readable Hebrew label for an uploaded file's classification, used
    in the advisor-facing uploaded-files table. multi_division adds which divisions a planning
    or finance file serves, which only means something at a six-year school."""
    both_part = f" - {BOTH_DIVISIONS_LABEL}" if multi_division and division_type == "both" else ""
    division_part = f" - {DIVISION_LABELS[division_type]}" if multi_division and division_type in DIVISION_LABELS else both_part
    if identified_type == "gefen":
        div_label = DIVISION_LABELS.get(division_type, "") if division_type else ""
        budgets_part = f" {', '.join(budgets)}" if budgets else ""
        return f"דיווח ביצוע{budgets_part}{' - ' + div_label if div_label else both_part}"
    if identified_type == "tikhnun":
        b = ", ".join(budgets) if budgets else ""
        return f"תכנון{' (' + b + ')' if b else ''}{division_part}"
    if identified_type in FINANCE_SOFTWARE_ONLY_KINDS:
        budgets_part = f" {', '.join(budgets)}" if budgets else ""
        return f"קובץ פירוט הוצאות{budgets_part} מ{FINANCE_SOFTWARE_LABELS.get(identified_type, identified_type)}{division_part}"
    return "לא זוהה"


def reusable_finance_file(item: dict, received_files: list[dict]) -> dict | None:
    """For a still-missing per-division finance item: an uploaded file of the same software
    that an advisor could confirm also serves this division. Detection can't always tell — a
    combined export looks single-division when the other division had no expenses. A file known
    to be another budget's is never offered."""
    if item.get("kind") != "finance" or not item.get("division_type"):
        return None
    software = item.get("finance_software")
    budget = item.get("budget_name")
    return next((
        f for f in received_files
        if f.get("identified_type") in FINANCE_SOFTWARE_ONLY_KINDS and (not software or f.get("identified_type") == software)
        and (not budget or not f.get("budgets") or budget in f["budgets"])
    ), None)


def _budget_received(item: dict, files: list[dict], open_budgets: set[str]) -> bool:
    """One budget's item (gefen / Kesafim2000), given the files of its division and kind. A file
    whose budget couldn't be told satisfies at most one still-open budget item, lowest name first,
    so one file is never counted twice. open_budgets = this group's budgets nothing settled yet."""
    budget = item["budget_name"]
    confirmed = {b for f in files for b in (f.get("budgets") or [])}
    if budget in confirmed:
        return True
    unconfirmed = sum(1 for f in files if not f.get("budgets"))
    claimed_by_earlier = sum(1 for b in open_budgets if b < budget and b not in confirmed)
    return unconfirmed > claimed_by_earlier


def compute_upload_comparison(checklist: dict, received_files: list[dict], no_expenses: set[str] | None = None) -> dict:
    """received_files: rows from meeting_upload_files (identified_type,
    division_type, budgets, covers_divisions). Purely a lightweight expected-vs-received diff —
    does NOT run the real reconciliation. Files are a shared pool for the meeting: a file
    counts for every division it serves, whoever uploaded it. no_expenses = item keys the school
    marked "אין הוצאות בתקציב זה" (fetch_no_expenses) — those count as received."""
    no_expenses = no_expenses or set()
    divisions_expected = checklist.get("divisions") or []
    tikhnun_needed = max(1, len(divisions_expected)) if divisions_expected else 1
    # A school with 0 or 1 real divisions (יסודי, or any non-six-year school) — the file
    # classifier's division_type ("tikkon"/"beinayim"/"both", from tikkon/beinayim report
    # codes) is a different vocabulary than the school's own division_type ("yesodi" etc.)
    # and can never match it directly. There's no ambiguity to resolve for such a school —
    # any successfully-identified gefen file is necessarily "the" division's file.
    is_multi_division = checklist.get("multi_division", len(divisions_expected) > 1)

    gefen_files = [f for f in received_files if f.get("identified_type") == "gefen"]
    gefen_unclear = any(not f.get("division_type") for f in gefen_files)

    tikhnun_files = [f for f in received_files if f.get("identified_type") == "tikhnun"]
    tikhnun_covered = {d for f in tikhnun_files for d in (file_divisions(f) or ())}
    # Unclassified planning files (uploaded before classification existed) keep the old
    # count-based rule: enough of them satisfy whatever no classified file covers.
    tikhnun_unknown_count = sum(1 for f in tikhnun_files if file_divisions(f) is None)
    tikhnun_uncovered_items = sum(
        1 for i in checklist["items"]
        if i["kind"] == "tikhnun" and _division_key(i.get("division_type")) not in tikhnun_covered
    )
    finance_files = [f for f in received_files if f.get("identified_type") in FINANCE_SOFTWARE_ONLY_KINDS]

    marked = {item_key(i) for i in checklist["items"] if can_mark_no_expenses(i) and item_key(i) in no_expenses}

    def finance_candidates(item: dict) -> list[dict]:
        fs = item.get("finance_software")
        div = item.get("division_type")
        candidates = [f for f in finance_files if not fs or f["identified_type"] == fs]
        if div and is_multi_division:
            # An unclassified file (from before classification existed) still counts.
            candidates = [f for f in candidates if file_divisions(f) is None or _division_key(div) in file_divisions(f)]
        return candidates

    result_items = []
    for item in checklist["items"]:
        kind = item["kind"]
        div = item.get("division_type")
        div_key = _division_key(div)
        if item_key(item) in marked:
            # A file of that very budget that arrived anyway wins over the mark.
            has_file = any(item["budget_name"] in (f.get("budgets") or []) for f in finance_candidates(item))
            result_items.append({**item, "received": True, "no_expenses": not has_file})
            continue
        if kind == "tikhnun":
            if div and is_multi_division:
                received = div_key in tikhnun_covered or tikhnun_unknown_count >= tikhnun_uncovered_items
            else:
                received = len(tikhnun_files) >= tikhnun_needed
        elif kind == "gefen":
            budget = item.get("budget_name")
            matching_div_files = [
                f for f in gefen_files
                if not div or not is_multi_division or div_key in (file_divisions(f) or ())
            ]
            confirmed_budgets = {b for f in matching_div_files for b in (f.get("budgets") or [])}
            if not budget:
                received = bool(matching_div_files)
            elif budget in confirmed_budgets:
                received = True
            else:
                # Interim fallback until real per-file budget identification lands
                # (see zihuy_core.identify integration): an uploaded gefen file whose
                # budget couldn't be confirmed can provisionally satisfy at most one
                # still-missing budget item in its division, picked deterministically
                # (lowest budget name first) so one file is never double-counted.
                unconfirmed_count = sum(1 for f in matching_div_files if not f.get("budgets"))
                claimed_by_earlier_items = sum(
                    1 for i in checklist["items"]
                    if i["kind"] == "gefen" and i.get("division_type") == div
                    and i.get("budget_name") and i["budget_name"] < budget
                    and i["budget_name"] not in confirmed_budgets
                )
                received = unconfirmed_count > claimed_by_earlier_items
        elif kind == "finance":
            candidates = finance_candidates(item)
            if item.get("budget_name"):
                open_budgets = {
                    i["budget_name"] for i in checklist["items"]
                    if i["kind"] == "finance" and i.get("budget_name") and item_key(i) not in marked
                    and i.get("finance_software") == item.get("finance_software") and i.get("division_type") == div
                }
                received = _budget_received(item, candidates, open_budgets)
            else:
                received = bool(candidates)
        else:
            received = False
        result_items.append({**item, "received": received})

    return {
        "items": result_items,
        "all_received": all(i["received"] for i in result_items),
        "no_baseline_this_year": checklist["no_baseline_this_year"],
        # Surfaced (not fatal) when a multi-division school got a gefen file whose division
        # couldn't be auto-detected — the secretary/advisor should double-check it by hand
        # rather than the item silently sitting as "not received" forever with no explanation.
        "gefen_division_unclear": is_multi_division and gefen_unclear,
    }
