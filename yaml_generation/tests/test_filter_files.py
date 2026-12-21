"""Unit tests for filter_files.py: the statement reader, the workbook reader (read: each table's location) and filters()."""

import logging

import pytest
from openpyxl import Workbook

from yaml_generation import filter_files as ff

ARGS = ("postgres", "public", "DEV_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC")


def _workbook(path, sheets):
    """sheets = {sheet_name: [header_row, data_row, ...]}"""
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        ws = book.create_sheet(name)
        for row in rows:
            ws.append(row)
    book.save(path)
    return path


# --- the statement reader --------------------------------------------------------------------------------------

def test_join_becomes_a_sub_select_on_the_foreign_key():
    src, tgt = ff.convert(
        "select count(*) from  general_ledger_line_items  j\njoin  facilities f on j.facility_id=f.id \n"
        "where f.company_id in (137,9088,501) and j.created_at >=  '2024-08-01';", *ARGS)
    assert src == ("created_at >= '2024-08-01' AND facility_id IN "
                   '(SELECT id FROM "public"."facilities" WHERE company_id in (137,9088,501))')
    assert tgt == ("created_at >= '2024-08-01' AND facility_id IN "
                   '(SELECT id FROM DEV_EDGE_BRONZE."STOREDGE_FMS_PUBLIC"."FACILITIES" '
                   "WHERE company_id in (137,9088,501) AND _FIVETRAN_ACTIVE = TRUE)")


def test_join_written_with_the_id_on_the_left_is_read_the_same():
    src, _ = ff.convert("select count(*) from events j join facilities f on f.id = j.facility_id where f.company_id = 1", *ARGS)
    assert src == 'facility_id IN (SELECT id FROM "public"."facilities" WHERE company_id = 1)'


def test_chained_joins_nest_one_sub_select_inside_the_other():
    src, _ = ff.convert(
        "select count(*) from phone_numbers  j join  tenants  t on j.owner_id=t.id join  facilities  f on t.facility_id=f.id "
        "where  j.owner_type in ( 'Tenant') and f.company_id in (137,9088,501)", *ARGS)
    assert src == ("owner_type in ( 'Tenant') AND owner_id IN (SELECT id FROM \"public\".\"tenants\" WHERE "
                   'facility_id IN (SELECT id FROM "public"."facilities" WHERE company_id in (137,9088,501)))')


def test_join_with_no_condition_on_the_joined_table_keeps_rows_with_a_parent():
    src, _ = ff.convert("select count(*) from discount_plan_ledger_instances_line_items j join discount_plan_ledger_instances ss "
                        "on j.discount_plan_ledger_instance_id=ss.id where created_at >=  '2026-08-01';", *ARGS)
    assert src == ("created_at >= '2026-08-01' AND discount_plan_ledger_instance_id IN "
                   '(SELECT id FROM "public"."discount_plan_ledger_instances")')


def test_a_plain_condition_on_one_table_and_no_filter_at_all():
    assert ff.convert("select count(*) from account_balance_items \nwhere   created_at >=  '2026-08-01';", *ARGS)[0] \
        == "created_at >= '2026-08-01'"
    assert ff.convert("select count(*) from invoiceable_items", *ARGS) == (None, None)


def test_quoted_text_is_read_as_text_not_as_sql():
    src, _ = ff.convert("select count(*) from events where status = 'x or y.z'", *ARGS)
    assert src == "status = 'x or y.z'"


@pytest.mark.parametrize("bad", [
    "select count(*) from transactions j join facilities f on j.facility_id=f.id where f.company_id in (137) "
    "and j.created_at >=  2025-08-01';",                                              # unbalanced quote (a typo)
    "select count(*) from events j join facilities f on j.facility_id=f.id where f.company_id = 1 or j.created_at > '2025-01-01'",
    "select count(*) from events j left join facilities f on j.facility_id=f.id where f.company_id = 1",
    "select count(*) from events j join facilities f on j.facility_id=f.id where j.created_at > f.created_at",
    "select count(*) from events j join facilities f on j.facility_id=j.id where f.company_id = 1",
    "select count(*) from events where status between 'a' and 'b'",
    "select count(*) from events where id in (select id from other)",
    "select count(*) from events e join events e on e.id=e.id",
    "delete from events where created_at > '2025-01-01'",
])
def test_statements_outside_the_reader_are_refused(bad):
    with pytest.raises(ff.Refused):
        ff.convert(bad, *ARGS)


def test_a_comment_marker_is_read_through_and_check_filter_refuses_it():
    src, _ = ff.convert("select count(*) from events j where j.created_at > '2025-01-01' -- note", *ARGS)
    with pytest.raises(ValueError, match="--"):
        ff.check_filter(src, "x")


def test_a_workbook_cell_gets_the_count_prefix_and_a_select_is_kept():
    assert ff._count_statement("events j\nwhere j.x = 1", "events") == "select count(*) from events j where j.x = 1"
    assert ff._count_statement("select count(*) from events", "events") == "select count(*) from events"


def test_a_cell_with_only_conditions_is_about_the_rows_table():
    assert ff._count_statement("created_at >= '2026-08-01'", "account_balance_items") \
        == "select count(*) from account_balance_items where created_at >= '2026-08-01'"
    assert ff.convert(ff._count_statement("created_at >= '2026-08-01'", "account_balance_items"), *ARGS) \
        == ("created_at >= '2026-08-01'", "created_at >= '2026-08-01'")


