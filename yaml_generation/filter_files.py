"""The master workbooks in yaml_generation/master_files/: the one source of truth for where each table lives, and its row filters.

One workbook per layer, picked by --layer_type (LAYERS below), named <layer>_master.xlsx: bronze_postgres_edge reads
bronze_postgres_edge_master.xlsx and bronze_mssql_sitelink reads bronze_mssql_sitelink_master.xlsx. No other .xlsx in the
folder is read. A new layer (bronze_athena_<app>) is a new workbook with the same columns, one line in LAYERS, and a block for
its engine in db_rules.RULES.

What is read: the first sheet that has the table column and the six location columns. Headers are matched trimmed, in
lower case, with a trailing dot ignored. One row per table:
  Target Table Name              the target table name, as the target holds it (Snowflake: matched in upper case). The
                                 validators find the row's control dates by this name.
  Source Table Name              the source table name (optional, column and cell). Blank: the Target Table Name. It is the
                                 YAML file name and the name --tables takes. CHANGE: YAML generation (24/11/2026).
  source_application             e.g. Edge, SiteLink. Shown in the log.
  source_database                the source database name, e.g. fms (Edge), DevT5000 (SiteLink). The engine is the layer's.
  source_schema                  e.g. public, dbo. Optional (the column and the cell): MySQL has no schema level (its database is
                                 its schema), so a blank cell there means the source_database. PostgreSQL and SQL Server still
                                 need it, and a blank cell there is an error naming the row.
  target_application             the target engine: Snowflake, or another engine's label or key (MySQL CRM, compared
                                 against itself while CRM has no Snowflake target). Only a Snowflake target needs {env}.
  target_database                the Snowflake database as written in the YAML, e.g. {env}_EDGE_BRONZE. {env} is filled in per
                                 run, and a row without it is refused (it would compare every environment against one database).
  target_schema                  e.g. STOREDGE_FMS_PUBLIC
  Historical Source Filter       the row filter on the SOURCE for --run_type historical (optional)
  Historical Target Filter       the row filter on the TARGET for --run_type historical (optional)
  Incremental Source Filter      the row filter on the SOURCE for --run_type incremental (optional)
  Incremental Target Filter      the row filter on the TARGET for --run_type incremental (optional)
  source_incremental_column      the source column --run_type incremental windows on, e.g. updated_at, dupdated
  target_incremental_column      the target column it windows on (the validators' freshness check and window read it too).
                                 Either one blank: the table's incremental data and count FAIL.
  incremental_load_type          incremental (or blank): an incremental run compares the window. full: it compares the whole
                                 table, with no window and no freshness check. CHANGE: YAML generation (07/12/2026).
  source_key_columns             the key, comma separated, when the table has no primary key or it should not be used (optional)
  target_key_columns             the same key on the target (optional); when both are filled they must name the same columns
  source_exclude_columns         source columns left out of the comparison, comma separated (optional), e.g. uts on SQL Server
  target_exclude_columns         target columns left out, e.g. the _fivetran_* columns on a Snowflake target (optional)
  case_insensitive_columns       columns compared in lower case on both sides, e.g. uuid, comma separated (optional)
  active                         yes: the table is in --tables all. Anything else leaves it out of 'all' (a named table still runs)
  fivetran_sync_mode             the table's Fivetran sync mode, which sets the Snowflake row rule (also in sub-selects):
                                 history: _FIVETRAN_ACTIVE = TRUE; soft delete: _FIVETRAN_DELETED = FALSE; live: none.
                                 Blank or missing: history, as before. CHANGE: YAML generation (02/12/2026).
CHANGE: YAML generation (25/11/2026). Filters, incremental, key and exclude columns are per side; active picks --tables all.
A workbook with an old header (Historical Filter to apply, incremental_column, key_columns) is refused.
Both sides are written database.schema.table: "fms"."public"."units" and {env}_EDGE_BRONZE."STOREDGE_FMS_PUBLIC"."UNITS".
A source_database that names an engine (PostgreSQL, SQL Server) is refused: it is the database now. --tables all is every active row. A named
table with no row FAILS: without a row there is no schema to read it from. Table names are matched without regard to case
(--tables addresses is the row Addresses), and the workbook's spelling is used from then on.

The type mapping sheet (SCHEMA_SHEETS: 'MSSQL schema mapping', 'Postgres schema mapping') is read by schema_mapping() for
the schema validation YAML only. One row per source type: source_data_type, target_data_type, precision_check, notes.

Why filters: a filter keeps part of a large table, so the framework does not load the whole table into RAM. The source cell
filters the source and the target cell filters the target, for the count and the data. Fill both: a filter on one side only
makes the two sides hold different rows (the log warns). --filter_files no reads the locations and ignores the filters.

The filter cell
  Each cell holds the table, its alias, the joins and the conditions, on one line or many (line breaks are only layout):

      general_ledger_line_items j
      join facilities f on j.facility_id = f.id
      where f.company_id in (137,9088,501) and j.created_at >= '2024-08-01'

  The cell does not start with "select count(*) from": the framework adds it. A cell that does start with "select"
  is read as it is.

  It becomes one condition per side. Each join becomes a sub-select on the joined column:

      created_at >= '2024-08-01' AND facility_id IN (SELECT id FROM "public"."facilities" WHERE company_id IN (137,9088,501))

  The key need not be id. SiteLink joins on its own keys, through Sites to Owners:

      Units t
      join Sites s on t.SiteID = s.SiteID
      join Owners o on s.OwnerID = o.OwnerID
      where o.sCorpCode in ('SLQA', 'STP2DEV')

  becomes  SiteID IN (SELECT SiteID FROM [dbo].[Sites] WHERE OwnerID IN (SELECT OwnerID FROM [dbo].[Owners] WHERE sCorpCode in (...)))

  The target cell is written the same way, with the same table names: they are written for the target (Snowflake: upper
  case, the target database and schema) when the YAML is built. A sub-select keeps each row once, as a filter should, even
  where an inner join on a key that is not unique would repeat it.

Shapes read
  - select count(*) from <table> [alias], then inner joins, then an optional where clause joined with AND.
  - Each join is  <table> [alias] on <a>.<column> = <alias>.<key>, where <a> is already in the statement.
  - A condition uses one table. A bare column belongs to the first table. Joins chain (a table joined to a joined table).
  - A cell with only conditions, no table line and no join (e.g. created_at >= '2026-08-01'), is about the row's table.

What is refused, and the table then FAILS (the log names the row; CHANGE 26/11/2026, it was loaded in full)
  OR, BETWEEN, left/right/outer joins, subqueries, group by, quoted identifiers, unbalanced quotes or brackets,
  a condition that uses two tables, and anything check_filter() refuses.

A cell that says "compare full" is no filter. A bind parameter such as :scorpcode has no value here, so that statement is
refused and its table FAILS.

Self-check: python yaml_generation/filter_files.py
"""

