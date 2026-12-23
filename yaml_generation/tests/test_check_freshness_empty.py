import pandas as pd
import pytest
from utils.exceptions import NoNewDataError
from utils.utility import check_freshness

HEADERS = ["Target Table Name", "source_schema", "source_database", "target_schema", "target_database",
           "source_incremental_column", "target_incremental_column"]


class _Conn:
    def __init__(self, column, value):
        self.df = pd.DataFrame({column: [value]})

    def execute_query(self, query):
        return self.df


def _run(tmp_path, source_value, target_value):
    path = tmp_path / "master.xlsx"
    pd.DataFrame([["t1", "dbo", "src", "sch", "tgt", "dUpdated", "dUpdated"]], columns=HEADERS).to_excel(path, index=False)
    return check_freshness(_Conn("max_date", source_value), _Conn("MAX_DATE", target_value),
                           "t1", "t1", str(path), "bronze_mssql_sitelink", "stg")


def test_empty_on_both_sides_is_no_data_not_a_crash(tmp_path):
    with pytest.raises(NoNewDataError, match="empty on both sides"):
        _run(tmp_path, None, None)


def test_empty_on_one_side_fails_freshness(tmp_path):
    assert _run(tmp_path, pd.Timestamp("2026-12-19 00:23"), None)[:2] == ("Fail", "no target date")


def test_an_expression_window_column_is_written_as_it_is():
    from yaml_generation.db_rules import RULES
    from yaml_generation.yaml_builder import incremental_window
    assert incremental_window([], "COALESCE(dUpdated, dCreated)", RULES["mssql"], RULES["snowflake"],
                              "COALESCE(DUPDATED, DCREATED)") == (
        "COALESCE(dUpdated, dCreated) >= :start_time AND COALESCE(dUpdated, dCreated) <= :end_time",
        "COALESCE(DUPDATED, DCREATED) >= :start_time AND COALESCE(DUPDATED, DCREATED) <= :end_time", [])


def test_dates_on_both_sides_still_compared(tmp_path):
    assert _run(tmp_path, pd.Timestamp("2026-12-19 01:00"), pd.Timestamp("2026-12-19 00:00"))[:2] == ("Pass", "1.00")