# --- the workbook reader: read() gives each table's location and filter cell ------------------------------------------

LOG = logging.getLogger("t")
EDGE = ["Edge", "fms", "public", "Snowflake", "{env}_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC"]
SITELINK = ["SiteLink", "DevT5000", "dbo", "Snowflake", "{env}_SITELINK_BRONZE", "SITELINK"]
HEADER = ["Target Table Name", "Incremental Source Filter", "Incremental Target Filter", "Historical Source Filter",
          "Historical Target Filter", *ff.LOCATION_HEADERS]


def _rows(*rows, location=EDGE, header=HEADER):
    """A sheet: the standard header, then [table, incremental, historical] padded, each filter cell written on both
    sides (source and target), then the location columns."""
    padded = [list(row) + [None] * (3 - len(row)) for row in rows]
    return [header] + [[table, inc, inc, hist, hist, *location] for table, inc, hist in padded]


def _filters(folder, run_type, source_type="postgres"):
    return ff.filters(ff.read(source_type, run_type, folder=folder, log=LOG), log=LOG)


def test_read_gives_each_table_its_location_from_the_row(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"filters": _rows(["units"])})
    row = ff.read("postgres", "historical", folder=tmp_path, log=LOG)["units"]
    assert row.location == ff.Location("Edge", "postgres", "fms", "public", "{env}_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC")
    assert row.source_statement == row.target_statement == "" and row.label == "bronze_postgres_edge_master.xlsx row 2 (units)"
    assert row.rule == ff.TableRule() and row.source_incremental_column == row.target_incremental_column == ""


def test_source_and_target_names_both_come_from_the_row(tmp_path):
    # CHANGE: YAML generation (24/11/2026). Source Table Name is optional; blank means the Target Table Name.
    header = ["Target Table Name", "Source Table Name", *ff.LOCATION_HEADERS]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx",
              {"filters": [header, ["STG_UNITS", "units", *EDGE], ["tenants", None, *EDGE]]})
    rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert set(rows) == {"units", "tenants"}
    assert rows["units"].target_table == "STG_UNITS" and rows["tenants"].target_table == "tenants"
    from yaml_generation.yaml_builder import TableSpec
    assert TableSpec("postgres", "public", "units", "X", "S", target_table_name="stg_units").target_table == "STG_UNITS"
    assert TableSpec("postgres", "public", "units", "X", "S").target_table == "UNITS"


def test_read_uses_the_first_sheet_with_the_columns_and_matches_headers_loosely(tmp_path):
    header = ["  TARGET TABLE NAME ", "Incremental Source Filter.", " INCREMENTAL TARGET FILTER ", "x", "y",
              *[f" {name.upper()} " for name in ff.LOCATION_HEADERS]]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {
        "notes": [["Target Table Name", "Something else"], ["other"]],          # no location columns: not this sheet
        "filters": _rows(["units", "created_at > '2025-01-01'"], [None], ["notes"], header=header),
    })
    rows = ff.read("postgres", "incremental", folder=tmp_path, log=LOG)
    assert list(rows) == ["units", "notes"], "a row with no table name is skipped"
    assert rows["units"].source_statement == rows["units"].target_statement == "created_at > '2025-01-01'"
    assert rows["notes"].label.endswith("row 4 (notes)"), "row numbers are the sheet's"


def test_a_workbook_without_the_location_columns_is_an_error_naming_the_file(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [["Target Table Name", "Incremental Source Filter"], ["units", None]]})
    with pytest.raises(ValueError, match="bronze_postgres_edge_master.xlsx has no sheet with the columns"):
        ff.read("postgres", "incremental", folder=tmp_path, log=LOG)


def test_the_layer_picks_its_workbook_and_no_other_file_is_read(tmp_path):
    """bronze_postgres_edge reads bronze_postgres_edge_master.xlsx only. A bad row in another file does not stop it."""
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units"])})
    _workbook(tmp_path / "bronze_mssql_sitelink_master.xlsx", {"s": _rows(["Accounts"], location=SITELINK)})
    _workbook(tmp_path / "notes.xlsx", {"s": _rows(["broken"], location=[None] * 6)})
    assert list(ff.read("postgres", "historical", folder=tmp_path, log=LOG)) == ["units"]
    assert list(ff.read("mssql", "historical", folder=tmp_path, log=LOG)) == ["Accounts"]


def test_a_layer_with_no_workbook_or_a_missing_file_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="athena has no master workbook"):
        ff.read("athena", "historical", folder=tmp_path, log=LOG)
    with pytest.raises(ValueError, match="for --layer_type bronze_mssql_sitelink is missing"):
        ff.read("mssql", "historical", folder=tmp_path, log=LOG)


