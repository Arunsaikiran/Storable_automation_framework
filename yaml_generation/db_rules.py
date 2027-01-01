"""Rules for each database: how to read its catalogue, and how to write a value as text.

One block per database ENGINE in RULES, not per application. The generator uses the SOURCE block of the layer's engine
(filter_files.LAYERS: --layer_type bronze_postgres_edge uses "postgres"), and the TARGET block the workbook row names in
target_application (normally "snowflake"). The source can be Snowflake as well: the newbook_* blocks (see SOURCE_TYPES).

Where a table lives (application, schema, Snowflake database and schema) is not here: it is in the filter workbooks
(filter_files.py), one row per table. A new application on an engine that is already here needs only its workbook. A new
engine (MySQL, MongoDB) needs one block here, a connector in db/, and its layer in main.py.

What each key means
  label                 the engine's name: shown in messages, and the value of source_database in a filter workbook
  has_primary_keys      whether the catalogue has primary keys the generator can read
  fivetran_source       the SOURCE is itself a Fivetran-landed Snowflake schema (Newbook). Two things follow, both from
                        Fivetran history mode: the key is read with SHOW PRIMARY KEYS (Snowflake has no KEY_COLUMN_USAGE),
                        and the source keeps only active rows (_FIVETRAN_ACTIVE = TRUE), as a Snowflake target does.
                        The key Fivetran declares is ID + _FIVETRAN_START; the generator drops excluded columns from it.
  pg_catalog            read tables, columns and keys from pg_catalog, not information_schema (PostgreSQL only).
                        information_schema leaves out whatever the role cannot read, so a table would look missing.
  two_part_names        MySQL only: a database is its own schema, so a table is written schema.table and the database
                        name is left out (source_name() in yaml_builder.py). The workbook's source_schema is the MySQL database.
  quote                 how a name is quoted, as (open, close)
  text_type             the type a value is cast to, so both sides become text
  true, false           how TRUE and FALSE are written
  trim, timestamp, date SQL templates; {c} is replaced by the column
  boolean_types, timestamp_types, date_types, text_types, large_text_types, integer_types
                        type names as this database reports them
  integer, binary, geometry (with binary_types, geometry_types)
                        optional SQL templates for those kinds; without one the value is cast as it is
  boolean_follows_target an integer source column is compared as boolean where the target column is boolean (MySQL tinyint(1))
  refused_types         types that cannot be compared as text here. A data file for such a table is refused.
  schema_query          the catalogue query of the schema validation YAML (sourcequery / targetquery), today's text.
                        {schema} and {database} are filled from the table's filter workbook row (schema_query());
                        {table_name} is left for validators/schema_validation.py to fill per table.

Type names are compared in lower case, with lengths removed: "decimal(10,2)" is read as "decimal".
Values here are the best understanding of each dialect. Only PostgreSQL has been run on a live
database. The others must be checked on the real server before they are relied on (see the guide).
"""

import re