import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
if str(FRAMEWORK_ROOT) not in sys.path:  # lets the self-check run as a plain script
    sys.path.insert(0, str(FRAMEWORK_ROOT))

from yaml_generation.db_rules import RULES, quote  # noqa: E402
from yaml_generation.yaml_builder import (ENV_PLACEHOLDER, FIVETRAN_FILTER, check_filter, normalize_name,  # noqa: E402
                                          source_name, target_name)

FOLDER = Path(__file__).resolve().parent / "master_files"
# CHANGE: YAML generation (17/11/2026). Each --layer_type and its engine (the db_rules.RULES key: creds block, exclusions section,
# the YAML's source:). The layer is bronze_<engine>_<application> so a user can tell the application from the name. A new layer
# is one line here, and its workbook is <layer>_master.xlsx in master_files/.
LAYERS = {"bronze_postgres_edge": "postgres", "bronze_mssql_sitelink": "mssql", "bronze_mssql_molo": "mssql_molo",
          "bronze_mysql_crm": "mysql_crm",
          "bronze_mysql_ess": "mysql_ess", "bronze_mysql_marketplace": "mysql_marketplace",
          "bronze_newbook_common": "newbook_common", "bronze_newbook_corporation": "newbook_corporation",
          "bronze_newbook_instances": "newbook_instances", "bronze_newbook_login": "newbook_login", "bronze_postgres_websites":"postgres_websites",
          "bronze_mongo_websites": "mongo_websites"}  # CHANGE: YAML generation (30/12/2026). Websites MongoDB
# ponytail: one layer per engine key. A second application on the same engine gets its own RULES alias (as mysql_crm does).
LAYER_OF = {engine: layer for layer, engine in LAYERS.items()}


WORKBOOKS = {engine: f"{layer}_master.xlsx" for layer, engine in LAYERS.items()}
# The headers, as matched: trimmed, lower case, a trailing dot dropped. The same layout for every application.
TABLE_HEADER = "target table name"
# CHANGE: YAML generation (24/11/2026). The source name, when it differs from the target name. Optional; blank means the same.
SOURCE_TABLE_HEADER = "source table name"
LOCATION_HEADERS = ["source_application", "source_database", "source_schema",
                    "target_application", "target_database", "target_schema"]
REQUIRED_HEADERS = [name for name in LOCATION_HEADERS if name != "source_schema"]
# (source cell, target cell) per run type. CHANGE: YAML generation (25/11/2026). One filter per side, not one for both.
FILTER_HEADERS = {"historical": ("historical source filter", "historical target filter"),
                  "incremental": ("incremental source filter", "incremental target filter")}
INCREMENTAL_HEADERS = ("source_incremental_column", "target_incremental_column")
KEY_HEADERS = ("source_key_columns", "target_key_columns")
EXCLUDE_HEADERS = ("source_exclude_columns", "target_exclude_columns")
CASE_HEADER, ACTIVE_HEADER = "case_insensitive_columns", "active"
# CHANGE: YAML generation (02/12/2026). Fivetran sync mode -> the Snowflake target's row rule. Blank is history, as before.
SYNC_MODE_HEADER = "fivetran_sync_mode"
LOAD_TYPE_HEADER = "incremental_load_type"   # CHANGE: YAML generation (07/12/2026). incremental (blank) or full
SYNC_MODE_FILTERS = {"history": FIVETRAN_FILTER, "soft delete": "_FIVETRAN_DELETED = FALSE", "live": None}
# CHANGE: YAML generation (07/12/2026). --environment -> the {env} value, shared with utils/utility.py so both fill it alike.
ENV_TOKENS = {"dev": "DEV", "stg": "STG", "qat": "QAT", "prod": "PRD", "local": "DEV"}  # local is DEV, as in the validators


def fill_env(text, environment):
    """text with {env} (any case) filled for the environment, e.g. AWS{env}_DEVT5000_DBO -> AWSDEV_DEVT5000_DBO. Non-text is kept."""
    return re.sub(r"\{env\}", ENV_TOKENS.get(str(environment).lower(), "DEV"), text, flags=re.I) if isinstance(text, str) else text


