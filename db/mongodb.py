# CHANGE: YAML generation (30/12/2026). New file: MongoDB connector (Websites, --layer_type bronze_mongo_websites).
# A query is {"collection": ..., "pipeline": [...]} in extended JSON; execute_query returns a DataFrame, like the SQL connectors.
import base64
import json
import re
from datetime import timezone
from decimal import Decimal, ROUND_HALF_UP
from db.base import Database
import pandas as pd
from bson import json_util
from pymongo import MongoClient

# The validators fill :start_time/:end_time as '<value>' (SQL quotes); inside {"$date": ...} that becomes an ISO string.
_WINDOW = re.compile(r"""("\$date"\s*:\s*)'([^']*)'""")
# check_freshness sends SQL: SELECT max(col) as max_date from <database>.<collection>
_MAX = re.compile(r"^\s*select\s+max\((\w+)\)\s+as\s+(\w+)\s+from\s+(?:\w+\.)*(\w+)\s*$", re.I)
# CHANGE: YAML generation (30/12/2026). The schema query (db_rules mongo_websites schema_query), answered from field_types.
_COLUMNS = re.compile(r"^\s*select\s+table_name,\s*column_name,\s*data_type\s+from\s+\S*information_schema\.columns\s+"
                      r"where\s+table_name\s*=\s*'([^']+)'\s*;?\s*$", re.I)


def _iso_utc(value):
    ts = pd.Timestamp(value)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def parse_query(query):
    """Returns (collection, pipeline) for a JSON pipeline or the freshness SQL."""
    m = _MAX.match(query)
    if m:
        col, alias, coll = m.groups()
        return coll, [{"$group": {"_id": None, alias: {"$max": f"${col}"}}}, {"$project": {"_id": 0}}]
    doc = json_util.loads(_WINDOW.sub(lambda w: f'{w.group(1)}"{_iso_utc(w.group(2))}"', query))
    return doc["collection"], doc["pipeline"]


# CHANGE: YAML generation (30/12/2026). Phase 2: values are made text here, as the Snowflake rules (db_rules) print them.
NULL_TOKEN, MISSING_IN_SOURCE = "<<NULL>>", "<<MISSING_IN_SOURCE>>"
_NUMBERS = {"int", "long", "double", "decimal"}


def _number(v):
    # Snowflake NUMBER is compared as {c}::FLOAT printed as text: 18 -> '18', 1.5 -> '1.5'.
    f = float(str(v))
    return str(int(f)) if f.is_integer() and abs(f) < 1e15 else repr(f)


_FORMAT = {
    "text": lambda v: str(v).strip(" "),
    "number": _number,
    "number_text": lambda v: str(v).strip() or NULL_TOKEN,   # '' lands in Snowflake NUMBER as NULL
    "integer": lambda v: str(int(v)),   # CHANGE: 30/12/2026. exact, as TO_VARCHAR on the Snowflake NUMBER
    "float": lambda v: f"{Decimal(str(v)).quantize(Decimal('0.000001'), ROUND_HALF_UP):f}",   # DECIMAL(38,6)
    "timestamp": lambda v: v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f"),
    "boolean": lambda v: "TRUE" if v else "FALSE",
    "json": lambda v: json.dumps(v, default=str, ensure_ascii=False),   # flattened by the validator (json_columns)
    "binary": lambda v: base64.b64encode(bytes(v)).decode(),          # Fivetran binaryRepresentation = Base64
}


def to_text(value, kind):
    """One value as compared text. A value the kind cannot read is kept as str, so it shows as a mismatch."""
    if value is None:
        return NULL_TOKEN
    try:
        return _FORMAT[kind](value)
    except (TypeError, ValueError, ArithmeticError, AttributeError):
        return str(value)


def merge_types(types):
    """One type for a field from its $type names: int+double -> double; one type kept; else mixed (compared as text)."""
    types = set(types) - {"null", "missing", "undefined"}
    if types and types <= _NUMBERS:
        return "double" if types & {"double", "decimal"} else "long"
    return types.pop() if len(types) == 1 else "mixed" if types else "null"