RULES = {
    "postgres": {
        "label": "PostgreSQL",
        "has_primary_keys": True,
        "pg_catalog": True,
        "quote": ('"', '"'),
        "text_type": "TEXT",
        "true": "true",
        "false": "false",
        "trim": "TRIM({c})",
        "timestamp": "TO_CHAR({c}, 'YYYY-MM-DD HH24:MI:SS.US')",
        "date": "TO_CHAR({c}, 'YYYY-MM-DD')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp without time zone", "timestamp with time zone"},
        "date_types": {"date"},
        "text_types": {"character varying", "character", "text"},
        "large_text_types": set(),
        "integer_types": {"integer", "bigint", "smallint"},
        "json_types": {"jsonb", "json", "hstore"},
        "array_json": "TO_JSON({c})",
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"real", "double precision"},
        # CHANGE: YAML generation (15/12/2026). >= 1e32 overflows NUMERIC(38,6) (units.height 4.567e141): write it as 4.567185e141.
        "float": ("CASE WHEN ABS({c}) >= 1e32 THEN CAST(CAST({c} / POWER(10, FLOOR(LOG(ABS({c})))) AS NUMERIC(38,6)) AS TEXT)"
                  " || 'e' || CAST(FLOOR(LOG(ABS({c}))) AS TEXT) ELSE CAST(CAST({c} AS NUMERIC(38,6)) AS TEXT) END"),
        "binary_types": {"bytea"},
        # CHANGE: YAML generation (03/12/2026). MD5 of the upper-case hex, as on Snowflake: a 10 KB bytea is 32 characters.
        "binary": "MD5(UPPER(ENCODE({c}, 'hex')))",
        "numeric_types":{'numeric'},
        "numeric":"TRIM_SCALE({c})::text",
        "refused_types": set(),
        "schema_query": (
            "SELECT\n"
            "table_name,column_name,data_type,character_maximum_length,character_octet_length,numeric_precision,"
            "numeric_precision_radix,numeric_scale,datetime_precision\n"
            "FROM {database}.information_schema.columns\n"
            "where table_schema = '{schema}' and table_name = '{table_name}'\n"
            "order by table_name,ordinal_position;"),
    },
    "mssql": {
        "label": "SQL Server",
        "catalogue_prefix": True,   # CHANGE: YAML generation (31/12/2026). Catalogue read through [<source_database>]., not the creds database.
        "has_primary_keys": True,
        "quote": ("[", "]"),
        "text_type": "NVARCHAR(MAX)",
        "true": "1",
        "false": "0",
        # LTRIM(RTRIM()) works on every SQL Server version. TRIM() needs SQL Server 2017 or later.
        "trim": "LTRIM(RTRIM({c}))",
        # FORMAT follows the login's language: a Thai login gets the Buddhist year (2568). The culture is pinned.
        "timestamp": "FORMAT({c}, 'yyyy-MM-dd HH:mm:ss.ffffff', 'en-US')",
        "date": "FORMAT({c}, 'yyyy-MM-dd', 'en-US')",
        "boolean_types": {"bit"},
        "timestamp_types": {"datetime", "datetime2", "smalldatetime"},
        "date_types": {"date"},
        "text_types": {"varchar", "nvarchar", "char", "nchar"},
        # text and ntext cannot be passed to TRIM(), so they are cast without trimming.
        "large_text_types": {"text", "ntext"},
        "integer_types": {"int", "bigint", "smallint", "tinyint"},
        "refused_types": {"timestamp"},
        "money_types": {"money"},
        "money": "CAST({c} AS DECIMAL(38,4))",
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"float", "real"},
        # CHANGE: YAML generation (30/12/2026). >= 1e32 overflows DECIMAL(38,6) (Molo reservations): mantissa 'e' exponent, as Snowflake.
        "float": ("CASE WHEN ABS({c}) >= 1e32 THEN CAST(CAST({c} / POWER(CAST(10 AS FLOAT), FLOOR(LOG10(ABS({c})))) AS DECIMAL(38,6))"
                  " AS NVARCHAR(50)) + 'e' + CAST(CAST(FLOOR(LOG10(ABS({c}))) AS INT) AS NVARCHAR(10))"
                  " ELSE CAST(CAST({c} AS DECIMAL(38,6)) AS NVARCHAR(50)) END"),
        "schema_query": (
            "SELECT\n"
            "TABLE_NAME AS table_name,\n"
            "COLUMN_NAME AS column_name,\n"
            "DATA_TYPE AS data_type,\n"
            "CHARACTER_MAXIMUM_LENGTH AS character_maximum_length,\n"
            "CHARACTER_OCTET_LENGTH AS character_octet_length,\n"
            "NUMERIC_PRECISION AS numeric_precision,\n"
            "NUMERIC_PRECISION_RADIX AS numeric_precision_radix,\n"
            "NUMERIC_SCALE AS numeric_scale,\n"
            "DATETIME_PRECISION AS datetime_precision\n"
            "FROM {database}.INFORMATION_SCHEMA.COLUMNS\n"
            "WHERE TABLE_SCHEMA = '{schema}'\n"
            "AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY TABLE_NAME,ORDINAL_POSITION;"),
    },
    # MySQL CRM (bronze_mysql_crm). A MySQL database is also its schema, so the names are schema.table. The key is the layer's,
    # so each MySQL application has its own creds block. ESS has its own block below (mysql_ess).
    "mysql_crm": {
        "label": "MySQL CRM",   # the workbook's target_application names it so
        "has_primary_keys": True,
        "two_part_names": True,
        "quote": ("`", "`"),
        "text_type": "CHAR",
        "true": "1",
        "false": "0",
        "trim": "TRIM({c})",
        "timestamp": "DATE_FORMAT({c}, '%Y-%m-%d %H:%i:%s.%f')",
        "date": "DATE_FORMAT({c}, '%Y-%m-%d')",
        "boolean_types": {"bit"},
        "timestamp_types": {"datetime", "timestamp"},
        "date_types": {"date"},
        "text_types": {"varchar", "char", "enum"},
        "large_text_types": {"text", "tinytext", "mediumtext", "longtext"},
        "integer_types": {"int", "bigint", "smallint", "mediumint", "tinyint"},
        "json_types": {"json"},
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"float", "double"},
        "float": "CAST({c} AS DECIMAL(38,6))",
        "refused_types": set(),
        # MySQL's COLUMNS has no NUMERIC_PRECISION_RADIX. The validator does not read it, so NULL is selected in its place.
        "schema_query": (
            "SELECT\n"
            "TABLE_NAME AS table_name,\n"
            "COLUMN_NAME AS column_name,\n"
            "DATA_TYPE AS data_type,\n"
            "CHARACTER_MAXIMUM_LENGTH AS character_maximum_length,\n"
            "CHARACTER_OCTET_LENGTH AS character_octet_length,\n"
            "NUMERIC_PRECISION AS numeric_precision,\n"
            "NULL AS numeric_precision_radix,\n"
            "NUMERIC_SCALE AS numeric_scale,\n"
            "DATETIME_PRECISION AS datetime_precision\n"
            "FROM INFORMATION_SCHEMA.COLUMNS\n"
            "WHERE TABLE_SCHEMA = '{schema}'\n"
            "AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY TABLE_NAME,ORDINAL_POSITION;"),
    },
    "mysql_ess": {
        "label": "MySQL ESS",   # the workbook's source_application / target_application names it so
        "has_primary_keys": True,
        "two_part_names": True,  # the ESS database (storageunitsoftware_development) is its schema
        "quote": ("`", "`"),
        "text_type": "CHAR",
        "true": "1",
        "false": "0",
        "trim": "TRIM({c})",
        "timestamp": "DATE_FORMAT({c}, '%Y-%m-%d %H:%i:%s.%f')",
        "date": "DATE_FORMAT({c}, '%Y-%m-%d')",
        "boolean_follows_target": True,
        "boolean_types": {"bit"},                                   # not used on ESS today
        "timestamp_types": {"datetime", "timestamp"},               # both used on ESS
        "date_types": {"date"},
        "text_types": {"varchar", "char", "enum", "set"},           # ESS uses varchar
        "large_text_types": {"text", "tinytext", "mediumtext", "longtext"},  # ESS uses text, mediumtext, longtext
        "integer_types": {"int", "bigint", "smallint", "mediumint","tinyint"},  # ESS uses int, bigint, tinyint
        "json_types": {"json"},                                     # used on ESS
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"float", "double"},
        "float": "CAST({c} AS DECIMAL(38,6))",
        "refused_types": set(),
        "schema_query": (
            "SELECT\n"
            "TABLE_NAME AS table_name,\n"
            "COLUMN_NAME AS column_name,\n"
            "DATA_TYPE AS data_type,\n"
            "CHARACTER_MAXIMUM_LENGTH AS character_maximum_length,\n"
            "CHARACTER_OCTET_LENGTH AS character_octet_length,\n"
            "NUMERIC_PRECISION AS numeric_precision,\n"
            "NULL AS numeric_precision_radix,\n"
            "NUMERIC_SCALE AS numeric_scale,\n"
            "DATETIME_PRECISION AS datetime_precision\n"
            "FROM INFORMATION_SCHEMA.COLUMNS\n"
            "WHERE TABLE_SCHEMA = '{schema}'\n"
            "AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY TABLE_NAME,ORDINAL_POSITION;"),
    },
    # Marketplace (bronze_mysql_marketplace). The sparefoot database is its schema. Own block so it can differ from ESS later.
    # Types checked on the server 2026-11-30; target side from Fivetran's MySQL mapping (docs/Data_Type_Mapping_Marketplace_2026-11-30.md).
    "mysql_marketplace": {
        "label": "MySQL Marketplace",
        "has_primary_keys": True,
        "two_part_names": True,
        "quote": ("`", "`"),
        "text_type": "CHAR",
        "true": "1",
        "false": "0",
        "trim": "TRIM({c})",
        # Zero dates (0000-00-00, allowed by the empty sql_mode) print as NULL: Fivetran loads them as NULL.
        "timestamp": "DATE_FORMAT(NULLIF({c}, 0), '%Y-%m-%d %H:%i:%s.%f')",
        "date": "DATE_FORMAT(NULLIF({c}, 0), '%Y-%m-%d')",
        # + 0 drops ZEROFILL padding (geo_ip_locations.postal_code prints 00000 as text); unsigned values stay exact.
        "integer": "({c} + 0)",
        # tinyint(1) is compared as TRUE/FALSE where Fivetran landed it as BOOLEAN (only 0/1 values), as a number otherwise.
        "boolean_follows_target": True,
        "boolean_types": {"bit"},
        "timestamp_types": {"datetime", "timestamp"},
        "date_types": {"date"},
        "text_types": {"varchar", "char", "enum", "set"},
        "large_text_types": {"text", "tinytext", "mediumtext", "longtext"},
        "integer_types": {"int", "bigint", "smallint", "mediumint", "tinyint"},
        "json_types": {"json"},
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"float", "double"},
        "float": "CAST({c} AS DECIMAL(38,6))",
        # Snowflake prints BINARY as upper-case hex, as HEX() does.
        "binary_types": {"binary", "varbinary"},
        "binary": "MD5(HEX({c}))",   # CHANGE: YAML generation (03/12/2026). Hashed, as on Snowflake
        # Fivetran lands spatial types as JSON (VARIANT): GeoJSON here, flattened on both sides like json.
        "geometry_types": {"geometry", "point", "linestring", "polygon", "multipoint", "multilinestring", "multipolygon",
                           "geometrycollection", "geomcollection"},
        "geometry": "ST_AsGeoJSON({c})",
        "refused_types": set(),
        # MySQL's COLUMNS has no NUMERIC_PRECISION_RADIX. The validator does not read it, so NULL is selected in its place.
        # tinyint(1) is reported as its own type, so the schema sheet can map it to boolean and tinyint to number.
        "schema_query": (
            "SELECT\n"
            "TABLE_NAME AS table_name,\n"
            "COLUMN_NAME AS column_name,\n"
            "CASE WHEN COLUMN_TYPE LIKE 'tinyint(1)%' THEN 'tinyint(1)' ELSE DATA_TYPE END AS data_type,\n"
            "CHARACTER_MAXIMUM_LENGTH AS character_maximum_length,\n"
            "CHARACTER_OCTET_LENGTH AS character_octet_length,\n"
            "NUMERIC_PRECISION AS numeric_precision,\n"
            "NULL AS numeric_precision_radix,\n"
            "NUMERIC_SCALE AS numeric_scale,\n"
            "DATETIME_PRECISION AS datetime_precision\n"
            "FROM INFORMATION_SCHEMA.COLUMNS\n"
            "WHERE TABLE_SCHEMA = '{schema}'\n"
            "AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY TABLE_NAME,ORDINAL_POSITION;"),
    },
    "athena": {
        "label": "Athena",
        # Athena tables have no primary key. Name the key in the master workbook row (key_columns).
        "has_primary_keys": False,
        "quote": ('"', '"'),
        "text_type": "VARCHAR",
        "true": "true",
        "false": "false",
        "trim": "TRIM({c})",
        "timestamp": "date_format({c}, '%Y-%m-%d %H:%i:%s.%f')",
        "date": "date_format({c}, '%Y-%m-%d')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp"},
        "date_types": {"date"},
        "text_types": {"varchar", "char"},
        "large_text_types": set(),
        "integer_types": {"integer", "bigint", "smallint", "tinyint"},
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"real", "double"},
        "float": "CAST({c} AS DECIMAL(38,6))",
        "refused_types": set(),
    },
    "redshift": {
        "label": "Redshift",
        "has_primary_keys": True,    # Redshift keys are informational; read them when they are defined
        "quote": ('"', '"'),
        # Without a length, Redshift's CAST gives VARCHAR(256) and cuts longer text. 65535 is the maximum.
        "text_type": "VARCHAR(65535)",
        "true": "true",
        "false": "false",
        "trim": "TRIM({c})",
        "timestamp": "TO_CHAR({c}, 'YYYY-MM-DD HH24:MI:SS.US')",
        "date": "TO_CHAR({c}, 'YYYY-MM-DD')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp without time zone", "timestamp with time zone"},
        "date_types": {"date"},
        "text_types": {"character varying", "character", "text"},
        "large_text_types": set(),
        "integer_types": {"integer", "bigint", "smallint"},
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"real", "double precision"},
        "float": "CAST({c} AS NUMERIC(38,6))",
        "refused_types": set(),
    },
    # The target. Always Snowflake for now.
    "snowflake": {
        "label": "Snowflake",
        "has_primary_keys": False,   # the target is only read for its column names
        "quote": ('"', '"'),
        "text_type": "STRING",
        "true": "TRUE",
        "false": "FALSE",
        "trim": "TRIM({c})",
        "timestamp": "TO_VARCHAR({c}, 'YYYY-MM-DD HH24:MI:SS.FF6')",
        "date": "TO_VARCHAR({c}, 'YYYY-MM-DD')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp_ntz", "timestamp_ltz", "timestamp_tz"},
        "date_types": {"date"},
        "text_types": {"text", "varchar"},
        "large_text_types": set(),
        "numeric_types": {"number"},
        # CHANGE: YAML generation (03/12/2026). MD5 of upper-case hex, whatever the session's BINARY_OUTPUT_FORMAT.
        "binary_types": {"binary"},
        "binary": "MD5(TO_VARCHAR({c}, 'HEX'))",
        "numeric":"{c}::FLOAT",
        # CHANGE: YAML generation (30/12/2026). Exact integer text, used only for a MongoDB int or long (yaml_builder.mongo_kind).
        "integer": "TO_VARCHAR({c})",
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals, as every source writes them.
        "float_types": {"float"},
        # CHANGE: YAML generation (15/12/2026). >= 1e32 overflows NUMBER(38,6): written as 4.567185e141, as on PostgreSQL.
        "float": ("CASE WHEN ABS({c}) >= 1e32 THEN CAST(CAST({c} / POWER(10, FLOOR(LOG(10, ABS({c})))) AS NUMBER(38,6)) AS STRING)"
                  " || 'e' || CAST(FLOOR(LOG(10, ABS({c}))) AS STRING) ELSE CAST(CAST({c} AS NUMBER(38,6)) AS STRING) END"),
        "refused_types": set(),
        "schema_query": (
            "SELECT\n"
            "table_name,column_name,data_type,character_maximum_length,character_octet_length,numeric_precision,"
            "numeric_precision_radix,numeric_scale,datetime_precision\n"
            "FROM {database}.information_schema.columns\n"
            "WHERE TABLE_CATALOG = '{database}' AND table_schema = '{schema}' AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY table_name, ordinal_position;"),
    },

    "newbook": {
        "label": "Newbook",
        "catalogue_prefix": True,   # CHANGE: YAML generation (16/11/2026). a Snowflake source: list tables/columns via <database>.INFORMATION_SCHEMA
        "has_primary_keys": True,
        "fivetran_source": True,
        "quote": ('"', '"'),
        "text_type": "STRING",
        "true": "TRUE",
        "false": "FALSE",
        "trim": "TRIM({c})",
        "timestamp": "TO_VARCHAR({c}, 'YYYY-MM-DD HH24:MI:SS.FF6')",
        "date": "TO_VARCHAR({c}, 'YYYY-MM-DD')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp_ntz", "timestamp_ltz", "timestamp_tz"},
        "date_types": {"date"},
        "text_types": {"text", "varchar"},
        "large_text_types": set(),
        "integer_types": {"number"},
        # CHANGE: YAML generation (03/12/2026). MD5 of upper-case hex, whatever the session's BINARY_OUTPUT_FORMAT.
        "binary_types": {"binary"},
        "binary": "MD5(TO_VARCHAR({c}, 'HEX'))",
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals, as every source writes them.
        "float_types": {"float"},
        "float": "CAST({c} AS NUMBER(38,6))",
        "refused_types": set(),
        "schema_query": (
            "SELECT\n"
            "table_name,column_name,data_type,character_maximum_length,character_octet_length,numeric_precision,"
            "numeric_precision_radix,numeric_scale,datetime_precision\n"
            "FROM {database}.information_schema.columns\n"
            "WHERE TABLE_CATALOG = '{database}' AND table_schema = '{schema}' AND TABLE_NAME = '{table_name}'\n"
            "ORDER BY table_name, ordinal_position;"),
    },
    "postgres_websites": {
        "label": "PostgreSQL Websites",
        "has_primary_keys": True,
        "pg_catalog": True,
        "quote": ('"', '"'),
        "text_type": "TEXT",
        "true": "true",
        "false": "false",
        "trim": "TRIM({c})",
        "timestamp": "TO_CHAR({c}, 'YYYY-MM-DD HH24:MI:SS.US')",
        "date": "TO_CHAR({c}, 'YYYY-MM-DD')",
        "boolean_types": {"boolean"},
        "timestamp_types": {"timestamp without time zone", "timestamp with time zone"},
        "date_types": {"date"},
        "text_types": {"character varying", "character", "text"},
        "large_text_types": set(),
        "integer_types": {"integer", "bigint", "smallint"},
        "json_types": {"jsonb", "json", "hstore"},
        "array_json": "TO_JSON({c})",
        # CHANGE: YAML generation (09/12/2026). Floats as fixed 6 decimals on both sides: 6.1 and 6.099999905 match.
        "float_types": {"real", "double precision"},
        "float": "CAST({c} AS NUMERIC(38,6))",
        "binary_types": {"bytea"},
        # CHANGE: YAML generation (03/12/2026). MD5 of the upper-case hex, as on Snowflake: a 10 KB bytea is 32 characters.
        "binary": "MD5(UPPER(ENCODE({c}, 'hex')))",
        "numeric_types":{'numeric'},
        "numeric":"TRIM_SCALE({c})::text",
        "refused_types": set(),
        "schema_query": (
            "SELECT\n"
            "table_name,column_name,data_type,character_maximum_length,character_octet_length,numeric_precision,"
            "numeric_precision_radix,numeric_scale,datetime_precision\n"
            "FROM {database}.information_schema.columns\n"
            "where table_schema = '{schema}' and table_name = '{table_name}'\n"
            "order by table_name,ordinal_position;"),
    },
}

