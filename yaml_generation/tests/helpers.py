"""Fakes and fixtures shared by the YAML generation tests.

No database is needed. FakeDB answers the catalogue queries that db_rules.py sends, from plain dicts, so each test
states the source and the Snowflake copy it wants. The live PostgreSQL test (test_live_postgres.py) is the only
test that connects to anything.
"""

import logging
import re
from types import SimpleNamespace

import pandas as pd

from yaml_generation import generate_yaml
from yaml_generation.filter_files import TableRule  # noqa: F401  (re-exported for the tests)

LOG = logging.getLogger("yaml_generation.tests")
STAMP = "2026-10-28T10:00:00"

SOURCE_SCHEMA = "edge"
TARGET_DATABASE = "DEV_EDGE_BRONZE"
TARGET_SCHEMA = "EDGE"

# The Fivetran columns a master row's target_exclude_columns cell names (a subset); run_generate() excludes them by default.
FIVETRAN = {"_fivetran_synced", "_fivetran_deleted", "_fivetran_id", "_fivetran_index", "_fivetran_active"}

# The source (PostgreSQL) and the Snowflake copy of three tables.
#   units   has an id, an updated_at, and Fivetran columns.
#   notes   has an id and an updated_at.
#   lookup  has no primary key and no id: its data file FAILS (no key), but its count is written.
SOURCE_TABLES = {
    ("edge", "units"): [("id", "integer"), ("unit_name", "character varying"),
                        ("created_at", "timestamp without time zone"), ("updated_at", "timestamp without time zone"),
                        ("_fivetran_synced", "timestamp with time zone"), ("_fivetran_active", "boolean")],
    ("edge", "notes"): [("id", "integer"), ("body", "text"), ("updated_at", "timestamp without time zone"),
                        ("_fivetran_synced", "timestamp with time zone")],
    ("edge", "lookup"): [("code", "character varying"), ("label", "text")],
}
TARGET_TABLES = {
    ("EDGE", "UNITS"): [("ID", "NUMBER"), ("UNIT_NAME", "TEXT"), ("CREATED_AT", "TIMESTAMP_NTZ"),
                        ("UPDATED_AT", "TIMESTAMP_NTZ"), ("_FIVETRAN_SYNCED", "TIMESTAMP_NTZ"), ("_FIVETRAN_ACTIVE", "BOOLEAN")],
    ("EDGE", "NOTES"): [("ID", "NUMBER"), ("BODY", "TEXT"), ("UPDATED_AT", "TIMESTAMP_NTZ"), ("_FIVETRAN_SYNCED", "TIMESTAMP_NTZ"),
                        ("_FIVETRAN_ACTIVE", "BOOLEAN")],
    ("EDGE", "LOOKUP"): [("CODE", "TEXT"), ("LABEL", "TEXT"), ("_FIVETRAN_ACTIVE", "BOOLEAN")],
}
PRIMARY_KEYS = {("edge", "units"): ["id"], ("edge", "notes"): ["id"]}


class FakeDB:
    """Stands in for a connector. Answers the catalogue queries from dicts.

    tables       {(schema, table): [(column, data_type), ...]}
    primary_keys {(schema, table): [column, ...]}
    fail_on      table names whose column read raises, to test one table failing without stopping the batch.
    queries      every SQL string sent, so a test can check what the generator asked for.
    """

    def __init__(self, tables, primary_keys=None, fail_on=()):
        self.tables = tables
        self.primary_keys = primary_keys or {}
        self.fail_on = set(fail_on)
        self.queries = []

    def execute_query(self, sql):
        self.queries.append(sql)
        schema = _first(sql, r"(?:table_schema|nspname) = '([^']*)'")
        table = _first(sql, r"(?:table_name|relname) = '([^']*)'")
        if "character_maximum_length" in sql.lower():
            # The schema validation query (db_rules schema_query): table_name, column_name, data_type, ... per column.
            rows = [(table, column, dtype) for column, dtype in self.tables.get((schema, table), [])]
        elif "PRIMARY KEY" in sql or "indisprimary" in sql:
            rows = [(column,) for column in self.primary_keys.get((schema, table), [])]
        elif "INFORMATION_SCHEMA.TABLES" in sql or "relkind" in sql:
            rows = [(name,) for s, name in sorted(self.tables) if s == schema]
        else:
            if table in self.fail_on:
                raise RuntimeError(f"catalogue read failed for {table}")
            rows = self.tables.get((schema, table), [])
        return pd.DataFrame(rows)


def _first(sql, pattern):
    found = re.search(pattern, sql, re.IGNORECASE)  # the SQL Server schema query writes TABLE_SCHEMA, TABLE_NAME
    return found.group(1) if found else None


# The tables of the fake source, as the test filter workbook lists them (test_generate_yaml.workbook_folder).
ALL_TABLES = ("units", "notes", "lookup")


def make_args(run_type="historical", tables=ALL_TABLES, data="yes", count="yes", environment="dev", schema="no", **overrides):
    """The arguments run_for_validation() builds for one location, through resolve_args(), so they match a real run.

    The location is the test workbook row's: schema edge, Snowflake {env}_EDGE_BRONZE.EDGE. generate() takes table names
    ('all' is turned into names by run_for_validation()). Any attribute can be overridden by keyword, e.g. source_schema="sales".
    """
    args = SimpleNamespace(source_type="postgres", tables=list(tables), environment=environment,
                           data_validation=data, count_validation=count, schema_validation=schema, source_schema=SOURCE_SCHEMA, source_database=None,
                           target_template="{env}_EDGE_BRONZE", target_schema=TARGET_SCHEMA, run_type=run_type)
    for name, value in overrides.items():
        setattr(args, name, value)
    return generate_yaml.resolve_args(args)


def run_generate(args, config_dir, source=None, target=None, table_rules=None,
                 file_filters=None, create_only=False, incremental_columns=None):
    """Call generate() with fake databases. Returns the results list.

    table_rules          {table: TableRule}; a table not in it gets TableRule(target_exclude=FIVETRAN), as a master row would.

    incremental_columns  {table: (source column, target column)} as the master workbook gives them; None gives every
                         table updated_at on both sides.
    """
    source = source or FakeDB(SOURCE_TABLES, PRIMARY_KEYS)
    target = target or FakeDB(TARGET_TABLES)
    if incremental_columns is None:
        incremental_columns = {table: ("updated_at", "updated_at") for table in args.tables}
    rules = {table: TableRule(target_exclude=set(FIVETRAN)) for table in args.tables}
    rules.update(table_rules or {})
    return generate_yaml.generate(args, source, target, config_dir, rules, LOG, STAMP,
                                  file_filters=file_filters, create_only=create_only,
                                  incremental_columns=incremental_columns)


def statuses(results):
    """{(table, kind): status} from the results list."""
    return {(table, kind): status for table, kind, status, _ in results}


def config_dir_for(root, run_type):
    """The folder the generator writes to for a run type, under a temporary root."""
    return root / "config" / run_type / "bronze_postgres_edge"
