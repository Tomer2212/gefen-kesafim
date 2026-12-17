"""One number saved on two contacts of the SAME school raised "which school?" with that school
listed twice (2026-12-17, "גוונים 675694": secretary + finance contact "עמית"; 107 of 223 prompts).
A call is now matched to PEOPLE (school + name): one person → no question; one school with
different names → "which contact?"; several schools → each school once. Fully offline."""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from routers import calls_router as cr  # noqa: E402

PHONE = "054-4356540"
SUFFIX = cr._phone_suffix(PHONE)


def _m(school_id, name, role, school_name=None):
    return {"name": name, "role": role, "school_id": school_id, "school_name": school_name or f"school {school_id}"}


def _resolve(matches, resolutions=None):
    return cr._resolve_contact_for_call({SUFFIX: matches}, {}, resolutions or {}, "c1", PHONE)


def test_same_school_same_name_is_resolved_without_a_question():
    out = _resolve([_m("s1", "עמית", "מנהלנ/ית"), _m("s1", " עמית ", "אחראי/ת כספים")])
    assert out["pending_school_resolution"] is False
    assert out["school_id"] == "s1"
    assert out["contact_name"] == "עמית"
    assert out["contact_role"] == "מנהלנ/ית, אחראי/ת כספים"


def test_principal_of_both_stages_gives_no_stage_signal():
    out = _resolve([_m("s1", "אחמד", "מנהל/ת"), _m("s1", "אחמד", "מנהל/ת חט\"ב")])
    assert out["pending_school_resolution"] is False
    # Meeting attribution reads only an exact single principal role as a stage signal.
    assert out["contact_role"] not in ("מנהל/ת", "מנהל/ת חט\"ב")


def test_same_school_different_names_asks_which_contact():
    out = _resolve([_m("s1", "נטלי", "מנהל/ת"), _m("s1", "בת אל", "אחראי/ת כספים")])
    # The school is certain: the call is its own at once (calls tab, meeting "בפועל"),
    # only the person is still asked.
    assert out["pending_school_resolution"] is False
    assert out["pending_contact_resolution"] is True
    assert out["school_id"] == "s1"
    assert out["contact_name"] == "נטלי / בת אל"
    assert out["candidate_schools"] == [{"id": "s1", "name": "school s1"}]
    assert [c["name"] for c in out["candidate_contacts"]] == ["נטלי", "בת אל"]


def test_several_schools_list_each_school_once():
    out = _resolve([_m("s1", "עמית", "מנהלנ/ית"), _m("s1", "עמית", "אחראי/ת כספים"), _m("s2", "עמית", "מנהל/ת")])
    assert out["pending_school_resolution"] is True
    assert [s["id"] for s in out["candidate_schools"]] == ["s1", "s2"]


def test_answer_with_a_contact_returns_that_contact():
    matches = [_m("s1", "נטלי", "מנהל/ת"), _m("s1", "בת אל", "אחראי/ת כספים")]
    out = _resolve(matches, {"c1": {"resolved_school_id": "s1", "resolved_contact_name": "בת אל"}})
    assert out["pending_school_resolution"] is False
    assert (out["contact_name"], out["contact_role"]) == ("בת אל", "אחראי/ת כספים")


def test_answer_by_school_only_shows_every_person_of_that_school():
    matches = [_m("s1", "נטלי", "מנהל/ת"), _m("s1", "בת אל", "אחראי/ת כספים"), _m("s2", "דנה", "מנהל/ת")]
    out = _resolve(matches, {"c1": {"resolved_school_id": "s1"}})
    assert out["school_id"] == "s1"
    assert out["contact_name"] == "נטלי / בת אל"


def test_unique_school_list_drops_stored_duplicates():
    stored = [{"id": "s1", "name": "a"}, {"id": "s1", "name": "a"}, {"id": "s2", "name": "b"}]
    assert cr._unique_school_list(stored) == [{"id": "s1", "name": "a"}, {"id": "s2", "name": "b"}]


def test_prompt_wording_for_one_school_asks_who():
    title, text = cr._ambiguous_prompt_wording({
        "contact_name": "נטלי", "counterpart_phone": "0544356540",
        "candidate_schools": [{"id": "s1", "name": "גוונים"}],
    })
    assert "איש קשר" in title
    assert "גוונים" in text and "מיהו איש הקשר" in text


class _Rows:
    def __init__(self, rows):
        self.data = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return self


def test_hidden_chativa_contacts_are_not_matched(monkeypatch):
    """A חט"ב row hidden on the card ("same person", or not six-year) may hold stale values."""
    school = {
        "id": "s1", "name": "x", "stage": "sheshshnati", "secretary_same_person": True,
        "secretary_name": "עמית", "secretary_phone": "0501111111",
        "secretary_chativa_name": "ישנה", "secretary_chativa_phone": "0502222222",
        "finance_same_person": False,
        "finance_contact_chativa_name": "רונית", "finance_contact_chativa_phone": "0503333333",
    }

    class _Db:
        def table(self, _name):
            return _Rows([school])

    monkeypatch.setattr(cr, "get_admin_client", lambda: _Db())
    cmap = cr._build_contact_map("org")
    assert cr._phone_suffix("0502222222") not in cmap
    # "same person" for both divisions → one row naming both (no tichon-only signal)
    assert cmap[cr._phone_suffix("0501111111")][0]["role"] == "מנהלנ/ית, מנהלנ/ית חט\"ב"
    assert cmap[cr._phone_suffix("0503333333")][0]["role"] == "אחראי/ת כספים חט\"ב"
    school["stage"] = "tikkon"
    assert cr._phone_suffix("0503333333") not in cr._build_contact_map("org")


def test_school_phone_suffixes_follow_the_card():
    from routers.schools_router import _school_phone_suffixes
    row = {"stage": "sheshshnati", "secretary_same_person": False,
           "secretary_phone": "0501111111", "secretary_chativa_phone": "0502222222"}
    assert cr._phone_suffix("0502222222") in _school_phone_suffixes(row)
    assert cr._phone_suffix("0502222222") not in _school_phone_suffixes({**row, "secretary_same_person": True})


def test_mixed_prompt_asks_who_when_a_school_has_two_people():
    title, text = cr._ambiguous_prompt_wording({
        "contact_name": "א", "counterpart_phone": "0501234567",
        "candidate_schools": [{"id": "s1", "name": "א1"}, {"id": "s2", "name": "ב2"}],
        "candidate_contacts": [{"school_id": "s1"}, {"school_id": "s1"}, {"school_id": "s2"}],
    })
    assert "איש קשר" in title and "בבתי הספר" in text
