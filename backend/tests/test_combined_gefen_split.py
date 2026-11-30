"""A combined (both-divisions) doch — alone or next to a single-division one — for a school whose
two divisions are separate Gefen accounts is checked per division (field case 2026-11-30, school
540302: the upload stopped with gefen_division_ambiguous). Offline — synthetic doch files only."""
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR.parent / ".env")

from logic.gefen_processor import load_gefen  # noqa: E402
from routers.analyze_router import (  # noqa: E402
    _detect_gefen_division,
    _load_gefen_files_unmerged,
    _needs_combined_gefen_split,
    _split_combined_gefen_files,
)

YEAR = 'תשפ"ז'
HEADER = [
    "מסלול רכישה", "קוד דווח", "סוג מענה", "שם מענה", "מספר חשבונית", "תאריך חשבונית",
    "קוד ושם ספק", "מהות ההוצאה", "מספר פריט בחשבונית", "כמות", "תאור פריט", "סכום פריט",
    "סטטוס חשבונית", "האם קיים קובץ",
]


def _row(code, invoice=None, amount=None, name="x"):
    supplier = "30309488- ספק" if invoice else None
    return ["מסלול", code, "סוג", name, invoice, "11-10-2026" if invoice else None, supplier,
            None, None, None, None, amount, "--" if invoice else None, "כן" if invoice else "לא"]


BEINAYIM_BLOCK = [
    _row("132", name="placeholder"),
    _row("68", "1001", 100),
    _row("69", "1002", 200),
    _row("177", name="כח אדם"),       # placeholder with a code of neither division
    _row(None, name="מענה אינטרנט"),  # placeholder with no code
]
TIKKON_BLOCK = [
    _row("104", "2001", 300),
    _row("105", "2002", 400),
    _row("177", name="כח אדם"),
    _row(None, name="תחזוקת מחשבים"),
]


def _write(path: Path, rows: list) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "דיווח ביצוע"
    ws.append(HEADER)
    for r in rows:
        ws.append(r)
    wb.save(str(path))
    return path


def _split(tmp_path, paths):
    _, _, stats = _load_gefen_files_unmerged(paths, YEAR)
    out, _sources, err = _split_combined_gefen_files(paths, stats, YEAR, tmp_path / "out")
    return out, err


def _data_rows(path):
    ws = openpyxl.load_workbook(str(path))["דיווח ביצוע"]
    return [list(r) for r in ws.iter_rows(min_row=2, values_only=True)]


@pytest.mark.parametrize("single", ["tikkon", "beinayim"])
def test_combined_plus_single_becomes_one_file_per_division(tmp_path, single):
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK + TIKKON_BLOCK)
    single_rows = TIKKON_BLOCK if single == "tikkon" else BEINAYIM_BLOCK
    single_file = _write(tmp_path / "single.xlsx", single_rows)

    out, err = _split(tmp_path, [combined, single_file])

    assert err is None
    assert len(out) == 2
    by_div = {}
    for p in out:
        df, _ = load_gefen(str(p))
        by_div[_detect_gefen_division(df, YEAR)] = (p, df)
    assert set(by_div) == {"tikkon", "beinayim"}
    # Each division got its own block (rows repeated across the two files kept once),
    # placeholder rows included.
    for div, block in (("tikkon", TIKKON_BLOCK), ("beinayim", BEINAYIM_BLOCK)):
        path, _ = by_div[div]
        assert _data_rows(path) == block
    assert by_div["tikkon"][0].name == "חטיבה עליונה - combined.xlsx"
    assert by_div["beinayim"][0].name == "חטיבת ביניים - combined.xlsx"


def test_real_row_between_blocks_with_no_division_code_stops(tmp_path):
    between = _row("177", "9999", 50)  # has an invoice, code of neither division, between blocks
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK[:3] + [between] + TIKKON_BLOCK)
    single_file = _write(tmp_path / "single.xlsx", TIKKON_BLOCK)

    out, err = _split(tmp_path, [combined, single_file])

    assert out is None
    assert "combined.xlsx" in err and "177" in err


def test_real_row_inside_a_block_goes_with_its_block(tmp_path):
    inside = _row("177", "9999", 50)
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK[:2] + [inside] + BEINAYIM_BLOCK[2:3] + TIKKON_BLOCK)
    single_file = _write(tmp_path / "single.xlsx", TIKKON_BLOCK)

    out, err = _split(tmp_path, [combined, single_file])

    assert err is None
    beinayim = next(p for p in out if p.name.startswith("חטיבת ביניים"))
    df, _ = load_gefen(str(beinayim))
    assert 9999 in set(df["מספר חשבונית"].astype(int))


