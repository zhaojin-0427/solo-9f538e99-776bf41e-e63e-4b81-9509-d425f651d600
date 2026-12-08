import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "SECRET_KEY": "test",
        }
    )
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def two_tube_form(page_base="T1", t2_freq="510", tol="1.5"):
    """T1 400mm/500Hz/20mm, T2 400mm/510Hz/20mm, voices 1.0 and 1.02."""
    form = {
        "tube_code0": "T1", "tube_len0": "400", "tube_freq0": "500", "tube_cut0": "20",
        "tube_code1": "T2", "tube_len1": "400", "tube_freq1": t2_freq, "tube_cut1": "20",
        "voice_pos0": "S1", "voice_ratio0": "1.0", "voice_tol0": tol,
        "voice_pos1": "S2", "voice_ratio1": "1.02", "voice_tol1": tol,
        "base_tube": page_base,
        "voice_lock0": "none", "voice_lock1": "none",
    }
    return form


def post_solve(client, page, form):
    return client.post(f"/bench/{page}/solve", data=form, follow_redirects=False)


def test_solve_persists_and_shows_plan(client):
    r = post_solve(client, "A", two_tube_form())
    assert r.status_code == 303
    page = client.get("/bench/A").get_data(as_text=True)
    assert "当前建议" in page
    assert "截管方案" in page
    assert "S2" in page


def test_two_pages_hold_independent_tubes(client):
    post_solve(client, "A", two_tube_form(t2_freq="510"))
    form_b = two_tube_form(t2_freq="480")
    form_b["tube_code0"] = "U1"
    form_b["tube_code1"] = "U2"
    form_b["voice_pos0"] = "R1"
    form_b["voice_pos1"] = "R2"
    form_b["base_tube"] = "U1"
    post_solve(client, "B", form_b)
    a = client.get("/api/pages/A").get_json()["data"]
    b = client.get("/api/pages/B").get_json()["data"]
    assert [t["code"] for t in a["tubes"]] == ["T1", "T2"]
    assert [t["code"] for t in b["tubes"]] == ["U1", "U2"]
    assert a["latest"] and b["latest"]