def test_a_target_database_without_env_is_an_error(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx",
              {"s": _rows(["units"], location=["Edge", "fms", "public", "Snowflake", "DEV_EDGE_BRONZE", "X"])})
    with pytest.raises(ValueError, match=r"row 2 \(units\): target_database 'DEV_EDGE_BRONZE' has no \{env\}"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_table_names_are_matched_without_regard_to_case(tmp_path, caplog):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["Addresses"], ["ADDRESSES"])})
    with caplog.at_level(logging.WARNING):
        rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert list(rows) == ["Addresses"] and "row 3 (ADDRESSES): the table is listed twice" in caplog.text
    assert ff.spelled(["addresses", "nosuch"], rows) == ["Addresses", "nosuch"]


def test_a_workbook_without_the_run_types_filter_column_still_gives_the_locations(tmp_path, caplog):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [["Target Table Name", *ff.LOCATION_HEADERS], ["units", *EDGE]]})
    with caplog.at_level(logging.WARNING):
        rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert rows["units"].source_statement == rows["units"].target_statement == ""
    assert rows["units"].location.source_schema == "public"
    assert "has no 'historical source filter' column" in caplog.text
    assert "has no 'historical target filter' column" in caplog.text


@pytest.mark.parametrize("old", ["Historical Filter to apply.", "Incremental filters to apply", "incremental_column",
                                 "key_columns", "Exclude_Columns"])
def test_a_workbook_with_an_old_header_is_refused(tmp_path, old):
    """25/11/2026: a workbook still on the old layout is refused, so its filters are not dropped without a word."""
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [["Target Table Name", old, *ff.LOCATION_HEADERS],
                                                                     ["units", None, *EDGE]]})
    with pytest.raises(ValueError, match="has the old column"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


KEY_EXCLUDE_HEADER = ["Target Table Name", *ff.LOCATION_HEADERS, "Source_Incremental_Column", "target_incremental_column",
                      "Source_Key_Columns", "target_key_columns", "source_exclude_columns", "Target_Exclude_Columns"]


def test_key_columns_exclude_columns_and_both_incremental_columns_are_read_from_the_row(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [
        KEY_EXCLUDE_HEADER, ["units", *EDGE, "dUpdated", "UPDATED_AT", "Company_ID, site id", None, "Legacy Code,notes",
                             "_FIVETRAN_SYNCED"],
        ["lookup", *EDGE, None, None, None, "code", None, None],
        ["notes", *EDGE, None, None, None, None, None, None]]})
    rows = ff.read("postgres", "incremental", folder=tmp_path, log=LOG)
    assert rows["units"].rule == ff.TableRule(["company_id", "site_id"], {"legacy_code", "notes"}, {"_fivetran_synced"})
    assert rows["lookup"].rule.key_columns == ["code"], "a target key alone is the key"
    assert (rows["units"].source_incremental_column, rows["units"].target_incremental_column) == ("dUpdated", "UPDATED_AT")
    assert rows["notes"].rule == ff.TableRule() and rows["notes"].rule.key_columns is None


def test_incremental_load_type_full_blank_and_invalid(tmp_path):
    """07/12/2026: full sets full_load; blank is incremental; anything else is refused."""
    header = ["Target Table Name", *ff.LOCATION_HEADERS, "Incremental_Load_Type"]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [header, ["units", *EDGE, " Full "], ["notes", *EDGE, None]]})
    rows = ff.read("postgres", "incremental", folder=tmp_path, log=LOG)
    assert rows["units"].full_load and not rows["notes"].full_load
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [header, ["units", *EDGE, "historical"]]})
    with pytest.raises(ValueError, match="is not incremental or full"):
        ff.read("postgres", "incremental", folder=tmp_path, log=LOG)


def test_source_and_target_key_cells_naming_different_columns_are_refused(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [
        KEY_EXCLUDE_HEADER, ["units", *EDGE, None, None, "id", "unit_id", None, None]]})
    with pytest.raises(ValueError, match="name different columns"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_the_same_key_on_both_sides_is_read_once(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [
        KEY_EXCLUDE_HEADER, ["units", *EDGE, None, None, "Site ID", "SITE_ID", None, None]]})
    assert ff.read("postgres", "historical", folder=tmp_path, log=LOG)["units"].rule.key_columns == ["site_id"]


def test_active_is_yes_in_any_case_and_blank_or_missing_is_not_active(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [
        ["Target Table Name", *ff.LOCATION_HEADERS, "Active"], ["units", *EDGE, "YES"], ["notes", *EDGE, "no"],
        ["lookup", *EDGE, None]]})
    rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert {t: r.active for t, r in rows.items()} == {"units": True, "notes": False, "lookup": False}
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"filters": _rows(["units"])})
    assert ff.read("postgres", "historical", folder=tmp_path, log=LOG)["units"].active is False