def sync_mode_rule(text, label="fivetran_sync_mode"):
    """The Snowflake row rule for a fivetran_sync_mode cell (None: live). Also used by utils/utility.py's sync-date queries."""
    mode = re.sub(r"[\s_-]+", " ", (text or "").strip().lower()).removesuffix(" mode") or "history"
    if mode not in SYNC_MODE_FILTERS:
        raise ValueError(f"{label}: fivetran_sync_mode {mode!r} is not one of history, soft delete, live")
    return SYNC_MODE_FILTERS[mode]
OLD_HEADERS = {"historical filter to apply": "Historical Source Filter and Historical Target Filter",
               "incremental filters to apply": "Incremental Source Filter and Incremental Target Filter",
               "incremental_column": "source_incremental_column and target_incremental_column",
               "key_columns": "source_key_columns and target_key_columns",
               "exclude_columns": "source_exclude_columns and target_exclude_columns"}
SCHEMA_SHEETS = {"mssql": "MSSQL schema mapping", "mssql_molo": "MSSQL schema mapping", "postgres": "Postgres schema mapping",
                 "mysql_crm": "MySQL schema mapping", "mysql_ess": "MySQL schema mapping",
                 "mysql_marketplace": "MySQL schema mapping",
                 "newbook_common": "Newbook schema mapping", "newbook_corporation": "Newbook schema mapping",
                 "newbook_instances": "Newbook schema mapping", "newbook_login": "Newbook schema mapping","postgres_websites": "Postgres schema mapping",
                 "mongo_websites": "MongoDB schema mapping"}  # CHANGE: YAML generation (30/12/2026). Mongo $type names
MAPPING_HEADERS = ["source_data_type", "target_data_type"]          # required; precision_check and notes are optional
PRECISION_CHECKS = ("datetime", "numeric", "character")


@dataclass(frozen=True)
class Location:
    """Where one table lives, from its workbook row. Tables with the same Location are generated together."""

    application: str       # e.g. Edge
    source_type: str       # the layer's engine, the db_rules.RULES key, e.g. postgres
    source_database: str   # e.g. fms, DevT5000
    source_schema: str     # e.g. public
    target_database: str   # as written in the YAML, e.g. {env}_EDGE_BRONZE
    target_schema: str     # e.g. STOREDGE_FMS_PUBLIC
    target_type: str = "snowflake"   # CHANGE: YAML generation. The target engine (RULES key), from target_application


@dataclass
class TableRule:
    """The row's key, exclude and case_insensitive_columns cells, normalised. Empty means no rule."""

    key_columns: list = None    # normalised names, or None: the source primary key is used
    source_exclude: set = field(default_factory=set)
    target_exclude: set = field(default_factory=set)
    case_insensitive: set = field(default_factory=set)   # normalised names compared in lower case on both sides
    target_active: str = FIVETRAN_FILTER   # the fivetran_sync_mode rule on a Snowflake target (None: live mode)


@dataclass
class Row:
    """One table's row: its location, its filter cells for the run type ("" when none), and its rules."""

    table: str
    location: Location
    source_statement: str
    target_statement: str
    label: str             # "<file> row <n> (<table>)", for the log
    source_incremental_column: str = ""   # "" when blank
    target_incremental_column: str = ""
    target_table: str = ""   # CHANGE: YAML generation. The Target Table Name cell; table is the source name
    rule: TableRule = field(default_factory=TableRule)
    active: bool = True    # the active cell is yes: part of --tables all
    full_load: bool = False   # CHANGE: YAML generation (07/12/2026). incremental_load_type full: no incremental window


def names(text) -> list:
    """'Company_ID, site id' -> ['company_id', 'site_id']. Names are normalised like the columns are."""
    return [normalize_name(part) for part in str(text or "").split(",") if part.strip()]

# A quoted literal. Text inside quotes is never read as SQL, and never changed.
LITERAL = re.compile(r"'[^']*'")
# alias.column, as written in a condition.
QUALIFIED = re.compile(r"\b([A-Za-z_]\w*)\.(\w+)\b")
# The table in a FROM or JOIN part, with an optional alias.
TABLE = re.compile(r"^(\w+)(?:\s+(\w+))?$")
# The table a count statement is about: the name right after 'from'.
BASE_TABLE = re.compile(r"select\s+count\s*\(\s*\*\s*\)\s+from\s+(\w+)", re.IGNORECASE)
# One join: <table> [alias] on <a>.<column> = <b>.<column>.
JOIN_ON = re.compile(r"^(\w+)(?:\s+(\w+))?\s+on\s+(\w+)\.(\w+)\s*=\s*(\w+)\.(\w+)$", re.IGNORECASE)
# Words that change what the count means. Checked outside quotes only.
REFUSED_WORDS = re.compile(
    r"\b(or|between|exists|left|right|full|outer|cross|group|order|having|limit|union|distinct|select)\b",
    re.IGNORECASE)


class Refused(ValueError):
    """A statement this reader does not understand. The message says which part."""


@dataclass
class _Plan:
    """The tables and conditions of one statement, before they are written for a side."""

    base: str                                          # alias of the first table
    tables: dict = field(default_factory=dict)         # alias -> table name, as written
    own: dict = field(default_factory=dict)            # alias -> conditions that use only that table
    joins: dict = field(default_factory=dict)          # alias -> [(column, parent alias, parent key)], one sub-select each


@dataclass
class _Side:
    """How one side writes its tables. active(table) is added inside the sub-select on that table."""

    ref: object                  # function: table name -> the name written after FROM / IN (SELECT ... FROM ...)
    active: object = lambda table: None   # function: table name -> its Fivetran rule, or None