# CHANGE: YAML generation. Newbook split into one layer per Snowflake schema (bronze_newbook_common, _corporation, _instances,
# _login), each with its own workbook. Same engine as "newbook"; only the label differs, so the log and engine_of() tell them apart.
for _app in ("common", "corporation", "instances", "login"):
    RULES[f"newbook_{_app}"] = {**RULES["newbook"], "label": f"Newbook {_app.title()}"}

# CHANGE: YAML generation (04/12/2026). Molo (bronze_mssql_molo) is SQL Server like SiteLink: same rules, its own label.
# The database name molo-web has a hyphen, so the schema query brackets it.
RULES["mssql_molo"] = {**RULES["mssql"], "label": "SQL Server Molo",
                       "schema_query": RULES["mssql"]["schema_query"].replace("FROM {database}.", "FROM [{database}].")}

# CHANGE: YAML generation (30/12/2026). Websites MongoDB (bronze_mongo_websites). No SQL: document_store makes the generator
# read the catalogue from the connector and write a JSON pipeline (yaml_builder.mongo_query); db/mongodb.py makes the values text.
# Types are $type names (lower case). loose_names: companyId matches COMPANY_ID (lower case, underscores removed).
RULES["mongo_websites"] = {
    "label": "MongoDB Websites",
    "document_store": True,
    "loose_names": True,
    "two_part_names": True,   # the database is its schema; the workbook's source_schema may be blank
    "has_primary_keys": True,  # always _id
    "quote": ('"', '"'),
    "text_type": "STRING",
    "boolean_types": {"bool"},
    "timestamp_types": {"date"},
    "date_types": set(),
    "text_types": {"string", "objectid"},
    "large_text_types": set(),
    "integer_types": {"int", "long"},
    "float_types": {"double", "decimal"},
    "json_types": {"object", "array"},
    "binary_types": {"bindata"},
    "refused_types": set(),
    # CHANGE: YAML generation (30/12/2026). Not run as SQL: db/mongodb.py reads this form as the collection's field types.
    "schema_query": "SELECT table_name, column_name, data_type FROM {database}.information_schema.columns WHERE table_name = '{table_name}'",
}