def test_each_join_sub_select_uses_the_joined_tables_own_sync_mode_and_a_table_with_no_row_is_history(tmp_path):
    cell = "events j\njoin facilities f on j.facility_id=f.id\nwhere f.company_id in (137)"
    rows = [["events", None, None, cell, cell, *EDGE, "History Mode"], ["facilities", None, None, None, None, *EDGE, "Soft_Delete"],
            ["notes", None, None, *[cell.replace("events", "notes").replace("facilities", "tenants")] * 2, *EDGE, "live"]]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [[*HEADER, "fivetran_sync_mode"], *rows]})
    read = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert [read[t].rule.target_active for t in ("events", "facilities", "notes")] == [
        "_FIVETRAN_ACTIVE = TRUE", "_FIVETRAN_DELETED = FALSE", None]
    found = ff.filters(read, log=LOG)
    assert '"FACILITIES" WHERE company_id in (137) AND _FIVETRAN_DELETED = FALSE)' in found["events"][1]
    assert '"TENANTS" WHERE company_id in (137) AND _FIVETRAN_ACTIVE = TRUE)' in found["notes"][1]
    # Only events requested (--tables events): facilities keeps its soft delete mode from all_rows (leads_unit_amenities bug).
    alone = ff.filters({"events": read["events"]}, log=LOG, all_rows=read)
    assert '"FACILITIES" WHERE company_id in (137) AND _FIVETRAN_DELETED = FALSE)' in alone["events"][1]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [[*HEADER, "fivetran_sync_mode"], [*rows[0][:-1], "append"]]})
    with pytest.raises(ValueError, match="fivetran_sync_mode"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_case_insensitive_columns_are_read_from_the_row(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [
        ["Target Table Name", *ff.LOCATION_HEADERS, "Case_Insensitive_Columns"], ["units", *EDGE, "UUID, Ref Code"]]})
    assert ff.read("postgres", "historical", folder=tmp_path, log=LOG)["units"].rule.case_insensitive == {"uuid", "ref_code"}


@pytest.mark.parametrize("column", ff.LOCATION_HEADERS[1:])
def test_an_empty_location_cell_is_an_error_naming_the_file_row_and_column(tmp_path, column):
    location = list(EDGE)
    location[ff.LOCATION_HEADERS.index(column)] = None
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units"], location=location)})
    with pytest.raises(ValueError, match=rf"bronze_postgres_edge_master.xlsx row 2 \(units\): {column} is empty"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_mysql_source_schema_is_optional_and_defaults_to_the_database(tmp_path):
    """MySQL has no schema level: a blank cell, or no source_schema column at all, means the source_database."""
    crm = ["CRM", "dev", None, "Snowflake", "{env}_CRM_BRONZE", "DEV"]
    _workbook(tmp_path / "bronze_mysql_crm_master.xlsx", {"s": _rows(["users"], location=crm)})
    assert ff.read("mysql_crm", "historical", folder=tmp_path, log=LOG)["users"].location.source_schema == "dev"
    header = [name for name in HEADER if name != "source_schema"]
    _workbook(tmp_path / "bronze_mysql_crm_master.xlsx", {"s": [header, ["users", None, None, None, None, "CRM", "dev", "Snowflake", "{env}_CRM_BRONZE", "DEV"]]})
    assert ff.read("mysql_crm", "historical", folder=tmp_path, log=LOG)["users"].location.source_schema == "dev"


def test_a_target_that_is_not_an_engine_is_an_error(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units"], location=["Edge", "fms", "public", "Oracle", "X", "Y"])})
    with pytest.raises(ValueError, match="target_application 'Oracle' is not an engine"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_mysql_crm_compared_against_itself_needs_no_env_and_no_schemas(tmp_path):
    """CRM has no Snowflake target yet: target MySQL CRM, the same database, both schema cells blank."""
    _workbook(tmp_path / "bronze_mysql_crm_master.xlsx", {"s": _rows(["users"], location=["CRM", "dev", None, "MySQL CRM", "dev", None])})
    row = ff.read("mysql_crm", "historical", folder=tmp_path, log=LOG)["users"]
    assert row.location == ff.Location("CRM", "mysql_crm", "dev", "dev", "dev", "dev", "mysql_crm")
    src, tgt = ff.convert("select count(*) from users where id > 1", "mysql_crm", "dev", "dev", "dev", "dev", "mysql_crm")
    assert src == tgt == "id > 1"
    src, tgt = ff.convert("select count(*) from users u join leads l on u.lead_id = l.id where l.x = 1",
                          "mysql_crm", "dev", "dev", "dev", "dev", "mysql_crm")
    assert src == tgt == "lead_id IN (SELECT id FROM `dev`.`leads` WHERE x = 1)", tgt


@pytest.mark.parametrize("engine", ["SQL Server", "PostgreSQL"])
def test_an_engine_in_source_database_is_an_error(tmp_path, engine):
    """source_database is the database name (fms), not the engine: an old workbook fails loudly, not with bad SQL."""
    other = ["Marketplace", engine, "app", "Snowflake", "{env}_MARKETPLACE_BRONZE", "APP"]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units"]) + _rows(["listings"], location=other)[1:]})
    with pytest.raises(ValueError, match=rf"row 3 \(listings\): source_database is '{engine}', an engine"):
        ff.read("postgres", "historical", folder=tmp_path, log=LOG)


def test_the_source_is_named_database_schema_table():
    """The base table and the filter's sub-select both carry the source database, as the Snowflake side does."""
    from yaml_generation.yaml_builder import TableSpec, source_ref
    assert source_ref(TableSpec("postgres", "public", "units", "{env}_EDGE_BRONZE", "S", "fms"), ff.RULES["postgres"]) \
        == '"fms"."public"."units"'
    assert source_ref(TableSpec("mssql", "dbo", "Units", "{env}_SITELINK_BRONZE", "S", "DevT5000"), ff.RULES["mssql"]) \
        == "[DevT5000].[dbo].[Units]"
    source, _ = ff.convert("select count(*) from units u\njoin facilities f on u.facility_id = f.id\nwhere f.company_id in (1)",
                           "postgres", "public", "{env}_EDGE_BRONZE", "S", "fms")
    assert 'FROM "fms"."public"."facilities"' in source


def test_the_engine_is_matched_by_label_or_key_in_any_case():
    assert ff.engine_of("PostgreSQL") == ff.engine_of(" postgres ") == "postgres"
    assert ff.engine_of("sql server") == ff.engine_of("MSSQL") == "mssql"
    assert ff.engine_of("Snowflake") == "snowflake"
    assert ff.engine_of("MySQL CRM") == "mysql_crm" and ff.engine_of(None) is None


def test_a_table_listed_twice_keeps_the_first_row_with_a_warning(tmp_path, caplog):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units", "units\nwhere id > 1"], ["units", "units\nwhere id > 2"])})
    with caplog.at_level(logging.WARNING):
        assert _filters(tmp_path, "incremental")["units"] == ("id > 1", "id > 1")
    assert "row 3 (units): the table is listed twice" in caplog.text


def test_a_refused_first_row_is_the_tables_row_so_the_table_fails(tmp_path):
    """The first row is where the table lives, so its filter is the one used; a later row for the same table is not."""
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["units", 'units\nwhere "id" > 1'], ["units", "units\nwhere id > 2"])})
    assert isinstance(_filters(tmp_path, "incremental")["units"], ValueError)


