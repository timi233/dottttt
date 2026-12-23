"""Source-only disconnected history store. Not installed, not part of AssistantStore."""
from contextlib import closing, contextmanager
import sqlite3


# Dormant, disconnected recovery format. Neither old nor new versions of the
# live assistant read this text: titles/rows are NEVER inserted in their tables.
# Do not install this DDL on ordinary application startup or accept an archive
# as SQLite, executable content, history for a model, or an existing chat id.
_INERT_TABLE = "assistant_inert_history_v1"
_INERT_DDL = """CREATE TABLE assistant_inert_history_v1(
    slot INTEGER PRIMARY KEY NOT NULL CHECK(slot=1),
    document BLOB NOT NULL CHECK(typeof(document)='blob' AND length(document) BETWEEN 1 AND 1048576)
) WITHOUT ROWID"""


def _inert_no():
    raise ValueError("未能核对独立只读历史的完整来源或空白暂存库。")


def _inert_schema(db):
    return tuple(tuple(r) for r in db.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name LIMIT 129"))


def new_inert_history_staging():
    """Construct a genuinely new RAM-only database from trusted frozen DDL.

    The caller owns this disconnected connection. Never copy source pages into it.
    Use closing(), save_inert_history(), serialize() and deliberate new-target
    publication; this module never selects, opens or publishes a file.
    """
    from windows_ordinary_backup_schema import V3
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        for kind in ("table", "index", "trigger"):
            for typ, _, _, ddl in V3:
                if typ == kind and ddl is not None:
                    db.execute(ddl)
        if _inert_schema(db) != V3:
            _inert_no()
        db.commit()
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def _inert_transaction(db, *, write):
    """Only a dedicated offline connection. Never enter or commit caller work."""
    if (type(db) is not sqlite3.Connection or db.in_transaction
            or db.isolation_level is not None or db.text_factory is not str
            or (db.row_factory is not None and db.row_factory is not sqlite3.Row)):
        _inert_no()
    val = lambda sql: db.execute(sql).fetchone()[0]
    locations = {name: path for _, name, path in db.execute("PRAGMA database_list")}
    main = locations.get("main")
    if (main is None or set(locations) - {"main", "temp"} or locations.get("temp")
            or val("PRAGMA foreign_keys") != 1 or val("PRAGMA trusted_schema") != 0
            or val("PRAGMA writable_schema") != 0
            or db.execute("SELECT 1 FROM temp.sqlite_schema LIMIT 1").fetchone() is not None
            or (write and (main != "" or val("PRAGMA main.journal_mode") != "memory"
                            or val("PRAGMA query_only") != 0))
            or (not write and main and val("PRAGMA query_only") != 1)):
        _inert_no()
    cat = sqlite3.SQLITE_LIMIT_LENGTH
    old = db.getlimit(cat)
    # Bound even corrupt SQLite values before materializing them in Python.
    db.setlimit(cat, min(old, 1048576 + 65536))
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            if (not 0 < val("PRAGMA main.page_count") * val("PRAGMA main.page_size") <= 4 * 1048576
                    or val("PRAGMA main.freelist_count") != 0):
                _inert_no()
            yield
            if write:
                db.commit()
            else:
                db.rollback()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
    finally:
        db.setlimit(cat, old)


def _check_inert_shape(db, *, sealed):
    from windows_ordinary_backup_schema import V3
    wanted = V3 if not sealed else tuple(sorted((*V3, ("table", _INERT_TABLE, _INERT_TABLE, _INERT_DDL)),
                                                key=lambda item: (item[0], item[1])))
    if _inert_schema(db) != wanted:
        _inert_no()
    for typ, name, _, _ in V3:  # Only trusted product constants, no source identifiers.
        if typ == "table" and db.execute(f'SELECT 1 FROM main."{name}" LIMIT 1').fetchone() is not None:
            _inert_no()


def _inert_read_locked(db):
    from ordinary_history_archive import MAX_FILE_BYTES, decode_history, encode_history
    _check_inert_shape(db, sealed=True)
    # Validate cardinality/size before bringing a BLOB across the SQLite boundary.
    shape = tuple(tuple(r) for r in db.execute("""
        SELECT slot,typeof(document),length(document) FROM main.assistant_inert_history_v1 LIMIT 2"""))
    if (len(shape) != 1 or shape[0][:2] != (1, "blob")
            or not 1 <= shape[0][2] <= MAX_FILE_BYTES):
        _inert_no()
    data = db.execute("SELECT document FROM main.assistant_inert_history_v1 WHERE slot=1").fetchone()[0]
    title, rows = decode_history(data)
    if encode_history(title, rows) != data:
        _inert_no()
    return title, rows


def save_inert_history(db, data, *, confirmed=False):
    """Seal strict text into one brand-new isolated slot or fail atomically.

    The document is strictly decoded and re-encoded canonically. Only byte-exact
    fresh RAM staging from new_inert_history_staging() is admissible.
    """
    from ordinary_history_archive import decode_history, encode_history
    if confirmed is not True:
        _inert_no()
    title, rows = decode_history(data)
    canonical = encode_history(title, rows)
    with _inert_transaction(db, write=True):
        _check_inert_shape(db, sealed=False)
        with closing(new_inert_history_staging()) as blank:
            # Logical emptiness alone is insufficient: serialize() copies page
            # slack/free pages too, which can contain previously deleted text.
            if db.serialize(name="main") != blank.serialize(name="main"):
                _inert_no()
        db.execute(_INERT_DDL)
        db.execute("INSERT INTO main.assistant_inert_history_v1(slot,document) VALUES(1,?)", (canonical,))
        if _inert_read_locked(db) != (title, rows):
            _inert_no()


def read_inert_history(db):
    """Return only (title, ordered role/text pairs); never display or activate.

    A disk caller must open its own protected read-only connection, enabling
    FK, disabling trusted_schema and enabling query_only. This verifies the
    *contents*, not filesystem custody; no public route calls this function.
    """
    with _inert_transaction(db, write=False):
        return _inert_read_locked(db)