# CHANGE: YAML generation (25/11/2026). Excluded columns (Fivetran, uts) are no longer here: each master row names them per side.

# The engine keys a layer may use as its SOURCE (filter_files.LAYERS). A source can be Snowflake too: the newbook_* keys are
# Snowflake sources (Fivetran-landed). A new Snowflake source gets its own key, a copy of the "newbook" block (fivetran_source,
# catalogue_prefix), never "snowflake" itself: that block is the target's (no keys read, catalogue through the target database).
# The target is not listed here: each workbook row names it (target_application), Snowflake or another engine (CRM: MySQL CRM).
SOURCE_TYPES = ["postgres", "mssql", "mssql_molo", "athena", "redshift", "mysql_crm", "mysql_ess", "mysql_marketplace",
                "newbook_common", "newbook_corporation", "newbook_instances", "newbook_login","postgres_websites",
                "mongo_websites"]  # CHANGE: YAML generation (30/12/2026)

# Lengths and precisions in a type name, e.g. "(10,2)" or "(3)".
_LENGTH = re.compile(r"\(\s*\d+\s*(,\s*\d+\s*)?\)")


def normalize_type(dtype) -> str:
    """'DECIMAL(10,2)' -> 'decimal'; 'timestamp(3) without time zone' -> 'timestamp without time zone'."""
    return " ".join(_LENGTH.sub("", dtype or "").lower().split())