# --- filters(): the run type picks the column, each side is written for the row's location ---------------------------

@pytest.fixture
def folder(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"filters": _rows(
        ["units", "units\nwhere created_at >= '2025-01-01'", "units\nwhere created_at >= '2020-01-01'"],
        ["notes", "", "notes\nwhere body is not null"],
        ["events", "events j\nwhere j.created_at > '2025-06-01' -- note", None],
        ["bad", "bad\nwhere a = 1 or b = 2", None],
    )})
    return tmp_path


def test_incremental_run_reads_the_incremental_filter_columns(folder):
    filters = _filters(folder, "incremental")
    assert filters["units"] == ("created_at >= '2025-01-01'", "created_at >= '2025-01-01'")
    assert "notes" not in filters, "an empty cell means no filter"


def test_historical_run_reads_the_historical_filter_columns(folder):
    filters = _filters(folder, "historical")
    assert filters["units"][0] == "created_at >= '2020-01-01'"
    assert filters["notes"] == ("body is not null", "body is not null")
    assert "units" in filters and "events" not in filters


def test_the_snowflake_side_is_written_for_the_rows_own_location(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["events", None, "events j\njoin facilities f on j.facility_id=f.id\n"
                                                                    "where f.company_id in (137)"])})
    _, target = _filters(tmp_path, "historical")["events"]
    assert target == ('facility_id IN (SELECT id FROM {env}_EDGE_BRONZE."STOREDGE_FMS_PUBLIC"."FACILITIES" '
                      "WHERE company_id in (137) AND _FIVETRAN_ACTIVE = TRUE)")


def test_a_bare_condition_cell_filters_its_own_table_without_a_join(tmp_path):
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(["account_balance_items", None, "created_at >= '2026-08-01'"])})
    assert _filters(tmp_path, "historical") == {
        "account_balance_items": ("created_at >= '2026-08-01'", "created_at >= '2026-08-01'")}


def test_a_refused_row_fails_its_table_and_is_logged(folder, caplog):
    with caplog.at_level(logging.WARNING):
        filters = _filters(folder, "incremental")
    assert isinstance(filters["bad"], ValueError)
    assert "so the table FAILS" in caplog.text and "row 5 (bad)" in caplog.text


def test_a_filter_refused_by_check_filter_fails_its_table(folder, caplog):
    with caplog.at_level(logging.WARNING):
        filters = _filters(folder, "incremental")
    assert isinstance(filters["events"], ValueError)
    assert "so the table FAILS" in caplog.text


def test_a_cell_about_another_table_is_refused_and_the_table_fails(tmp_path, caplog):
    # A cell copied from another row would filter the wrong table. The row's table must be the one the statement reads.
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": _rows(
        ["discount_plan_ledger_instances", "discount_plan_ledger_instances_line_items j\n"
                                           "join discount_plan_ledger_instances ss on j.discount_plan_ledger_instance_id=ss.id\n"
                                           "where j.created_at >= '2026-08-01'"])})
    with caplog.at_level(logging.WARNING):
        filters = _filters(tmp_path, "incremental")
    assert isinstance(filters["discount_plan_ledger_instances"], ValueError)
    assert "is about 'discount_plan_ledger_instances_line_items', not 'discount_plan_ledger_instances'" in caplog.text


def _sided(tmp_path, source_cell, target_cell, table="units", target_table=None):
    """A workbook with one row whose historical source and target cells differ."""
    header = ["Target Table Name", "Source Table Name", "Historical Source Filter", "Historical Target Filter", *ff.LOCATION_HEADERS]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx",
              {"s": [header, [target_table or table, table, source_cell, target_cell, *EDGE]]})


