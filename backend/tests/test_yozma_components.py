"""The "יוזמות וצרכים" table counts a response with several components (col N, עלות
למרכיב) component by component under each component's own report code — school 681379,
20.12.26: 757139/757140 each hold a כיבוד (68) and נלוות (69) components, and the whole
response cost (col P) used to be credited to כיבוד."""
import copy

from routers.analyze_router import _ComponentDedup, _fix_root_yozma, _planned_by_code

BUDGET = 'תקציב פל"ג'
CODES = ["69", "70", "68", "71"]


def _row(plan, code, n, p, basket="סל מענים פדגוגיים", desc="יוזמה", comp=""):
    r = [None] * 20
    r[0], r[1], r[2], r[3], r[4] = BUDGET, 2027, 681379, "בית ספר", 'חט"ב בלבד'
    r[5], r[6], r[7], r[8], r[9] = basket, "יוזמות", "מענה מוסדי", desc, plan
    r[11], r[12], r[13], r[14], r[15], r[17] = comp, comp, n, p, p, code
    return r


HEADER = [None] * 20

ROWS_681379 = [
    HEADER,
    _row(42113, "43", None, 13440),
    _row(757140, "68", 3000, 12225, desc="ב", comp="כיבוד"),
    _row(757140, "69", 7185, 12225, desc="ב", comp="נלוות פעילות"),
    _row(757140, "69", 2040, 12225, desc="ב", comp="נלוות ציוד"),
    _row(748975, "69", 4000, 4000, desc="ג", comp="נלוות"),
    _row(757139, "68", 2000, 13000, desc="ד", comp="כיבוד"),
    _row(757139, "69", 2000, 13000, desc="ד", comp="נלוות הסעות"),
    _row(757139, "69", 6000, 13000, desc="ד", comp="נלוות פעילות"),
    _row(757139, "69", 3000, 13000, desc="ד", comp="נלוות אולם"),
]


def test_components_counted_under_their_own_code():
    got = _planned_by_code(ROWS_681379, CODES)
    assert got == {"69": 24225, "70": 0, "68": 5000, "71": 0}


def test_budget_filter_gives_the_same_for_a_single_budget():
    assert _planned_by_code(ROWS_681379, CODES, "פל\"ג") == _planned_by_code(ROWS_681379, CODES)


def test_without_component_costs_first_row_p_as_before():
    rows = [HEADER, _row(1, "68", None, 5000), _row(1, "69", None, 5000), _row(2, "69", None, 700)]
    # tikhnun_processor's rule: one row per A-J, the first one, its P under its code.
    assert _planned_by_code(rows, CODES) == {"69": 700, "70": 0, "68": 5000, "71": 0}


def test_response_in_two_baskets_counted_once():
    # Each basket lists every component; P is each basket's share (3,000 + 1,000 = 4,000).
    rows = [HEADER,
            _row(9, "68", 1000, 3000, basket="סל א", comp="כיבוד"),
            _row(9, "69", 3000, 3000, basket="סל א", comp="נלוות"),
            _row(9, "68", 1000, 1000, basket="סל ב", comp="כיבוד"),
            _row(9, "69", 3000, 1000, basket="סל ב", comp="נלוות")]
    assert _planned_by_code(rows, CODES) == {"69": 3000, "70": 0, "68": 1000, "71": 0}


def test_identical_looking_components_are_each_counted():
    # Saved check 8293e8e9: two "רכוש קבוע 40,000" rows of one 80,000 response.
    rows = [HEADER,
            _row(743492, "70", 40000, 80000, comp="מרחבי למידה"),
            _row(743492, "70", 40000, 80000, comp="מרחבי למידה")]
    assert _planned_by_code(rows, CODES)["70"] == 80000


def test_split_response_with_repeated_components():
    # Saved check aab2c80f: response 7005, 13,000 split 12,967 + 33, "הסעות 2,500" twice.
    comps = [("הסעות", 2500), ("כניסה", 1000), ("הסעות", 2500), ("הסעות", 3000),
             ("אבטחה", 1000), ("כניסה", 3000)]
    rows = [HEADER]
    for basket, p in (("מורשת", 12967), ("סל חברתי", 33)):
        rows += [_row(7005, "69", n, p, basket=basket, comp=c) for c, n in comps]
    assert _planned_by_code(rows, CODES)["69"] == 13000


def _root(betikhnun_by_code, max_=49820, flexible=1600):
    caps = {"69": 49820, "70": 24910, "68": 7473, "71": 4982}
    detail = [{"label": c, "code": c, "cap": caps[c], "betikhnun": betikhnun_by_code.get(c, 0),
               "meshuyakh": 0, "hefresh": 0} for c in CODES]
    total = sum(betikhnun_by_code.values())
    y = {"max": max_, "betikhnun": total, "hefresh": max_ - total, "is_negative": False, "detail": detail}
    return {"overview": {"flexible_remaining": flexible}, "yozma_03": copy.deepcopy(y), "yozma_04": y}


def test_root_recounted_for_681379():
    tr = _root({"69": 4000, "68": 25225})
    _fix_root_yozma(tr, ROWS_681379)
    d = {x["code"]: x for x in tr["yozma_04"]["detail"]}
    assert d["68"]["betikhnun"] == 5000 and d["68"]["hefresh"] == 1600
    assert d["69"]["betikhnun"] == 24225
    assert tr["yozma_04"]["betikhnun"] == 29225 and tr["yozma_04"]["hefresh"] == 20595


def test_root_untouched_when_already_right():
    tr = _root({"69": 24225, "68": 5000})
    for y in (tr["yozma_03"], tr["yozma_04"]):
        for x in y["detail"]:
            x["hefresh"] = 12345  # sentinel: must not be recomputed
    before = copy.deepcopy(tr)
    _fix_root_yozma(tr, ROWS_681379)
    assert tr == before


# --- "טרם דווח" / "סכום חייב בדיווח" / "ניהול ותפעול": which rows count (_ComponentDedup) ---

def _counted(rows):
    d = _ComponentDedup()
    return [r for r in rows[1:] if d.counts(r, str(r[17]))]


def test_identical_components_in_one_basket_each_count():
    # School 212274: 743492 = 2 × "מרחבי למידה 40,000" (response total 80,000).
    rows = [HEADER,
            _row(743492, "70", 40000, 80000, comp="מרחבי למידה"),
            _row(743492, "70", 40000, 80000, comp="מרחבי למידה")]
    assert sum(r[13] for r in _counted(rows)) == 80000


def test_components_of_a_split_response_count_once():
    rows = [HEADER,
            _row(9, "68", 1000, 3000, basket="סל א", comp="כיבוד"),
            _row(9, "69", 3000, 3000, basket="סל א", comp="נלוות"),
            _row(9, "69", 3000, 3000, basket="סל א", comp="נלוות"),
            _row(9, "68", 1000, 1000, basket="סל ב", comp="כיבוד"),
            _row(9, "69", 3000, 1000, basket="סל ב", comp="נלוות"),
            _row(9, "69", 3000, 1000, basket="סל ב", comp="נלוות")]
    got = _counted(rows)
    assert sum(r[13] for r in got) == 7000
    assert {r[5] for r in got} == {"סל א"}


def test_rows_without_component_cost_count_once_per_response_and_code():
    rows = [HEADER, _row(1, "68", None, 5000), _row(1, "68", None, 5000), _row(1, "69", None, 5000)]
    assert [r[17] for r in _counted(rows)] == ["68", "69"]