def kind_of(dtype, rules) -> str:
    """One of: boolean, timestamp, date, text, large_text, integer, json, array, money, float, binary, geometry, other.

    'json' columns are cast to text as they are, and the validator flattens them (json_columns in the YAML).
    'other' columns have no format rule. They are cast to text as they are, and the header warns about them.
    """
    t = normalize_type(dtype)
    if t in rules["boolean_types"]:
        return "boolean"
    if t in rules["timestamp_types"]:
        return "timestamp"
    if t in rules["date_types"]:
        return "date"
    if t in rules["text_types"]:
        return "text"
    if t in rules["large_text_types"]:
        return "large_text"
    if t in rules.get("json_types", set()):
        return "json"
    if t.endswith("[]") and "array_json" in rules:   # an array, written as JSON and flattened like json
        return "array"
    if t in rules.get("money_types", set()):   # CHANGE: only SQL Server defines money_types
        return "money"
    if t in rules.get("float_types", set()):   # CHANGE: YAML generation (09/12/2026). fixed 6 decimals
        return "float"
    if t in rules.get("binary_types", set()):   # PostgreSQL and MySQL Marketplace define binary_types
        return "binary"
    if t in rules.get("geometry_types", set()):   # only MySQL Marketplace: GeoJSON, flattened like json
        return "geometry"
    if t in rules.get("numeric_types", set()):
        return "numeric"
    return "other"