def _outside_quotes(text, change):
    """Apply change() to the parts of text outside quotes. Quoted text is kept as it is."""
    parts = re.split(r"('[^']*')", text)
    return "".join(part if i % 2 else change(part) for i, part in enumerate(parts))


def _masked(text):
    """The text with each quote's contents removed, so a keyword or a dot inside quotes is not read."""
    return LITERAL.sub("''", text)


def _split_and(text):
    """Split a WHERE clause at each AND that is outside quotes."""
    pieces, start = [], 0
    for match in re.finditer(r"'[^']*'|\band\b", text, re.IGNORECASE):
        if match.group(0).startswith("'"):
            continue
        pieces.append(text[start:match.start()])
        start = match.end()
    pieces.append(text[start:])
    return [piece.strip() for piece in pieces]


def _plan(statement) -> _Plan:
    """Read one count statement into a _Plan. Raises Refused with the reason."""
    # Whitespace is collapsed outside quotes only, so a literal such as 'a  b' keeps its spaces.
    text = _outside_quotes(statement.strip(), lambda s: re.sub(r"\s+", " ", s)).strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    if text.count("'") % 2:
        raise Refused("unbalanced quote")
    match = re.match(r"select\s+count\s*\(\s*\*\s*\)\s+from\s+(.+)$", text, re.IGNORECASE)
    if not match:
        raise Refused("only 'select count(*) from ...' statements are read")
    body = match.group(1)
    masked = _masked(body)
    if '"' in masked:
        raise Refused("quoted identifiers are not read")
    if re.search(r"(?<!:):[A-Za-z_]", masked):  # not a PostgreSQL cast (::date)
        raise Refused("a bind parameter such as :name has no value in the framework")
    if masked.count("(") != masked.count(")"):
        raise Refused("brackets do not balance")
    word = REFUSED_WORDS.search(masked)
    if word:
        raise Refused(f"'{word.group(0)}' is not read")

    parts = re.split(r"\s+where\s+", body, maxsplit=1, flags=re.IGNORECASE)
    from_text, where_text = parts[0], (parts[1] if len(parts) > 1 else None)
    join_parts = re.split(r"\s+(?:inner\s+)?join\s+", from_text, flags=re.IGNORECASE)

    base = TABLE.match(join_parts[0].strip())
    if not base:
        raise Refused(f"the table is not read: '{join_parts[0].strip()}'")
    alias = (base.group(2) or base.group(1)).lower()
    plan = _Plan(base=alias)
    plan.tables[alias] = base.group(1)
    plan.own[alias] = []

    for piece in join_parts[1:]:
        join = JOIN_ON.match(piece.strip())
        if not join:
            raise Refused(f"join not read: '{piece.strip()}'. Write it as: join <table> <alias> on <alias>.<column> = <alias>.<key>")
        new_table, new_alias = join.group(1), (join.group(2) or join.group(1)).lower()
        # Aliases are matched in lower case; column names are kept as written (SiteID stays SiteID).
        a_alias, a_col, b_alias, b_col = join.group(3).lower(), join.group(4), join.group(5).lower(), join.group(6)
        if new_alias in plan.tables:
            raise Refused(f"alias '{new_alias}' is used twice")
        # One side is the joined table's key column (id, SiteID, OwnerID ...); the other is a table already in the statement.
        if a_alias == new_alias and b_alias in plan.tables:
            old, column, key = b_alias, b_col, a_col
        elif b_alias == new_alias and a_alias in plan.tables:
            old, column, key = a_alias, a_col, b_col
        else:
            raise Refused(f"join '{piece.strip()}' must link a table already in the statement to a column of {new_table}")
        plan.tables[new_alias] = new_table
        plan.own[new_alias] = []
        plan.joins.setdefault(old, []).append((column, new_alias, key))

    for condition in (_split_and(where_text) if where_text else []):
        if not condition:
            raise Refused("an empty condition after WHERE or AND")
        masked = _masked(condition)
        if masked.count("(") != masked.count(")"):
            raise Refused(f"brackets do not balance in '{condition}'")
        used = {alias_name.lower() for alias_name, _ in QUALIFIED.findall(masked)}
        unknown = used - set(plan.tables)
        if unknown:
            raise Refused(f"'{sorted(unknown)[0]}' is not a table or alias in the statement: '{condition}'")
        if len(used) > 1:
            raise Refused(f"a condition uses two tables; write it as a join: '{condition}'")
        owner = used.pop() if used else plan.base
        # The alias is dropped: inside a sub-select the column belongs to that sub-select's table.
        plan.own[owner].append(_outside_quotes(
            condition, lambda s: re.sub(rf"\b{owner}\.(?=\w)", "", s, flags=re.IGNORECASE)))
    return plan


def _where(plan: _Plan, alias: str, side: _Side) -> list:
    """The conditions for one table: its own, then one sub-select for each join from it to a parent table."""
    parts = list(plan.own[alias])
    for column, parent, key in plan.joins.get(alias, []):
        inner = _where(plan, parent, side)
        if side.active(plan.tables[parent]):
            inner.append(side.active(plan.tables[parent]))
        sub = f"SELECT {key} FROM {side.ref(plan.tables[parent])}"
        if inner:
            sub += " WHERE " + " AND ".join(inner)
        parts.append(f"{column} IN ({sub})")
    return parts