class MongoDB(Database):
    def __init__(self, uri, database):
        self.uri = uri
        self.database = database
        self._client = None

    def connect(self):
        if self._client is None:
            # tz_aware: dates come back as UTC-aware, so they subtract against Snowflake TIMESTAMP_TZ in check_freshness.
            self._client = MongoClient(self.uri, tz_aware=True)
        return self._client[self.database]

    def execute_query(self, query):
        schema = _COLUMNS.match(query)
        if schema:   # CHANGE: 30/12/2026. Schema validation: one row per field, as information_schema.columns gives it
            fields = self.field_types(schema.group(1))
            return pd.DataFrame([(schema.group(1), f, t) for f, t in fields], columns=["table_name", "column_name", "data_type"])
        collection, pipeline = parse_query(query)
        rows = list(self.connect()[collection].aggregate(pipeline, allowDiskUse=True))
        # CHANGE: YAML generation (30/12/2026). A generated data query lists its columns: [alias, field, kind], in order.
        columns = json.loads(query).get("columns") if query.lstrip().startswith("{") else None
        if columns:
            return pd.DataFrame({alias: [MISSING_IN_SOURCE if field is None else to_text(row.get(field), kind) for row in rows]
                                 for alias, field, kind in columns})
        if not rows and pipeline and "$count" in pipeline[-1]:   # $count on no document returns nothing, not 0
            return pd.DataFrame({pipeline[-1]["$count"]: [0]})
        return pd.DataFrame(rows)

    # CHANGE: YAML generation (30/12/2026). The catalogue reads db_rules makes for a document_store engine.
    def list_collections(self):
        return sorted(name for name in self.connect().list_collection_names() if not name.startswith("system."))

    def field_types(self, collection):
        """(field, type) for every top-level field of a collection, read from every document (the collections are small)."""
        # ponytail: full scan; add a $sample stage first if a collection with millions of documents is ever synced.
        pipeline = [{"$project": {"f": {"$objectToArray": "$$ROOT"}}}, {"$unwind": "$f"},
                    {"$group": {"_id": "$f.k", "t": {"$addToSet": {"$type": "$f.v"}}}}, {"$sort": {"_id": 1}}]
        rows = self.connect()[collection].aggregate(pipeline, allowDiskUse=True)
        fields = [(row["_id"], merge_types(row["t"])) for row in rows]
        if not fields and collection in self.list_collections():   # empty but there (workerConfigs): counted as 0, not missing
            fields = [("_id", "objectId")]
        return sorted(fields, key=lambda f: f[0] != "_id")   # _id first, as the key

    def close(self):
        if self._client is not None:
            self._client.close()
        self._client = None


if __name__ == "__main__":
    coll, pipe = parse_query("SELECT max(updatedAt) as max_date from voyager.pages")
    assert coll == "pages" and pipe[0]["$group"]["max_date"] == {"$max": "$updatedAt"}, pipe
    q = ('{"collection": "pages", "pipeline": [{"$match": {"updatedAt": '
         '{"$gte": {"$date": \'2026-12-30 10:00:00.123456+05:30\'}, "$lte": {"$date": \'2026-12-30 06:00:00\'}}}}]}')
    coll, pipe = parse_query(q)
    assert _COLUMNS.match("SELECT table_name, column_name, data_type FROM voyager.information_schema.columns "
                          "WHERE table_name = 'siteStyles'").group(1) == "siteStyles"
    rng = pipe[0]["$match"]["updatedAt"]
    assert coll == "pages", coll
    assert rng["$gte"].isoformat() == "2026-12-30T04:30:00.123000", rng
    assert rng["$lte"].isoformat() == "2026-12-30T06:00:00", rng
    # Value text, as the Snowflake rules print it.
    from datetime import datetime
    assert to_text(None, "text") == NULL_TOKEN and to_text(" a ", "text") == "a"
    assert to_text(1680502732095390, "integer") == "1680502732095390"
    assert to_text("", "number_text") == NULL_TOKEN and to_text("1269103607234026", "number_text") == "1269103607234026"
    assert to_text(18, "number") == "18" and to_text(1.5, "number") == "1.5"
    assert to_text(5, "float") == "5.000000" and to_text(0.0000005, "float") == "0.000001"
    assert to_text(datetime(2026, 1, 2, 3, 4, 5, 123000, tzinfo=timezone.utc), "timestamp") == "2026-01-02 03:04:05.123000"
    assert to_text(True, "boolean") == "TRUE" and to_text(b"hi", "binary") == "aGk="
    assert merge_types(["int", "double", "null"]) == "double" and merge_types(["objectId", "string"]) == "mixed"
    print("ok")