def quote(name, rules) -> str:
    """Quote a name exactly as the database spells it, so reserved words such as "order" still work."""
    open_, close = rules["quote"]
    return open_ + name.replace(close, close + close) + close


def _lit(value) -> str:
    """A SQL string literal. Names come from the database's own catalogue or the filter workbooks, so quotes are doubled."""
    return "'" + str(value).replace("'", "''") + "'"


def _pg_catalog(rules) -> bool:
    """True for PostgreSQL, whose tables, columns and keys are read from pg_catalog (see the rules block above)."""
    return bool(rules and rules.get("pg_catalog"))


def schema_query(rules, schema, database=None) -> str:
    """The schema validation query for one engine, at one location. {table_name} is kept for the validator to fill.

    Raises ValueError for an engine with no schema_query (Athena, Redshift: no schema validation YAML yet).
    """
    if "schema_query" not in rules:
        raise ValueError(f"{rules['label']} has no schema_query in db_rules.RULES, so no schema validation YAML can be written")
    return rules["schema_query"].replace("{schema}", schema).replace("{database}", database or "")


def list_tables(db, schema, prefix="", rules=None):
    """Base table names in one schema, sorted. Used by --tables all."""
    if rules and rules.get("document_store"):   # CHANGE: YAML generation (30/12/2026). MongoDB: the collections
        return db.list_collections()
    if _pg_catalog(rules):
        sql = (
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = {_lit(schema)} AND c.relkind IN ('r', 'p') ORDER BY c.relname"
        )
    else:
        sql = (
            f"SELECT table_name FROM {prefix}INFORMATION_SCHEMA.TABLES "
            f"WHERE table_schema = {_lit(schema)} AND table_type = 'BASE TABLE' "
            f"ORDER BY table_name"
        )
    return [row[0] for row in db.execute_query(sql).values.tolist()]


