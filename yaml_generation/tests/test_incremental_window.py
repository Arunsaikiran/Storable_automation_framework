"""F2 option A: an incremental window starts where the last passed window ended, so a change between two syncs is compared."""
import pandas as pd
from openpyxl import Workbook

from utils.utility import get_dates, update_control_table

HEADERS = ["Target Table Name", "layer", "target_database", "target_schema", "target_incremental_column",
           "fivetran_sync_mode", "dev_data_validation_last_run_date", "dev_data_validation_last_window_end"]


def _workbook(tmp_path, window_end):
    path = tmp_path / "bronze_postgres_edge_master.xlsx"
    wb = Workbook()
    wb.active.title = "Sheet1"
    wb.active.append(HEADERS)
    wb.active.append(["units", "bronze_postgres_edge", "{env}_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC", "updated_at", "history",
                      "2026-12-14 12:00:00.000", window_end])
    wb.save(path)
    return str(path)


class Target:
    """Fivetran synced at 15:30 the rows updated 12:10 to 15:00. A change at 11:40 was missed."""

    def execute_query(self, sql):
        if "MAX_UPDATED" in sql:
            return pd.DataFrame({"MAX_UPDATED": [pd.Timestamp("2026-12-14 15:00")], "MIN_UPDATED": [pd.Timestamp("2026-12-14 12:10")]})
        return pd.DataFrame({"MAX_FIVETRAN_SYNCED": [pd.Timestamp("2026-12-14 15:30")]})


def test_the_window_starts_at_the_last_window_end_so_the_gap_is_compared(tmp_path):
    path = _workbook(tmp_path, "2026-12-14 11:00:00.000")
    end, start, synced = get_dates("data", "units", "bronze_postgres_edge", Target(), "units", path, "dev")
    assert (start, end, synced) == ("2026-12-14 11:00:00.000", "2026-12-14 15:00:00.000", "2026-12-14 15:30:00.000")


def test_without_a_last_window_end_the_window_starts_as_before(tmp_path):
    path = _workbook(tmp_path, None)
    end, start, _ = get_dates("data", "units", "bronze_postgres_edge", Target(), "units", path, "dev")
    assert (start, end) == ("2026-12-14 12:10:00.000", "2026-12-14 15:00:00.000")


def test_a_pass_stores_the_window_end_next_to_the_sync_date(tmp_path):
    path = _workbook(tmp_path, "2026-12-14 11:00:00.000")
    update_control_table(path, "UNITS", "bronze_postgres_edge", "data", "2026-12-14 15:30:00.000", "dev",
                         window_end="2026-12-14 15:00:00.000")
    row = pd.read_excel(path, sheet_name="Sheet1", dtype=str).iloc[0]
    assert row["dev_data_validation_last_run_date"] == "2026-12-14 15:30:00.000"
    assert row["dev_data_validation_last_window_end"] == "2026-12-14 15:00:00.000"


def _run_incremental(tmp_path, monkeypatch, window_end):
    """Source: unit 100 changed at 11:40 (missed by Fivetran) and unit 101 at 12:10 (synced). The window is cut from the SQL."""
    import re
    import yaml
    from utils import utility
    from utils.utility import data_context
    from validators import data_validation as dv

    source = [("100", "2026-12-14 11:40:00"), ("101", "2026-12-14 12:10:00")]
    target = [("100", "2026-12-14 08:00:00"), ("101", "2026-12-14 12:10:00")]

    class Side:
        def __init__(self, rows):
            self.rows = rows

        def execute_query(self, sql):
            if "MAX_UPDATED" in sql or "MAX_FIVETRAN_SYNCED" in sql:
                return Target().execute_query(sql)
            start, end = re.findall(r"'([0-9-]+ [0-9:.]+)'", sql)[:2]
            rows = [r for r in self.rows if pd.Timestamp(start) <= pd.Timestamp(r[1]) <= pd.Timestamp(end)]
            return pd.DataFrame(rows, columns=["id", "updated_at"])

    monkeypatch.setattr(utility, "check_freshness", lambda *a: ("Pass", "0.5", 2))
    monkeypatch.setattr(dv, "get_database", lambda db_type, *a: Side(source if db_type == "postgres" else target))
    query = "select id, updated_at from units where updated_at >= :start_time and updated_at <= :end_time"
    config = tmp_path / "units.yaml"
    config.write_text(yaml.safe_dump({"tables": {"units": {"validations": {"data": {
        "source": "postgres", "target": "snowflake", "sourcequery": query, "targetquery": query,
        "source_table_name": "units", "target_table_name": "units", "sourcecolumn": "id", "targetcolumn": "id"}}}}}))
    out = tmp_path / "out"
    out.mkdir()
    path = _workbook(tmp_path, window_end)
    ctx = data_context()(run_id="r1", run_at="now", validation_dirs=["data_validation"], layer_type=["bronze_postgres_edge"],
                         outputpaths={"data_validation": str(out)}, configpaths={"data_validation": [str(config)]},
                         BASE_DIR=str(tmp_path), environment="dev", tables=["all"], run_type="incremental",
                         masterfilepath={"bronze_postgres_edge": path})
    failures, _ = dv.validate_data(ctx)
    return failures, pd.read_excel(out / "data_result_summary.xlsx").iloc[0]


def test_today_the_missed_change_before_the_window_passes(tmp_path, monkeypatch):
    failures, row = _run_incremental(tmp_path, monkeypatch, None)
    assert failures == 0 and row["status"] == "PASS"


def test_with_touching_windows_the_missed_change_fails(tmp_path, monkeypatch):
    failures, row = _run_incremental(tmp_path, monkeypatch, "2026-12-14 11:00:00.000")
    assert failures == 1 and row["status"] == "FAIL" and row["missing_in_target"] == 1