def test_each_filter_cell_gives_its_own_side(tmp_path):
    _sided(tmp_path, "units\nwhere id > 1", "units\nwhere ID > 2")
    assert _filters(tmp_path, "historical") == {"units": ("id > 1", "ID > 2")}


def test_a_source_only_filter_gives_no_target_condition_and_warns(tmp_path, caplog):
    _sided(tmp_path, "units\nwhere id > 1", None)
    with caplog.at_level(logging.WARNING):
        assert _filters(tmp_path, "historical") == {"units": ("id > 1", None)}
    assert "only the source is filtered" in caplog.text


def test_a_target_only_filter_gives_no_source_condition_and_warns(tmp_path, caplog):
    _sided(tmp_path, None, "units\nwhere id > 1")
    with caplog.at_level(logging.WARNING):
        assert _filters(tmp_path, "historical") == {"units": (None, "id > 1")}
    assert "only the target is filtered" in caplog.text


def test_the_target_cell_may_name_the_target_table(tmp_path):
    _sided(tmp_path, "units\nwhere id > 1", "STG_UNITS t\nwhere t.id > 1", target_table="STG_UNITS")
    assert _filters(tmp_path, "historical") == {"units": ("id > 1", "id > 1")}


def test_a_refused_target_cell_fails_the_table(tmp_path, caplog):
    _sided(tmp_path, "units\nwhere id > 1", "units\nwhere a = 1 or b = 2")
    with caplog.at_level(logging.WARNING):
        assert isinstance(_filters(tmp_path, "historical")["units"], ValueError)
    assert "so the table FAILS" in caplog.text


MS_ARGS = ("mssql", "dbo", "DEV_SITELINK_BRONZE", "SITELINK")


def test_sql_server_joins_are_written_with_brackets():
    src, _ = ff.convert("select count(*) from AcctTypes j join Promotions p on j.promo_id=p.id where p.active = 1", *MS_ARGS)
    assert src == "promo_id IN (SELECT id FROM [dbo].[Promotions] WHERE active = 1)"


def test_sitelink_joins_on_its_own_keys_through_sites_to_owners():
    src, _ = ff.convert("select count(*) from Units t join Sites s on t.SiteID = s.SiteID join Owners o on s.OwnerID = o.OwnerID "
                        "where o.sCorpCode in ('SLQA', 'CVIJAY')", *MS_ARGS)
    assert src == ("SiteID IN (SELECT SiteID FROM [dbo].[Sites] WHERE OwnerID IN "
                   "(SELECT OwnerID FROM [dbo].[Owners] WHERE sCorpCode in ('SLQA', 'CVIJAY')))")


def test_a_bind_parameter_is_refused_because_it_has_no_value():
    with pytest.raises(ff.Refused, match="bind parameter"):
        ff.convert("select count(*) from AcctTypes t where t.scorpcode = :scorpcode", *MS_ARGS)


def test_a_postgresql_cast_is_not_mistaken_for_a_bind_parameter():
    source_where, _ = ff.convert("select count(*) from units where created_at::date > '2024-08-01'", "postgres", "public",
                                 "DEV_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC")
    assert "::date" in source_where


def test_sql_server_reads_only_its_own_workbook_and_compare_full_is_no_filter(tmp_path, caplog):
    # The PostgreSQL workbook in the same folder must not be applied to SQL Server.
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"filters": _rows(["units", "units\nwhere id > 1"])})
    _workbook(tmp_path / "bronze_mssql_sitelink_master.xlsx", {"Sheet1": _rows(
        ["AcctTypes", "AcctTypes t\nwhere t.scorpcode = :scorpcode"],
        ["Promotions", "compare full"],
        ["Accounts", "Accounts t\nwhere t.active = 1"], location=SITELINK)})
    with caplog.at_level(logging.WARNING):
        filters = _filters(tmp_path, "incremental", source_type="mssql")
    assert filters["Accounts"] == ("active = 1", "active = 1") and "Promotions" not in filters
    assert isinstance(filters["AcctTypes"], ValueError) and "so the table FAILS" in caplog.text


def test_quoted_identifiers_are_refused_as_the_docstring_says():
    with pytest.raises(ff.Refused, match="quoted identifiers"):
        ff.convert('select count(*) from events j join facilities f on j.facility_id=f.id where f."company_id" in (137)', *ARGS)


# --- the shipped workbooks ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("run_type", ["historical", "incremental"])
def test_the_shipped_workbooks_give_every_table_a_location(run_type):
    """Read-only smoke test on the real folder: each application's workbook lists only its own engine's tables."""
    edge = ff.read("postgres", run_type, log=LOG)
    sitelink = ff.read("mssql", run_type, log=LOG)
    assert "events" in edge and "NationalMasterAccounts" not in edge
    assert "NationalMasterAccounts" in sitelink and "events" not in sitelink
    assert {row.location.application for row in edge.values()} == {"Edge"}
    assert {row.location.application for row in sitelink.values()} == {"SiteLink"}
    assert isinstance(ff.filters(edge, log=LOG), dict)


# --- the type mapping sheet: schema_mapping() gives the schema YAML its datatype_map --------------------------------

MAPPING_HEADER = ["source_data_type", "target_data_type", "precision_check", "notes"]