def list_columns(db, schema, table, prefix="", rules=None):
    """(column_name, data_type) pairs in column order. An empty list means the table does not exist.

    Read by position, not by name: PostgreSQL returns lower-case column names, Snowflake and SQL Server upper case.
    PostgreSQL types are read as format_type() prints them (lengths are removed by normalize_type).
    """
    if rules and rules.get("document_store"):   # CHANGE: YAML generation (30/12/2026). MongoDB: fields read from the documents
        return db.field_types(table)
    if _pg_catalog(rules):
        sql = (
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) "
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = {_lit(schema)} AND c.relname = {_lit(table)} "
            "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"
        )
    else:
        sql = (
            f"SELECT column_name, data_type FROM {prefix}INFORMATION_SCHEMA.COLUMNS "
            f"WHERE table_schema = {_lit(schema)} AND table_name = {_lit(table)} "
            f"ORDER BY ordinal_position"
        )
    return [(name, dtype) for name, dtype in db.execute_query(sql).values.tolist()]


# Keys of a whole Snowflake schema, read once per run: one SHOW PRIMARY KEYS instead of one query per table (Instances has 492).
# ponytail: kept for the life of the process; a key changed in Snowflake mid-run is seen on the next run.
_SCHEMA_KEYS = {}


def _snowflake_keys(db, schema, table, prefix) -> list:
    """Key columns of one table from SHOW PRIMARY KEYS IN SCHEMA <prefix><schema>, in key order. Table names ignore case."""
    cache = (id(db), prefix, schema.lower())
    if cache not in _SCHEMA_KEYS:
        frame = db.execute_query(f"SHOW PRIMARY KEYS IN SCHEMA {prefix}{schema}")
        frame.columns = [str(c).lower() for c in frame.columns]
        keys = {}
        for row in (frame.sort_values("key_sequence").itertuples() if len(frame) else []):
            keys.setdefault(str(row.table_name).lower(), []).append(row.column_name)
        _SCHEMA_KEYS[cache] = keys
    return _SCHEMA_KEYS[cache].get(table.lower(), [])


