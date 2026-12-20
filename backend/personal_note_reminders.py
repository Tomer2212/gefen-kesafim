"""Reminders on personal notes (אזור אישי → ראשי → "פתקים", ⏰): when a note's `remind_at` comes,
its owner gets a bell notification
titled תזכורת לפתק: "<the note>" (`note_text` = the whole note, `note_id` → the bell row / popup
open אזור אישי → ראשי with the note outlined). Runs inside the 5-minute `tasks-recompute-progress` cron —
so a reminder may arrive a few minutes late (the reminder window says so).

A reminder is claimed by setting `reminded_at` only where it is still NULL, so two overlapping
runs never send it twice; a failed notification insert releases the claim for the next run.
A done note's reminder was already cleared (personal_router.update_note); a deleted note takes
its reminder with it.
"""
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

NOTIFICATION_TYPE = "personal_note_reminder"
PREVIEW_CHARS = 100
TITLE_NOTE_CHARS = 150
BATCH = 200


def _title(content: str) -> str:
    """תזכורת לפתק: "…" — one line, cut for screens that show the title as is (the bell row and
    the popup build it from note_text and show the whole note)."""
    text = " ".join(content.split())
    if len(text) > TITLE_NOTE_CHARS:
        text = text[:TITLE_NOTE_CHARS].rstrip() + "…"
    return f'תזכורת לפתק: "{text}"'


def run(db, now: datetime | None = None) -> dict:
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    due = (
        db.table("personal_notes").select("id, user_id, content")
        .lte("remind_at", now_iso).is_("reminded_at", "null").is_("done_at", "null")
        .order("remind_at").limit(BATCH).execute().data or []
    )
    sent = failed = 0
    for note in due:
        claimed = (
            db.table("personal_notes").update({"reminded_at": now_iso})
            .eq("id", note["id"]).is_("reminded_at", "null").execute().data or []
        )
        if not claimed:
            continue
        content = (note.get("content") or "").strip()
        try:
            db.table("notifications").insert({
                "recipient_id": note["user_id"], "type": NOTIFICATION_TYPE,
                "data": {"title": _title(content), "note_text": content,
                         "note_preview": content[:PREVIEW_CHARS], "note_id": note["id"],
                         "deeplink": f"/profile?tab=home&note={note['id']}"},
            }).execute()
            sent += 1
        except Exception as exc:
            failed += 1
            logger.warning("personal note reminder %s: notification failed, will retry: %s", note["id"], exc)
            try:
                db.table("personal_notes").update({"reminded_at": None}).eq("id", note["id"]).execute()
            except Exception as undo_exc:
                logger.warning("personal note reminder %s: releasing the claim failed: %s", note["id"], undo_exc)
    return {"sent": sent, "failed": failed}
