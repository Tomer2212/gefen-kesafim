"""A planning file's division: its "שלב מוסד" when that names one division, its report
codes when the stage is combined (2026-12-23, school 420463)."""
from pathlib import Path

import openpyxl

from routers.analyze_router import (
    _assign_tikhnun_pair,
    _tikhnun_division_from,
    _tikhnun_division_of,
)

Y = 'תשפ"ז'
ELYONA = {91, 100, 105, 106}
CHATIVA = {43, 57, 132, 161}


def test_explicit_stage_ignores_codes():
    assert _tikhnun_division_from("תיכון", CHATIVA, Y) == "tikkon"
    assert _tikhnun_division_from("חטיבת ביניים", ELYONA, Y) == "beinayim"
    assert _tikhnun_division_from('יסודי וחט"ב', ELYONA, Y) == "beinayim"
    assert _tikhnun_division_from("", ELYONA, Y) == "beinayim"
    assert _tikhnun_division_from(None, set(), Y) == "beinayim"


def test_combined_stage_follows_codes():
    assert _tikhnun_division_from("יסודי ועליונה", ELYONA, Y) == "tikkon"
    assert _tikhnun_division_from('חט"ב + עליונה', CHATIVA, Y) == "beinayim"
    assert _tikhnun_division_from('יסודי חט"ב ועליונה', ELYONA | CHATIVA, Y) == "both"
    assert _tikhnun_division_from('חט"ב + עליונה', set(), Y) is None
    assert _tikhnun_division_from('חט"ב + עליונה', {999}, Y) is None


def _plan(tmp_path: Path, name: str, codes: list[int]) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "פירוט המענים"
    ws.append([f"h{i}" for i in range(20)])
    for c in codes:
        row = [None] * 20
        row[17] = c
        ws.append(row)
    p = tmp_path / name
    wb.save(p)
    return p


def test_codes_read_from_file_and_pair_assigned(tmp_path):
    p_el = _plan(tmp_path, "el.xlsx", sorted(ELYONA))
    p_ch = _plan(tmp_path, "ch.xlsx", sorted(CHATIVA))
    td_el = {"school_stage": "יסודי ועליונה"}
    td_ch = {"school_stage": "יסודי ועליונה"}
    assert _tikhnun_division_of(td_el, p_el, Y) == "tikkon"
    assert _tikhnun_division_of(td_ch, p_ch, Y) == "beinayim"
    # Both files say the same combined stage — the old rule made both beinayim.
    tikkon, beinayim = _assign_tikhnun_pair(td_ch, td_el, [p_ch, p_el], Y)
    assert tikkon is td_el and beinayim is td_ch


def test_pair_without_paths_keeps_old_rule():
    td0, td1 = {"school_stage": "תיכון"}, {"school_stage": "חטיבת ביניים"}
    assert _assign_tikhnun_pair(td1, td0) == (td0, td1)