def primary_key_columns(db, schema, table, rules, prefix="") -> list:
    """Primary-key column names in key order. Empty when there is no key, or the database has none to read.

    CHANGE: YAML generation (17/11/2026). A fivetran_source (Newbook, a Snowflake source) is read with SHOW PRIMARY KEYS in
    its own database (prefix "<database>."), which includes _FIVETRAN_START: the caller drops excluded columns from the key.

    PostgreSQL is read from pg_catalog, like the tables and columns. information_schema leaves out a constraint the
    role cannot see, so a table with a real key was reported as having none (seen on the dev database: units_pkey).
    """
    if not rules["has_primary_keys"]:
        return []
    if rules.get("document_store"):   # CHANGE: YAML generation (30/12/2026). MongoDB: always _id
        return ["_id"]
    if rules.get("fivetran_source"):
        return _snowflake_keys(db, schema, table, prefix)
    if _pg_catalog(rules):
        sql = (
            "SELECT a.attname "
            "FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey) "
            f"WHERE n.nspname = {_lit(schema)} AND c.relname = {_lit(table)} AND i.indisprimary "
            "ORDER BY array_position(i.indkey::int2[], a.attnum)"
        )
    else:
        sql = (
            "SELECT kcu.column_name "
            f"FROM {prefix}INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc "   # CHANGE: YAML generation (31/12/2026). prefix: source database
            f"JOIN {prefix}INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu "
            "ON kcu.constraint_name = tc.constraint_name "
            "AND kcu.table_schema = tc.table_schema AND kcu.table_name = tc.table_name "
            "WHERE tc.constraint_type = 'PRIMARY KEY' "
            f"AND tc.table_schema = {_lit(schema)} AND tc.table_name = {_lit(table)} "
            "ORDER BY kcu.ordinal_position"
        )
    return [row[0] for row in db.execute_query(sql).values.tolist()]