def _mapping_book(folder, sheet="MSSQL schema mapping", rows=(), name="bronze_mssql_sitelink_master.xlsx"):
    sheets = {"Sheet1": _rows(["Units"], location=SITELINK)}
    if sheet:
        sheets[sheet] = [MAPPING_HEADER, *rows]
    return _workbook(folder / name, sheets)


def test_schema_mapping_reads_the_types_and_the_precision_checks(tmp_path):
    _mapping_book(tmp_path, rows=[["int", "NUMBER", "numeric", ""], ["nvarchar", "text", "Character", None],
                                  ["bit", "boolean", None, "no check"], [None, None, None, None]])
    datatype_map, checks = ff.schema_mapping("mssql", folder=tmp_path, log=LOG)
    assert datatype_map == {"int": "number", "nvarchar": "text", "bit": "boolean"}   # Snowflake type in lower case
    assert checks == {"numeric": ["int"], "character": ["nvarchar"]}


def test_the_source_type_is_written_in_lower_case_so_one_key_serves_every_spelling(tmp_path):
    _mapping_book(tmp_path, sheet="Postgres schema mapping", name="bronze_postgres_edge_master.xlsx",
                  rows=[["USER-DEFINED", "variant"], ["character varying", "text"], ["user-defined", "text"]])
    assert ff.schema_mapping("postgres", folder=tmp_path, log=LOG)[0] == {"user-defined": "variant", "character varying": "text"}


def test_the_mapping_sheet_name_is_matched_without_regard_to_case(tmp_path):
    _mapping_book(tmp_path, sheet="mssql SCHEMA mapping", rows=[["int", "number"]])
    assert ff.schema_mapping("mssql", folder=tmp_path, log=LOG)[0] == {"int": "number"}


def test_a_missing_mapping_sheet_stops_the_run(tmp_path):
    _mapping_book(tmp_path, sheet=None)
    with pytest.raises(ValueError, match="has no sheet 'MSSQL schema mapping'"):
        ff.schema_mapping("mssql", folder=tmp_path, log=LOG)


@pytest.mark.parametrize("row", [["int", None], [None, "number"]])
def test_an_empty_type_cell_stops_the_run_and_names_the_row(tmp_path, row):
    _mapping_book(tmp_path, rows=[["bit", "boolean"], row])
    with pytest.raises(ValueError, match="row 3: source_data_type and target_data_type must both be filled"):
        ff.schema_mapping("mssql", folder=tmp_path, log=LOG)


def test_an_unknown_precision_check_stops_the_run(tmp_path):
    _mapping_book(tmp_path, rows=[["int", "number", "length"]])
    with pytest.raises(ValueError, match="precision_check is 'length'"):
        ff.schema_mapping("mssql", folder=tmp_path, log=LOG)


def test_a_type_listed_twice_keeps_its_first_row_with_a_warning(tmp_path, caplog):
    _mapping_book(tmp_path, rows=[["int", "number"], ["INT", "float"]])
    with caplog.at_level(logging.WARNING):
        assert ff.schema_mapping("mssql", folder=tmp_path, log=LOG)[0] == {"int": "number"}
    assert "row 3: type INT is listed twice" in caplog.text


def test_a_mapping_sheet_with_no_row_stops_the_run(tmp_path):
    _mapping_book(tmp_path)
    with pytest.raises(ValueError, match="no type mapping row"):
        ff.schema_mapping("mssql", folder=tmp_path, log=LOG)


def test_the_shipped_workbooks_have_a_type_mapping_sheet():
    """Seeded from the old hand-written datatype_map. config/ is not in git, so the check is on the workbooks only."""
    postgres, _ = ff.schema_mapping("postgres", log=LOG)
    mssql, _ = ff.schema_mapping("mssql", log=LOG)
    assert (len(postgres), postgres["user-defined"], postgres["timestamp without time zone"], postgres["bytea"]) == (19, "variant", "timestamp_ntz", "binary")
    assert (len(mssql), mssql["nvarchar"], mssql["bit"], mssql["uniqueidentifier"], mssql["char"]) == (14, "text", "boolean", "text", "text")


@pytest.mark.parametrize("app, schema", [("common", "NB_DEV_AU_SQL01_NEWBOOK_COMMON"),
                                         ("corporation", "NB_DEV_AU_SQL01_CORPORATIONS_11144"),
                                         ("instances", "NB_DEV_AU_SQL01_INSTANCES_1672"),
                                         ("login", "NB_DEV_AU_SQL01_NEWBOOK_LOGIN")])
def test_each_shipped_newbook_workbook_is_one_schema_with_a_mapping_sheet(app, schema):
    """One layer per Newbook schema: every row of the workbook is at that schema, so one schema YAML covers it."""
    rows = ff.read(f"newbook_{app}", "historical", log=LOG)
    assert rows and {(r.location.source_schema, r.location.target_schema) for r in rows.values()} == {(schema, schema)}
    assert ff.schema_mapping(f"newbook_{app}", log=LOG)[0]


@pytest.mark.parametrize("cell", [
    "events j join facilities f on j.facility_id=f.id where f.company_id in (137) and j.created_at >= '2024-08-01'",
    "events j\njoin facilities f\n  on j.facility_id=f.id\nwhere f.company_id in (137)\n and j.created_at >= '2024-08-01'",
    "  events   j   JOIN facilities f on j.facility_id=f.id WHERE f.company_id in (137) AND j.created_at >= '2024-08-01'  "])