def convert(statement, source_type, source_schema, target_database, target_schema, source_database=None, target_type="snowflake",
            target_modes=None):
    """(source_where, target_where) for one count statement. A side is None when the statement adds no condition.

    Raises Refused when the statement is not read. Tables without a schema are read in source_database.source_schema
    (source) and target_database.target_schema (Snowflake), as the rest of the generator does.
    """
    plan = _plan(statement)
    pg = RULES[source_type]
    # CHANGE: YAML generation (17/11/2026). A Fivetran source (Newbook) keeps only active rows in its sub-selects too.
    source = _Side(ref=lambda table: source_name(source_database, source_schema, table, pg),
                   active=lambda table: FIVETRAN_FILTER if pg.get("fivetran_source") else None)
    # Snowflake keeps history rows, so a sub-select reads only the active ones (the rule the generator uses for the base table).
    # ponytail: no check that the join and condition columns exist. A wrong column fails at the count with a SQL error.
    # CHANGE: YAML generation. Another target (target_type) is written as its own engine writes it, with no Fivetran rule.
    target = _Side(ref=lambda table: target_name(target_database, target_schema, table, target_type),
                   # CHANGE: YAML generation (02/12/2026). Each joined table's own fivetran_sync_mode (target_modes:
                   # {table: rule}); a table with no row is history.
                   active=lambda table: (target_modes or {}).get(table.lower(), FIVETRAN_FILTER) if target_type == "snowflake" else None)
    return _join(_where(plan, plan.base, source)), _join(_where(plan, plan.base, target))


def _join(parts):
    return " AND ".join(parts) if parts else None


def _header(name) -> str:
    """A header as matched: trimmed, lower case, without a trailing dot ("Historical Filter to apply." matches)."""
    return str(name).strip().lower().rstrip(".").strip() if name is not None else ""


def engine_of(name):
    """The db_rules.RULES key for an engine as a workbook writes it (the label or the key, any case), or None."""
    text = str(name or "").strip().lower()
    return next((key for key, rule in RULES.items() if text in (key, rule["label"].lower())), None)