def test_lock_action_requires_matching_measurement(client):
    # Lock T2 to S2 using the measured length/freq submitted with the form.
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    r = client.post("/bench/A/action", data=form, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert data["locks"]["S2"]["locked_len"] == 400.0
    assert data["locks"]["S2"]["locked_freq"] == 510.0

    # Solve now: the lock pins T2 to S2 and it may not be cut.
    r = post_solve(client, "A", form)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True
    s2 = next(a for a in data["latest"]["payload"]["assignments"] if a["position"] == "S2")
    assert s2["tube_code"] == "T2"
    assert s2["cut_mm"] == 0


def test_lock_same_voice_twice_rejected(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["voice_lock1"] = "T1"  # same voice, second tube
    r = client.post("/bench/A/action", data=form)
    assert r.status_code == 409
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"]["S2"]["tube_code"] == "T2"


def test_lock_same_tube_to_other_voice_rejected(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["voice_lock0"] = "T2"  # same tube, other voice
    form["action"] = "lock:0"
    r = client.post("/bench/A/action", data=form)
    assert r.status_code == 409


def test_unlock_then_replan(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["action"] = "unlock:1"
    r = client.post("/bench/A/action", data=form, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"] == {}


def test_stale_lock_keeps_data_and_withdraws_advice(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    post_solve(client, "A", form)

    # Craftsman re-measures T2 afterwards: lock still says 400/510.
    form2 = two_tube_form(t2_freq="512")
    post_solve(client, "A", form2)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert "不一致" in data["latest"]["message"]
    # measurements and lock both survived
    assert data["tubes"][1]["freq_hz"] == 512.0
    assert data["locks"]["S2"]["tube_code"] == "T2"
    html = client.get("/bench/A").get_data(as_text=True)
    assert "已撤下原截管建议" in html
    assert "截管方案" not in html


def test_removing_locked_tube_keeps_lock_and_withdraws_advice(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    post_solve(client, "A", form)

    # Now submit only T1; the lock's tube vanished from the latest tube list.
    form2 = two_tube_form()
    form2["tube_code1"] = ""
    form2["tube_len1"] = ""
    form2["tube_freq1"] = ""
    form2["tube_cut1"] = ""
    form2["voice_ratio1"] = ""
    form2["voice_tol1"] = ""
    form2["voice_pos1"] = ""
    post_solve(client, "A", form2)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert len(data["tubes"]) == 1


def test_infeasible_solve_clears_assignments_but_keeps_data(client):
    post_solve(client, "A", two_tube_form())
    ok_data = client.get("/api/pages/A").get_json()["data"]
    assert ok_data["latest"]["ok"] is True
    # Make S2 unattainable: target 500*2.0, only 20 mm cut allowed.
    form = two_tube_form()
    form["voice_ratio1"] = "2.0"
    post_solve(client, "A", form)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert len(data["tubes"]) == 2
    assert data["tubes"][0]["freq_hz"] == 500.0
    assert data["tubes"][1]["freq_hz"] == 510.0


def test_base_change_replans(client):
    form = two_tube_form()

    # Make T2 a plausible base: give it its own plausible voice ratios.
    # Base T1 -> targets 500 / 550.  Base T2 -> targets 510 / 561.
    form["tube_len0"] = "400"; form["tube_freq0"] = "500"; form["tube_cut0"] = "30"
    form["tube_len1"] = "420"; form["tube_freq1"] = "470"; form["tube_cut1"] = "40"
    form["voice_ratio1"] = "1.1"; form["voice_tol1"] = "1.5"
    post_solve(client, "A", {**form, "base_tube": "T1"})
    data_a = client.get("/api/pages/A").get_json()["data"]
    assert data_a["base_tube"] == "T1"
    assert data_a["latest"]["ok"]

    post_solve(client, "A", {**form, "base_tube": "T2"})
    data_b = client.get("/api/pages/A").get_json()["data"]
    assert data_b["base_tube"] == "T2"
    assert data_b["latest"]["ok"]
    assert data_b["latest"]["payload"]["assignments"] != data_a["latest"]["payload"]["assignments"]
    # The base tube is recognised as the uncut, ratio-1 assignment.
    base_row = next(
        a for a in data_b["latest"]["payload"]["assignments"]
        if a["tube_code"] == "T2"
    )
    assert base_row["cut_mm"] == 0 and base_row["voice_ratio"] == 1.0


def test_preview_does_not_persist(client):
    post_solve(client, "A", two_tube_form())
    form = two_tube_form()
    form["voice_ratio1"] = "1.05"
    r = client.post("/bench/A/preview", data=form)
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is True
    # stored state untouched
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["voices"][1]["ratio"] == 1.02


def test_reset_wipes_only_that_page(client):
    post_solve(client, "A", two_tube_form())
    form_b = two_tube_form()
    form_b["tube_code0"] = "U1"; form_b["tube_code1"] = "U2"
    form_b["base_tube"] = "U1"
    post_solve(client, "B", form_b)
    client.post("/bench/A/reset")
    a = client.get("/api/pages/A").get_json()["data"]
    b = client.get("/api/pages/B").get_json()["data"]
    assert a["tubes"] == [] and a["latest"] is None and a["locks"] == {}
    assert [t["code"] for t in b["tubes"]] == ["U1", "U2"]


def test_suggestions_page_lists_both(client):
    post_solve(client, "A", two_tube_form())
    html = client.get("/suggestions").get_data(as_text=True)
    assert "页 A" in html and "页 B" in html
    assert "尚无建议" in html  # page B has nothing yet


def test_more_than_eight_tubes_rejected(client):
    form = {}
    for i in range(9):
        form[f"tube_code{i}"] = f"T{i}"
        form[f"tube_len{i}"] = "400"
        form[f"tube_freq{i}"] = "500"
        form[f"tube_cut{i}"] = "10"
        form[f"voice_pos{i}"] = f"S{i}"
        form[f"voice_ratio{i}"] = "1.0" if i == 0 else "1.1"
        form[f"voice_tol{i}"] = "1.0"
    form["base_tube"] = "T0"
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400
    assert "1 至 8 根" in r.get_data(as_text=True)


def test_solve_requires_equal_voice_count(client):
    form = two_tube_form()
    form["voice_ratio1"] = ""
    form["voice_tol1"] = ""
    form["voice_pos1"] = ""
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400


def browser_form(rows, base=None, action=None):
    """Build a form exactly like the rendered 8-row browser form.

    Every one of the 8 slots is submitted (unused slots as empty strings),
    matching what a real browser sends; ``rows`` fills the first entries.
    ``base=None`` omits the field entirely (legacy API call); a string sends
    that selection (``""`` = explicit empty selection).
    """
    form = {}
    for i in range(8):
        r = rows[i] if i < len(rows) else {}
        form[f"tube_code{i}"] = r.get("code", "")
        form[f"tube_len{i}"] = r.get("len", "")
        form[f"tube_freq{i}"] = r.get("freq", "")
        form[f"tube_cut{i}"] = r.get("cut", "")
        form[f"voice_pos{i}"] = r.get("pos", "")
        form[f"voice_ratio{i}"] = r.get("ratio", "")
        form[f"voice_tol{i}"] = r.get("tol", "")
        form[f"voice_lock{i}"] = r.get("lock", "none")
    if base is not None:
        form["base_tube"] = base
    if action is not None:
        form["action"] = action
    return form


def entered_two_rows():
    """The two-tube working entry a craftsman types on a fresh bench."""
    return [
        {"code": "T1", "len": "400", "freq": "500", "cut": "20",
         "pos": "S1", "ratio": "1.0", "tol": "1.5"},
        {"code": "T2", "len": "400", "freq": "510", "cut": "20",
         "pos": "S2", "ratio": "1.02", "tol": "1.5"},
    ]


def base_select_options(html):
    """Return [(value, data_row, selected, label)] for the base selector."""
    import re

    m = re.search(r'<select[^>]*id="base-tube"[^>]*>(.*?)</select>', html, re.S)
    assert m, "base select not found"
    opts = []
    for om in re.finditer(r"<option([^>]*)>(.*?)</option>", m.group(1), re.S):
        attrs, label = om.group(1), om.group(2).strip()
        value = re.search(r'value="([^"]*)"', attrs)
        row = re.search(r'data-row="(\d+)"', attrs)
        opts.append(
            (
                value.group(1) if value else None,
                int(row.group(1)) if row else None,
                "selected" in attrs,
                re.sub(r"\s+", " ", label),
            )
        )
    return opts


def test_preview_without_any_rows_returns_json_error(client):
    r = client.post("/bench/A/preview", data={"base_tube": "T1"})
    assert r.status_code == 400
    assert "1 至 8 根" in r.get_json()["error"]


def test_fresh_bench_renders_empty_row_cells_and_placeholder_base(client):
    html = client.get("/bench/A").get_data(as_text=True)
    # Unused code/position cells are empty values with suggested placeholders,
    # so a browser submits them as blank rows that the server skips.
    assert 'name="tube_code0" value=""' in html
    assert 'placeholder="T1"' in html
    assert 'name="voice_pos0" value=""' in html
    options = base_select_options(html)
    assert options == [("", None, True, "— 请从本次录入的管中选择 —")]


def test_preview_from_unsaved_form_uses_typed_base_and_writes_nothing(client):
    # The headline fix: empty bench, tubes typed but never saved, base chosen
    # from this entry -> 试算 returns a plan instead of "本页尚无实测数据".
    form = browser_form(entered_two_rows(), base="T1")
    r = client.post("/bench/A/preview", data=form)
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["ok"] is True
    assert body["base_tube"] == "T1"
    assert body["total_cut"] == 0  # T2 target 510 is within ±1.5 of 510
    by_pos = {a["position"]: a for a in body["assignments"]}
    assert by_pos["S1"]["tube_code"] == "T1" and by_pos["S1"]["cut_mm"] == 0
    assert by_pos["S2"]["tube_code"] == "T2" and by_pos["S2"]["cut_mm"] == 0
    # Nothing was persisted: the ledger is still the empty bench.
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["tubes"] == [] and data["voices"] == [] and data["latest"] is None


def test_preview_allows_choosing_second_typed_tube_as_base(client):
    form = browser_form(entered_two_rows(), base="T2")
    r = client.post("/bench/A/preview", data=form)
    body = r.get_json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["base_tube"] == "T2"
    base_row = next(a for a in body["assignments"] if a["tube_code"] == "T2")
    assert base_row["voice_ratio"] == 1.0 and base_row["cut_mm"] == 0


def test_legacy_submission_without_base_field_defaults_to_first_tube(client):
    # Old callers that omit base_tube keep the original "first tube" rule,
    # both for solve and preview.
    form = browser_form(entered_two_rows())  # base=None -> field omitted
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["base_tube"] == "T1"

    form_b = browser_form(entered_two_rows())
    r = client.post("/bench/A/preview", data=form_b)
    assert r.status_code == 200 and r.get_json()["base_tube"] == "T1"


def test_rename_base_tube_and_reselect_new_code_replans(client):
    client.post("/bench/A/solve", data=browser_form(entered_two_rows(), base="T1"))
    # Craftsman renames the selected base row T1 -> T9 and the picker follows
    # the row (browser submits the new code as base_tube).
    rows = entered_two_rows()
    rows[0]["code"] = "T9"
    r = client.post("/bench/A/solve", data=browser_form(rows, base="T9"))
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert [t["code"] for t in data["tubes"]] == ["T9", "T2"]
    assert data["base_tube"] == "T9"
    assert data["latest"]["ok"] is True
    base_row = next(
        a for a in data["latest"]["payload"]["assignments"] if a["tube_code"] == "T9"
    )
    assert base_row["voice_ratio"] == 1.0 and base_row["cut_mm"] == 0


def test_rename_with_validation_error_echoes_current_base_options(client):
    client.post("/bench/A/solve", data=browser_form(entered_two_rows(), base="T1"))
    rows = entered_two_rows()
    rows[0]["code"] = "T9"
    rows[1]["freq"] = "abc"  # bad number -> 400 echo
    r = client.post("/bench/A/solve", data=browser_form(rows, base="T9"))
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert 'value="abc"' in html and "需为数字" in html
    options = base_select_options(html)
    values = [o[0] for o in options]
    assert values[0] == ""  # placeholder
    assert "T9" in values and "T2" in values
    # The renamed selection is preserved (row 0 option selected).
    t9 = next(o for o in options if o[0] == "T9")
    assert t9[1] == 0 and t9[2] is True
    # The ledger was not touched by the failed validation.
    data = client.get("/api/pages/A").get_json()["data"]
    assert [t["code"] for t in data["tubes"]] == ["T1", "T2"]


def test_stale_base_after_rename_bounces_with_current_options(client):
    client.post("/bench/A/solve", data=browser_form(entered_two_rows(), base="T1"))
    rows = entered_two_rows()
    rows[0]["code"] = "T9"
    # The selector still carries the old code (e.g. JS disabled or a crafted
    # submit): the server must ask for a re-select and echo the new choices.
    r = client.post("/bench/A/solve", data=browser_form(rows, base="T1"))
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert "请重新选择基准管" in html
    options = base_select_options(html)
    values = [o[0] for o in options]
    assert "T9" in values and "T2" in values and "T1" not in values
    assert 'name="tube_code0" value="T9"' in html
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["base_tube"] == "T1"  # old ledger intact


def test_delete_selected_base_requires_reselect(client):
    client.post("/bench/A/solve", data=browser_form(entered_two_rows(), base="T1"))

    # Case A: the base row was cleared in the page and the picker dropped to
    # the explicit empty placeholder (what the synced UI submits).
    rows = [
        {},  # slot 0 (T1, the selected base) deleted
        {"code": "T2", "len": "400", "freq": "510", "cut": "20",
         "pos": "S1", "ratio": "1.0", "tol": "1.5"},
    ]
    r = client.post("/bench/A/solve", data=browser_form(rows, base=""))
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert "请重新选择基准管" in html
    options = base_select_options(html)
    assert [o[0] for o in options] == ["", "T2"]
    assert 'name="tube_code1" value="T2"' in html  # the kept entry is echoed
    data = client.get("/api/pages/A").get_json()["data"]
    assert [t["code"] for t in data["tubes"]] == ["T1", "T2"]

    # Case B: a stale old code is submitted after deletion -> same gate.
    r = client.post("/bench/A/solve", data=browser_form(rows, base="T1"))
    assert r.status_code == 400
    assert "请重新选择基准管" in r.get_data(as_text=True)

    # Once the craftsman re-selects T2 and fixes the voice layout, solve works.
    rows_ok = [
        {},
        {"code": "T2", "len": "400", "freq": "510", "cut": "20",
         "pos": "S1", "ratio": "1.0", "tol": "1.5"},
    ]
    r = client.post("/bench/A/solve", data=browser_form(rows_ok, base="T2"))
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert [t["code"] for t in data["tubes"]] == ["T2"]
    assert data["base_tube"] == "T2" and data["latest"]["ok"] is True


def test_preview_honors_stored_locks_but_does_not_write(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    r = client.post("/bench/A/action", data=form)
    assert r.status_code == 303
    before = client.get("/api/pages/A").get_json()["data"]
    assert before["locks"]["S2"]["tube_code"] == "T2"
    runs_before = len(before["latest"]["payload"]["assignments"]) if before["latest"] else 0

    # Trial from the current form: the stored lock pins T2 to S2 frozen.
    preview_form = browser_form(entered_two_rows(), base="T1")
    r = client.post("/bench/A/preview", data=preview_form)
    body = r.get_json()
    assert r.status_code == 200 and body["ok"] is True
    s2 = next(a for a in body["assignments"] if a["position"] == "S2")
    assert s2["tube_code"] == "T2" and s2["cut_mm"] == 0 and s2["locked"] is True

    after = client.get("/api/pages/A").get_json()["data"]
    assert after["locks"] == before["locks"]
    # Preview archives nothing: the latest run stays the lock-action-era state
    # (locking saves measurements but does not create a run).
    assert after["latest"] is None or len(after["latest"]["payload"]["assignments"]) == runs_before


def test_locked_row_keeps_lock_value_in_form(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    html = client.get("/bench/A").get_data(as_text=True)
    assert 'type="hidden" name="voice_lock1" value="T2"' in html
    # the disabled select that used to drop the value is gone
    assert '<select name="voice_lock1"' not in html


def test_validation_error_echoes_typed_values(client):
    form = two_tube_form()
    form["tube_freq1"] = "abc"  # bad number
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert 'value="abc"' in html
    assert "需为数字" in html