def test_a_filter_cell_reads_the_same_on_one_line_or_many(cell):
    got = ff.convert(ff._count_statement(cell, "events"), "postgres", "public", "{env}_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC", "fms")
    assert got[0] == ("created_at >= '2024-08-01' AND facility_id IN "
                      '(SELECT id FROM "fms"."public"."facilities" WHERE company_id in (137))'), got
    assert ff._count_statement("created_at >= '2026-08-01'", "units") == "select count(*) from units where created_at >= '2026-08-01'"
    assert "'a  b'" in ff._count_statement("units u where u.code = 'a  b'", "units")


def test_sync_date_queries_follow_the_rows_fivetran_sync_mode(tmp_path):
    # utils/utility.py get_dates() and get_max_sync_date() use the row's fivetran_sync_mode, like the generated YAML.
    import pandas as pd
    from utils.utility import get_dates, get_max_sync_date
    header = ["Target Table Name", "layer", "target_database", "target_schema", "target_incremental_column",
              "count_validation_last_run_date", "data_validation_last_run_date", "fivetran_sync_mode"]
    rows = [[t, "bronze_postgres_edge", "{env}_EDGE_BRONZE", "S", "UPDATED_AT", "2026-11-01 00:00:00", "", m]
            for t, m in (("h", None), ("sd", "Soft Delete"), ("lv", "live"))]
    path = str(_workbook(tmp_path / "m.xlsx", {"Sheet1": [header, *rows]}))

    class Conn:
        def __init__(self): self.queries = []
        def execute_query(self, q):
            self.queries.append(q)
            ts = pd.Timestamp("2026-12-01 00:00:00")
            return pd.DataFrame({"MAX_FIVETRAN_SYNCED": [ts], "MAX_UPDATED": [ts], "MIN_UPDATED": [ts]})

    expected = {"h": "_FIVETRAN_ACTIVE = TRUE", "sd": "_FIVETRAN_DELETED = FALSE", "lv": None}
    for table, rule in expected.items():
        conn = Conn()
        get_dates("", "count", table, "bronze_postgres_edge", conn, table, path, "DEV")
        get_max_sync_date(conn, table, path, "bronze_postgres_edge", "DEV")
        for q in conn.queries:
            assert (rule in q) if rule else ("_FIVETRAN_ACTIVE" not in q and "_FIVETRAN_DELETED" not in q)
        assert "_FIVETRAN_SYNCED >" in conn.queries[1]
    with pytest.raises(ValueError, match="fivetran_sync_mode"):
        ff.sync_mode_rule("weekly", "x")


def test_location_cells_and_names_are_compared_in_lower_case(tmp_path):
    # 'Edge' / 'EDGE', 'Snowflake' / 'SNOWFLAKE', 'History' / 'HISTORY': one group, one rule.
    upper = [str(v).upper() if v and "{env}" not in str(v) else v for v in EDGE]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [[*HEADER, "fivetran_sync_mode"],
              ["units", None, None, None, None, *EDGE, "history"], ["NOTES", None, None, None, None, *upper, "HISTORY"]]})
    rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    assert rows["units"].location is rows["NOTES"].location
    assert ff.spelled(["notes"], rows) == ["NOTES"]


def test_env_in_a_schema_is_kept_for_the_yaml_and_filled_for_the_run(tmp_path):
    # AWS{ENV}_DEVT5000_DBO: written {env} in the YAML, filled per --environment (DEV, STG, QAT, PRD) for live reads.
    from types import SimpleNamespace
    from yaml_generation.generate_yaml import resolve_args
    cell = "events j\njoin facilities f on j.facility_id=f.id\nwhere f.company_id in (137)"
    where = ["Edge", "fms", "pub{ENV}", "Snowflake", "{env}_EDGE_BRONZE", "AWS{Env}_DEVT5000_DBO"]
    _workbook(tmp_path / "bronze_postgres_edge_master.xlsx", {"s": [HEADER, ["events", None, None, cell, cell, *where]]})
    rows = ff.read("postgres", "historical", folder=tmp_path, log=LOG)
    location = rows["events"].location
    assert (location.source_schema, location.target_schema) == ("pub{env}", "AWS{env}_DEVT5000_DBO")
    source, target = ff.filters(rows, log=LOG)["events"]
    assert '"pub{env}"."facilities"' in source and '"AWS{env}_DEVT5000_DBO"."FACILITIES"' in target
    args = resolve_args(SimpleNamespace(data_validation="yes", count_validation="no", schema_validation="no", tables=["events"],
                                        environment="prod", target_template=location.target_database,
                                        source_database="fms", source_schema=location.source_schema,
                                        target_schema=location.target_schema))
    assert (args.source_schema_live, args.target_schema_live, args.target_database) == (
        "pubPRD", "AWSPRD_DEVT5000_DBO", "PRD_EDGE_BRONZE")
    assert ff.fill_env("AWS{env}_DEVT5000_DBO", "stg") == "AWSSTG_DEVT5000_DBO" and ff.fill_env(float("nan"), "dev") != "nan"