def _sheet_rows(path):
    """({header: column}, [(row_number, values)]) of the first sheet with the table and location columns, or None."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            rows = sheet.iter_rows(values_only=True)
            header = [_header(name) for name in (next(rows, None) or ())]
            if TABLE_HEADER in header and all(name in header for name in REQUIRED_HEADERS):
                return {name: header.index(name) for name in header if name}, list(enumerate(rows, start=2))
        return None
    finally:
        workbook.close()


def _count_statement(text, table):
    """The cell as a count statement. The cell holds no 'select count(*) from' (the framework adds it), so the parser reads it as before.

    A cell whose text before the first join or where is not a table name (with an optional alias) holds only conditions on the row's table, so the table
    goes first: "created_at >= '2026-08-01'" becomes "<table> where created_at >= '2026-08-01'".
    """
    # CHANGE: YAML generation (02/12/2026). Standardised first: spaces and line breaks outside quotes become one space, so a
    # cell on one line reads like one written a clause per line. The table is the text before the first join or where.
    text = _outside_quotes(text.strip(), lambda s: re.sub(r"\s+", " ", s)).strip()
    if text.lower().startswith("select"):
        return text
    head = re.split(r"\s+(?:inner\s+)?join\s+|\s+where\s+", text, maxsplit=1, flags=re.IGNORECASE)[0]
    if re.match(r"where\b", text, re.IGNORECASE) or not TABLE.match(head):
        text = f"{table} where " + re.sub(r"^where\s+", "", text, flags=re.IGNORECASE)
    return "select count(*) from " + text


def read(source_type, run_type, folder=None, log=None) -> dict:
    """{table: Row} for every row of the layer's workbook (WORKBOOKS[source_type]), in workbook order.

    Raises ValueError naming the file (and row) when the layer has no workbook, the file or its sheet is missing, or a row is
    bad: an empty location column, a source_database that names an engine instead of a database, a target that is not Snowflake, or a
    target_database without {env}. run_type picks the filter column (FILTER_HEADERS). A table listed twice (in any case)
    keeps its first row.
    """
    log = log or logging.getLogger(__name__)
    label_of = RULES[source_type]["label"]
    name = WORKBOOKS.get(source_type)
    if name is None:
        raise ValueError(f"--layer_type {LAYER_OF.get(source_type, source_type)} has no master workbook: add <layer>_master.xlsx "
                         f"to {FOLDER} and the layer to filter_files.LAYERS")
    path = Path(folder or FOLDER) / name
    if not path.is_file():
        raise ValueError(f"the filter workbook for --layer_type {LAYER_OF.get(source_type, source_type)} is missing: {path}")
    sheet = _sheet_rows(path)
    if sheet is None:
        raise ValueError(f"{name} has no sheet with the columns {', '.join([TABLE_HEADER] + REQUIRED_HEADERS)}")
    position, rows = sheet
    old = [f"'{header}' (now {new})" for header, new in OLD_HEADERS.items() if header in position]
    if old:
        raise ValueError(f"{name} has the old column(s) {', '.join(old)}: rename the column and add its target twin")
    filter_at = [position.get(header) for header in FILTER_HEADERS[run_type]]
    for header, at in zip(FILTER_HEADERS[run_type], filter_at):
        if at is None:
            log.warning("Filter workbook %s has no '%s' column, so that side gets no %s filter", name, header, run_type)
    found, first = {}, {}
    locations = {}   # CHANGE: YAML generation (07/12/2026). Location cells compared in lower case: 'Edge' and 'edge' are one group.
    for number, values in rows:
        def cell(index):
            value = values[index] if index is not None and index < len(values) else None
            # CHANGE: YAML generation (07/12/2026). {ENV} or {Env} is written {env}, the one spelling the validators fill.
            return re.sub(r"\{env\}", ENV_PLACEHOLDER, str(value).strip(), flags=re.I) if value is not None and str(value).strip() else ""

        # CHANGE: YAML generation. Both names come from the row: Source Table Name (blank: the target name) and
        # Target Table Name. The row is keyed by the source name.
        target_table = cell(position[TABLE_HEADER])
        table = cell(position.get(SOURCE_TABLE_HEADER)) or target_table
        if not target_table:
            continue
        label = f"{name} row {number} ({table})"
        # CHANGE: YAML generation. The target engine is the row's target_application (any db_rules.RULES engine, by label or
        # key), not always Snowflake: CRM is compared against itself (MySQL CRM) until it has a Snowflake target. A schema cell
        # may be blank on a side whose engine has no schema level (two_part_names, MySQL): that side's database is used.
        target_type = engine_of(cell(position["target_application"]))
        source_schema = cell(position.get("source_schema"))
        if not source_schema and RULES[source_type].get("two_part_names"):
            source_schema = cell(position["source_database"])   # MySQL: the database is the schema
        target_schema = cell(position["target_schema"])
        if not target_schema and target_type and RULES[target_type].get("two_part_names"):
            target_schema = cell(position["target_database"])
        missing = ([column for column in REQUIRED_HEADERS if column != "target_schema" and not cell(position[column])]
                   + [column for column, value in (("source_schema", source_schema), ("target_schema", target_schema)) if not value])
        if missing:
            raise ValueError(f"{label}: {', '.join(missing)} is empty. Every row names where its table lives.")
        source_database = cell(position["source_database"])
        if engine_of(source_database):
            raise ValueError(f"{label}: source_database is {source_database!r}, an engine. Write the {label_of} database "
                             f"name (e.g. fms, DevT5000): the YAML names each table database.schema.table")
        if target_type is None:
            raise ValueError(f"{label}: target_application {cell(position['target_application'])!r} is not an engine. Write "
                             f"Snowflake, or another engine's label or key (e.g. MySQL CRM)")
        target_database = cell(position["target_database"])
        if target_type == "snowflake" and ENV_PLACEHOLDER not in target_database:
            raise ValueError(f"{label}: target_database {target_database!r} has no {ENV_PLACEHOLDER}, so every environment "
                             f"would be compared against that one database. Write it as {ENV_PLACEHOLDER}_<APPLICATION>_BRONZE")
        if table.lower() in first:
            log.warning("%s: the table is listed twice, so this row is not used (the first is %s)", label, first[table.lower()])
            continue
        first[table.lower()] = label
        location = Location(cell(position["source_application"]), source_type, source_database, source_schema,
                            target_database, target_schema, target_type)
        location = locations.setdefault(tuple(str(value).lower() for value in vars(location).values()), location)
        # The filter cells keep their line breaks (cell() would only trim them).
        statements = [str(values[at]) if at is not None and at < len(values) and values[at] is not None else ""
                      for at in filter_at]
        source_key, target_key = (names(cell(position.get(header))) for header in KEY_HEADERS)
        if source_key and target_key and source_key != target_key:
            raise ValueError(f"{label}: source_key_columns and target_key_columns name different columns; columns are "
                             f"paired by name, so both must name the same key")
        source_exclude, target_exclude = (set(names(cell(position.get(header)))) for header in EXCLUDE_HEADERS)
        rule = sync_mode_rule(cell(position.get(SYNC_MODE_HEADER)), label)
        load_type = cell(position.get(LOAD_TYPE_HEADER)).lower() or "incremental"
        if load_type not in ("incremental", "full"):
            raise ValueError(f"{label}: incremental_load_type {load_type!r} is not incremental or full")
        found[table] = Row(table, location, *statements, label,
                           *(cell(position.get(header)) for header in INCREMENTAL_HEADERS), target_table,
                           TableRule(source_key or target_key or None, source_exclude, target_exclude,
                                     set(names(cell(position.get(CASE_HEADER)))), rule),
                           cell(position.get(ACTIVE_HEADER)).lower() == "yes", load_type == "full")
    log.info("Filter workbook %s: %d table(s) for %s", name, len(found), label_of)
    return found


def schema_mapping(source_type, folder=None, log=None):
    """(datatype_map, precision_checks) from the layer workbook's type mapping sheet (SCHEMA_SHEETS), for the schema YAML.

    datatype_map      {source_data_type: target_data_type}, both in lower case: the validator lower-cases the catalogue's
                      DATA_TYPE before the lookup, so one key serves every spelling.
    precision_checks  {datetime | numeric | character: [source types]}, from the precision_check column (read in phase 2).
    Raises ValueError naming the file and row: no workbook, no sheet, a missing header, an empty source_data_type or
    target_data_type, or an unknown precision_check. A source type listed twice (in any case) keeps its first row.
    """
    log = log or logging.getLogger(__name__)
    name, sheet_name = WORKBOOKS.get(source_type), SCHEMA_SHEETS.get(source_type)
    if name is None or sheet_name is None:
        raise ValueError(f"--layer_type {LAYER_OF.get(source_type, source_type)} has no type mapping sheet: add it to filter_files.SCHEMA_SHEETS")
    path = Path(folder or FOLDER) / name
    if not path.is_file():
        raise ValueError(f"the filter workbook for --layer_type {LAYER_OF.get(source_type, source_type)} is missing: {path}")
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = next((ws for ws in workbook.worksheets if ws.title.strip().lower() == sheet_name.lower()), None)
        if sheet is None:
            raise ValueError(f"{name} has no sheet '{sheet_name}' (the source to Snowflake type mapping)")
        rows = sheet.iter_rows(values_only=True)
        header = [_header(cell) for cell in (next(rows, None) or ())]
        missing = [column for column in MAPPING_HEADERS if column not in header]
        if missing:
            raise ValueError(f"{name}, sheet '{sheet.title}': no {', '.join(missing)} column")
        at = {column: header.index(column) for column in MAPPING_HEADERS + ["precision_check"] if column in header}
        datatype_map, precision_checks, first = {}, {}, {}
        for number, values in enumerate(rows, start=2):
            def cell(column):
                index = at.get(column)
                value = values[index] if index is not None and index < len(values) else None
                return str(value).strip() if value is not None else ""

            source, target, check = cell("source_data_type"), cell("target_data_type").lower(), cell("precision_check").lower()
            if not (source or target or check):
                continue
            label = f"{name}, sheet '{sheet.title}' row {number}"
            if not source or not target:
                raise ValueError(f"{label}: source_data_type and target_data_type must both be filled; fill the empty cell "
                                 f"or clear the row")
            if check and check not in PRECISION_CHECKS:
                raise ValueError(f"{label}: precision_check is {check!r}; expected one of {', '.join(PRECISION_CHECKS)} or empty")
            if source.lower() in first:
                log.warning("%s: type %s is listed twice, so this row is not used (the first is row %d)",
                            label, source, first[source.lower()])
                continue
            first[source.lower()] = number
            # CHANGE: YAML generation (17/11/2026). Written in lower case, as the validator reads it, so 'TIMESTAMP_NTZ' and
            # 'timestamp_ntz' are one entry in the YAML, not two.
            datatype_map[source.lower()] = target
            if check:
                precision_checks.setdefault(check, []).append(source.lower())
    finally:
        workbook.close()
    if not datatype_map:
        raise ValueError(f"{name}, sheet '{sheet_name}' has no type mapping row, so no schema can be checked. Fill the sheet: "
                         f"one row per source data type, with source_data_type (as the source catalogue writes it, e.g. "
                         f"'character varying') and target_data_type (the Snowflake type, e.g. 'text'), under the header row")
    log.info("Type mapping %s / %s: %d type(s)", name, sheet_name, len(datatype_map))
    return datatype_map, precision_checks


def spelled(tables, rows) -> list:
    """tables as the workbook writes them: a name is matched without regard to case. A name not in rows is kept as typed."""
    names = {table.lower(): table for table in rows}
    return [names.get(str(table).lower(), table) for table in tables]


def _side(text, row, side, modes=None):
    """The condition one filter cell gives its own side (0 source, 1 target), or None. Raises ValueError (Refused) with the reason."""
    if not text.strip() or text.strip().lower() == "compare full":
        return None
    where = row.location
    statement = _count_statement(text, row.table)
    statement_table = BASE_TABLE.match(statement)
    allowed = {row.table.lower(), (row.target_table or row.table).lower()}
    if not statement_table or statement_table.group(1).lower() not in allowed:
        raise Refused(f"the {('source', 'target')[side]} filter is about "
                      f"'{statement_table.group(1) if statement_table else '?'}', not '{row.table}'")
    condition = convert(statement, where.source_type, where.source_schema, where.target_database, where.target_schema,
                        where.source_database, where.target_type, modes)[side]
    # CHANGE: YAML generation (07/12/2026). {env} allowed on both sides: a source database or schema may hold it too.
    return check_filter(condition, row.label, placeholders=True)


def filters(rows: dict, log=None, all_rows: dict = None) -> dict:
    """{table: (source_where, target_where)} from each row's filter cells; a table not in it (empty cells) is loaded in full.
    CHANGE: YAML generation. A refused cell maps the table to its Refused error, so the table FAILS."""
    log = log or logging.getLogger(__name__)
    found = {}
    # CHANGE: YAML generation (02/12/2026). Every row's sync-mode rule, by source and target name, for the join sub-selects.
    # CHANGE: YAML generation (11/12/2026). Modes from all_rows (every master row), so a joined table not requested keeps its mode.
    modes = {name.lower(): row.rule.target_active for row in (all_rows or rows).values()
             for name in (row.table, row.target_table or row.table)}
    for table, row in rows.items():
        try:
            source_where = _side(row.source_statement, row, 0, modes)
            target_where = _side(row.target_statement, row, 1, modes)
        except ValueError as exc:
            log.error("Filter refused, so the table FAILS: %s: %s", row.label, exc)
            found[table] = exc
            continue
        if bool(source_where) != bool(target_where):
            log.warning("%s: only the %s is filtered, so the two sides may hold different rows; fill the other filter cell "
                        "unless that side holds only those rows", row.label, "source" if source_where else "target")
        if source_where or target_where:
            found[table] = (source_where, target_where)
    log.info("Filter files: %d table filter(s) read, from %d workbook row(s)", len(found), len(rows))
    return found


if __name__ == "__main__":
    # Self-check, in the style of yaml_builder.py. Runs with no database and no workbook.
    args = ("postgres", "public", "DEV_EDGE_BRONZE", "STOREDGE_FMS_PUBLIC")

    # One join: the joined table becomes a sub-select on the foreign key. Own conditions come first.
    src, tgt = convert(
        "select count(*) from  general_ledger_line_items  j\njoin  facilities f on j.facility_id=f.id \n"
        "where f.company_id in (137,9088,501) and j.created_at >=  '2024-08-01';", *args)
    assert src == ("created_at >= '2024-08-01' AND facility_id IN "
                   '(SELECT id FROM "public"."facilities" WHERE company_id in (137,9088,501))'), src
    assert tgt == ("created_at >= '2024-08-01' AND facility_id IN "
                   '(SELECT id FROM DEV_EDGE_BRONZE."STOREDGE_FMS_PUBLIC"."FACILITIES" '
                   "WHERE company_id in (137,9088,501) AND _FIVETRAN_ACTIVE = TRUE)"), tgt

    # Chained joins: phone_numbers -> tenants -> facilities. Each level is a sub-select inside the one above.
    src, _ = convert(
        "select count(*) from phone_numbers  j join  tenants  t on j.owner_id=t.id join  facilities  f on t.facility_id=f.id "
        "where  j.owner_type in ( 'Tenant') and f.company_id in (137,9088,501)", *args)
    assert src == ("owner_type in ( 'Tenant') AND owner_id IN (SELECT id FROM \"public\".\"tenants\" WHERE "
                   'facility_id IN (SELECT id FROM "public"."facilities" WHERE company_id in (137,9088,501)))'), src

    # A plain condition on one table, and no filter at all.
    assert convert("select count(*) from account_balance_items   \nwhere   created_at >=  '2026-08-01';", *args)[0] \
        == "created_at >= '2026-08-01'"
    assert convert("select count(*) from invoiceable_items", *args) == (None, None)

    # A join with no condition on the joined table keeps the rows that have a parent (inner join).
    src, _ = convert("select count(*) from discount_plan_ledger_instances_line_items j join discount_plan_ledger_instances ss "
                     "on j.discount_plan_ledger_instance_id=ss.id where created_at >=  '2026-08-01';", *args)
    assert src == ("created_at >= '2026-08-01' AND discount_plan_ledger_instance_id IN "
                   '(SELECT id FROM "public"."discount_plan_ledger_instances")'), src

    # A join on a named key (SiteLink: Sites by SiteID, Owners by OwnerID). Column case is kept.
    src, tgt = convert("select count(*) from Units t join Sites s on t.SiteID = s.SiteID join Owners o on s.OwnerID = o.OwnerID "
                       "where o.sCorpCode in ('SLQA')", "mssql", "dbo", "{env}_SITELINK_BRONZE", "AWSDEV_DEVT5000_DBO")
    assert src == ("SiteID IN (SELECT SiteID FROM [dbo].[Sites] WHERE "
                   "OwnerID IN (SELECT OwnerID FROM [dbo].[Owners] WHERE sCorpCode in ('SLQA')))"), src
    assert tgt == ('SiteID IN (SELECT SiteID FROM {env}_SITELINK_BRONZE."AWSDEV_DEVT5000_DBO"."SITES" WHERE '
                   'OwnerID IN (SELECT OwnerID FROM {env}_SITELINK_BRONZE."AWSDEV_DEVT5000_DBO"."OWNERS" '
                   "WHERE sCorpCode in ('SLQA') AND _FIVETRAN_ACTIVE = TRUE) AND _FIVETRAN_ACTIVE = TRUE)"), tgt

    # Refused: each one names the reason. The table is then loaded in full.
    for bad in [
        "select count(*) from transactions  j join facilities f on j.facility_id=f.id where f.company_id in (137) "
        "and j.created_at >=  2025-08-01';",                                           # unbalanced quote (a typo in the workbook)
        "select count(*) from events j join facilities f on j.facility_id=f.id where f.company_id = 1 or j.created_at > '2025-01-01'",
        "select count(*) from events j left join facilities f on j.facility_id=f.id where f.company_id = 1",
        "select count(*) from events j join facilities f on j.facility_id=f.id where j.created_at > f.created_at",
        "select count(*) from events j join facilities f on j.facility_id=j.id where f.company_id = 1",  # does not reach f
        "delete from events where created_at > '2025-01-01'",
    ]:
        try:
            convert(bad, *args)
        except ValueError:
            continue
        raise AssertionError(f"must be refused: {bad}")

    # A comment marker is read through, and load() refuses it with check_filter(), as for any rules-workbook filter.
    try:
        check_filter(convert("select count(*) from events j where j.created_at > '2025-01-01' -- note", *args)[0], "x")
    except ValueError:
        pass
    else:
        raise AssertionError("-- must be refused by check_filter")

    # Literal text is not read as SQL: an 'or' or a dot inside quotes is kept.
    assert convert("select count(*) from events where status = 'x or y.z'", *args)[0] == "status = 'x or y.z'"

    # A workbook cell has no 'select count(*) from'; the framework adds it. A cell that starts with 'select' is kept.
    assert _count_statement("events j\njoin facilities f on j.facility_id=f.id\nwhere f.company_id in (137)", "events") \
        == "select count(*) from events j join facilities f on j.facility_id=f.id where f.company_id in (137)"
    assert _count_statement("select count(*) from events", "events") == "select count(*) from events"

    # A cell with only conditions (no table line, no join) is about the row's table, with or without a leading 'where'.
    assert _count_statement("created_at >= '2026-08-01'", "account_balance_items") \
        == "select count(*) from account_balance_items where created_at >= '2026-08-01'"
    assert _count_statement("where created_at >= '2026-08-01'", "account_balance_items") \
        == "select count(*) from account_balance_items where created_at >= '2026-08-01'"
    assert convert(_count_statement("created_at >= '2026-08-01'", "account_balance_items"), *args)[0] == "created_at >= '2026-08-01'"
    print("filter_files self-check passed")