def test_lone_combined_file_is_split(tmp_path):
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK + TIKKON_BLOCK)

    out, err = _split(tmp_path, [combined])

    assert err is None
    assert [_data_rows(p) for p in out] == [TIKKON_BLOCK, BEINAYIM_BLOCK]


def test_identical_rows_within_one_file_are_kept(tmp_path):
    # Two identical lines inside one file stay two (like loading the file on its own);
    # the same line in two files is kept once.
    twice = [_row("104", "2001", 300), _row("104", "2001", 300), _row("105", "2002", 400)]
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK + twice)
    single_file = _write(tmp_path / "single.xlsx", twice)

    out, err = _split(tmp_path, [combined, single_file])

    assert err is None
    assert _data_rows(out[0]) == twice


def test_same_invoice_downloaded_twice_with_a_newer_status_is_counted_once(tmp_path):
    # Like _merge_gefen_dfs: one row per ichud across files, the first file's version wins.
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK + TIKKON_BLOCK)
    newer = [list(r) for r in TIKKON_BLOCK]
    newer[0][12] = "נדחה: חסר מסמך"
    single_file = _write(tmp_path / "single.xlsx", newer)

    out, err = _split(tmp_path, [combined, single_file])

    assert err is None
    assert _data_rows(out[0]) == TIKKON_BLOCK
    df, _ = load_gefen(str(out[0]))
    assert len(df) == 2


def test_a_file_with_another_column_order_is_aligned_by_name(tmp_path):
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK + TIKKON_BLOCK)
    order = list(reversed(range(len(HEADER))))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "דיווח ביצוע"
    ws.append([HEADER[i] for i in order])
    extra = _row("106", "3001", 500)
    for r in TIKKON_BLOCK + [extra]:
        ws.append([r[i] for i in order])
    single_file = tmp_path / "single.xlsx"
    wb.save(str(single_file))

    out, err = _split(tmp_path, [combined, single_file])

    assert err is None
    assert _data_rows(out[0]) == TIKKON_BLOCK + [extra]


def test_a_line_without_an_amount_between_the_blocks_does_not_stop(tmp_path):
    # load_gefen drops a row missing supplier/invoice/amount, so it decides nothing.
    no_amount = _row("177", "9999", None)
    combined = _write(tmp_path / "combined.xlsx", BEINAYIM_BLOCK[:3] + [no_amount] + TIKKON_BLOCK)

    out, err = _split(tmp_path, [combined])

    assert err is None and len(out) == 2


def test_a_doubled_export_is_kept_once(tmp_path):
    combined = _write(tmp_path / "combined.xlsx", (BEINAYIM_BLOCK + TIKKON_BLOCK) * 2)

    out, err = _split(tmp_path, [combined])

    assert err is None
    assert [_data_rows(p) for p in out] == [TIKKON_BLOCK, BEINAYIM_BLOCK]


SEPARATE = [
    {"id": "acc-b", "division_type": "beinayim", "covers": ["chativa"]},
    {"id": "acc-t", "division_type": "tikkon", "covers": ["elyona"]},
]
COMBINED_ACCOUNT = [{"id": "acc-c", "division_type": "combined", "covers": ["chativa", "elyona"]}]


def _df(codes):
    return pd.DataFrame({"report_code": codes})


def test_split_only_for_a_really_combined_file_with_separate_accounts():
    both = _df([68, 104])
    stats = [{"division": "both"}, {"division": "tikkon"}]
    dfs = [both, _df([104])]
    assert _needs_combined_gefen_split(dfs, stats, SEPARATE, "acc-t", YEAR)
    # Alone too, and from either tab, or with no tab known.
    assert _needs_combined_gefen_split([both], [{"division": "both"}], SEPARATE, "acc-b", YEAR)
    assert _needs_combined_gefen_split([both], [{"division": "both"}], SEPARATE, None, YEAR)
    # One combined account holds both divisions — stays one check (merged as before).
    assert not _needs_combined_gefen_split(dfs, stats, COMBINED_ACCOUNT, "acc-c", YEAR)
    # A clean pair keeps its existing path.
    assert not _needs_combined_gefen_split(
        [_df([104]), _df([68])], [{"division": "tikkon"}, {"division": "beinayim"}], SEPARATE, "acc-t", YEAR,
    )
    # "both" only because no code belongs to a division (e.g. codes of neither list) — not split.
    assert not _needs_combined_gefen_split([_df([177])], [{"division": "both"}], SEPARATE, "acc-t", YEAR)
