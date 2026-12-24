"""Opt-in portable evidence, NOT Windows/NTFS acceptance or a pin update.

Run from a reviewed checkout:
  python -B -m evidence.desktop.check_registered_first_write_portable HISTORICAL_PRE_DIR
HISTORICAL_PRE_DIR holds the two exact PRE blobs already named in run_candidate.
No fetch, package, model, network, device, or existing workspace is used here.
The historical source is staged with its original full pins. A separate,
unreviewed *current-source scratch* seam is used for comparison only; it cannot
be passed to the original Windows runner or change that runner's authorization.
"""
from contextlib import ExitStack, closing
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from assistant_store import AssistantStore
from server import Workbench, MarkdownActions
from evidence.desktop.registered_first_write import run_candidate as runner

CATALOG = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
CANDIDATE_NAME = "mobile_windows_ordinary_connection_candidate.py"
CONNECT = sqlite3.connect
# Independent Python process (not another handle in the same process) must
# contend for actual SQLite writer locks. All names originate in our temp dir.
CHILD = r"""
import json, sqlite3, sys
from pathlib import Path
result=[]
for name in sys.argv[1:]:
    with sqlite3.connect(Path(name).as_uri()+"?mode=rw", uri=True, isolation_level=None, timeout=0) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            lock=exc.sqlite_errorcode
        else:
            db.rollback();lock=sqlite3.SQLITE_OK
        schema=db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
        result.append([lock,schema])
    db.close()
print(json.dumps(result,ensure_ascii=True))
"""


def require(condition, label):
    if not condition:
        raise AssertionError(label)


def forbidden(*_args, **_kwargs):
    raise AssertionError("network, local worker and model disabled in portable evidence")


def closed(db):
    try:
        _ = db.in_transaction
    except sqlite3.ProgrammingError:
        return True
    return False


def schema(db):
    return tuple(tuple(row) for row in db.execute(CATALOG))


def external(*paths):
    child = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", CHILD,
                            *map(str, paths)], capture_output=True, text=True, timeout=5, check=True)
    return [(lock, tuple(tuple(row) for row in rows)) for lock, rows in json.loads(child.stdout)]


def no_sidecars(path, *, in_transaction=False):
    allowed = ("-wal", "-shm") if in_transaction else ("-wal", "-shm", "-journal")
    require(not any(Path(str(path)+suffix).exists() for suffix in allowed),
            "unexpected SQLite sidecars")


def identity(path, expected):
    # Portable observed file identity only. An fd on POSIX does not confer
    # Windows no-delete custody or prove any SQLite VFS native handle.
    observed = path.stat()
    require((observed.st_dev, observed.st_ino) == expected, "scratch database identity changed")


def files(root):
    root.mkdir(mode=0o700)
    app, lease = root/"app.sqlite", root/"app.sqlite.service-lock"
    for path in (app, lease):
        path.touch(exist_ok=False)
    with closing(CONNECT(lease, isolation_level=None, timeout=0)) as db:
        require(db.execute("PRAGMA journal_mode").fetchone()==("delete",), "lease not DELETE")
        # Historical fixture intentionally preformats the lease only.
        db.execute("PRAGMA main.user_version=0")
        require(db.execute("PRAGMA main.page_count").fetchone()==(1,), "lease not preformatted")
        require(schema(db)==(), "lease schema exists")
    require(app.stat().st_size==0, "app was not empty")
    no_sidecars(app);no_sidecars(lease)
    ids = tuple((path.stat().st_dev,path.stat().st_ino) for path in (app,lease))
    return app,lease,ids


def stage_historical(pre, overlay):
    # Use the existing PRE/POST verification exactly, on historical files.
    # This does NOT change any saved pins or call the original Win runner.
    with patch.object(runner, "ROOT", pre):
        runner.stage(overlay)


def stage_current(overlay):
    # Separate scratch composition, explicitly NOT historical-post verified.
    # The *unchanged* helper and exact seam still must match original pins.
    patch_bytes = runner.normalized(runner.HERE/"seams.patch")
    from hashlib import sha256
    require(sha256(patch_bytes).hexdigest()=="65ab3fd00e3332d1baecde7cf85684e11047806ae4ab639e4a32c70c8d6e9192",
            "historical seam changed")
    for name in runner.PRE:
        (overlay/name).write_bytes(runner.normalized(runner.ROOT/name))
    (overlay/"seams.patch").write_bytes(patch_bytes)
    cmd=["git","-c","core.autocrlf=false","apply","--no-index","--whitespace=error"]
    subprocess.run([*cmd,"--check","seams.patch"],cwd=overlay,check=True)
    subprocess.run([*cmd,"seams.patch"],cwd=overlay,check=True)
    require(runner.blob((overlay/CANDIDATE_NAME).read_bytes())==runner.POST[CANDIDATE_NAME],
            "current experimental scratch altered the original candidate helper")


def load(name, path):
    spec=spec_from_file_location(name,path)
    module=module_from_spec(spec)
    spec.loader.exec_module(module)
    require(Path(module.__file__).resolve()==path,"wrong module origin")
    return module


def initializer(overlay, label):
    # Only the pinned/reviewed pure-local AssistantStore module and its
    # original helper. No old server.py import into today's API/runtime.
    store=load(label+"_store",overlay/"assistant_store.py")
    with patch.dict(sys.modules,{"assistant_store":store}):
        helper=load(label+"_helper",overlay/CANDIDATE_NAME)
    require(helper.AssistantStore is store.AssistantStore,"helper imported wrong store")
    return helper._initialize_registered_connection


class Authorize:
    """Real sqlite3 authorizer; failure is deliberate and exact."""
    def __init__(self, db, owner, app, lease, ids, deny):
        self.db,self.owner,self.app,self.lease,self.ids,self.deny=db,owner,app,lease,ids,deny
        self.tables=[];self.events=[];self.failures=[]
    def __call__(self, action, name, column, database, trigger):
        table=action==sqlite3.SQLITE_CREATE_TABLE
        commit=action==sqlite3.SQLITE_TRANSACTION and name=="COMMIT"
        if not (table or commit): return sqlite3.SQLITE_OK
        if table: self.tables.append(name)
        # Observe before the first (schema-free), late and commit boundary.
        if not (name in ("assistant_task_alerts","assistant_drafts") or commit):
            return sqlite3.SQLITE_OK
        try:
            require(not table or (database=="main" and trigger is None), "non-main DDL")
            require(self.db.in_transaction and self.owner.in_transaction, "lost exact transaction or owner")
            [(app_lock,app_rows),(lease_lock,lease_rows)]=external(self.app,self.lease)
            require(app_lock==sqlite3.SQLITE_BUSY and lease_lock==sqlite3.SQLITE_BUSY,
                    "independent process did not observe both protected writer locks")
            require(app_rows==lease_rows==(), "partial schema externally visible before commit")
            for p,i in zip((self.app,self.lease),self.ids): identity(p,i)
            no_sidecars(self.app,in_transaction=True); no_sidecars(self.lease)
            journal=Path(str(self.app)+"-journal").exists()
            if name=="assistant_drafts" or commit:require(journal,"late real rollback journal not observed")
            self.events.append((name,journal))
            return sqlite3.SQLITE_DENY if self.deny==name else sqlite3.SQLITE_OK
        except BaseException as exc:
            self.failures.append(exc)
            return sqlite3.SQLITE_DENY


def exercise_registered(init, root, *, deny=None):
    app,lease,ids=files(root)
    owner=CONNECT(lease,isolation_level=None,timeout=0)
    registered=CONNECT(app,isolation_level=None,timeout=0)
    try:
        owner.execute("BEGIN IMMEDIATE")
        observer=Authorize(registered,owner,app,lease,ids,deny)
        registered.set_authorizer(observer)
        # No implicit SQLite open is allowed in the actual historical helper.
        with patch.object(sqlite3,"connect",side_effect=forbidden):
            try:
                bound=init(registered,confirmed=True)
            except sqlite3.DatabaseError as error:
                if observer.failures: raise AssertionError("observation failed") from observer.failures[0]
                require(deny is not None and error.sqlite_errorcode==sqlite3.SQLITE_AUTH,
                        "unrelated candidate error")
                require(not closed(registered) and not registered.in_transaction,
                        "failed registered writer not rolled back and caller-owned")
                require(registered.row_factory is None and schema(registered)==(),
                        "first DDL failure left data/schema")
                require(observer.events[-1][0]==deny,"wrong denial boundary")
                require(external(app,lease)==[(sqlite3.SQLITE_OK,()),(sqlite3.SQLITE_BUSY,())],
                        "failed candidate retained writer or released lease")
                no_sidecars(app);no_sidecars(lease)
                registered.set_authorizer(None)
                registered.close()
                result=()
            else:
                require(not observer.failures and deny is None,"expected denial unexpectedly succeeded")
                require(bound._db is registered and not registered.in_transaction
                        and registered.row_factory is sqlite3.Row,"registered connection was replaced")
                require(registered.execute("PRAGMA foreign_keys").fetchone()[0]==1,"foreign keys not enabled")
                require(registered.execute("PRAGMA journal_mode").fetchone()[0]=="delete","journal mode changed")
                require([name for name,_ in observer.events]==["assistant_task_alerts","assistant_drafts","COMMIT"],
                        "missing actual first/late/commit observations")
                result=schema(registered)
                require(external(app,lease)==[(sqlite3.SQLITE_OK,result),(sqlite3.SQLITE_BUSY,())],
                        "first schema not committed exactly or lease already released")
                no_sidecars(app);no_sidecars(lease)
                # A real current row through the store's own transaction path.
                registered.set_authorizer(None)
                row=bound.new_thread("synthetic first note")
                require(bound.threads()[0]==row,"bound registered store not usable")
                bound.close()
            require(closed(registered),"actual registered connection did not close")
            require(external(lease)==[(sqlite3.SQLITE_BUSY,())],"owner lease released before registered close")
        for p,i in zip((app,lease),ids):identity(p,i)
        no_sidecars(app);no_sidecars(lease)
    finally:
        if not closed(registered):registered.close()
        owner.close()
    require(external(lease)==[(sqlite3.SQLITE_OK,())],"owner did not release after registered closed")
    require(external(app)==[(sqlite3.SQLITE_OK,result)],"reopened app schema differs")
    return result


def excluded(init, root, scenario):
    app,lease,ids=files(root)
    with closing(CONNECT(app,isolation_level=None,timeout=0)) as db:
        if scenario=="temp":
            db.execute("CREATE TEMP TABLE synthetic_temp(x)")
        elif scenario=="attach":
            aux=root/"other.sqlite"
            db.execute("ATTACH DATABASE ? AS extra",(str(aux),))
        else: raise ValueError("test case")
        before=db.execute("PRAGMA database_list").fetchall()
        require(len(before)==2,"fixture failed to create TEMP/ATTACH")
        try:
            init(db,confirmed=True)
        except ValueError as exc:
            require("fresh ordinary connection" in str(exc),"wrong reason for refusal")
        else: raise AssertionError("non-main database accepted")
        require(not closed(db) and not db.in_transaction and schema(db)==(),
                "denied connection mutated/closed")
        require(db.execute("PRAGMA database_list").fetchall()==before,"registration altered attachments")
    require(external(app,lease)==[(sqlite3.SQLITE_OK,()),(sqlite3.SQLITE_OK,())],"refusal left writer or schema")
    no_sidecars(app);no_sidecars(lease);identity(app,ids[0])


def ordinary(root):
    app,lease,ids=files(root)
    opened=[]
    def connect(name,*args,**kwargs):
        db=CONNECT(name,*args,**kwargs)
        opened.append((Path(name),db))
        return db
    with patch.object(sqlite3,"connect",new=connect):
        with closing(AssistantStore(app)) as store:
            require(len(opened)==1 and opened[0]==(app,store._db),"unexpected current ordinary first open")
            result=schema(store._db)
            require(external(app)==[(sqlite3.SQLITE_OK,result)],"ordinary catalog not committed")
    require(closed(opened[0][1]),"ordinary connection leaked")
    no_sidecars(app);identity(app,ids[0]);return result


def compose_current(init,root):
    # Actual current Workbench constructor/SQLite service lease. Interception
    # admits the scratch registered helper *before* first Inbox open, not as a
    # runtime entry or authority. The old server module is never imported.
    app,lease,ids=files(root)
    registered=CONNECT(app,isolation_level=None,timeout=0,check_same_thread=False)
    opened=[];bound=None;observer=None
    def connect(name,*args,**kwargs):
        nonlocal bound,observer
        path=Path(name)
        expected=lease if not opened else app
        require(path==expected and len(opened)<3,"unexpected current Workbench open")
        if len(opened)==1:
            owner=opened[0][1]
            require(owner.in_transaction,"actual Workbench did not own lease")
            observer=Authorize(registered,owner,app,lease,ids,None)
            registered.set_authorizer(observer)
            bound=init(registered,confirmed=True)
            registered.set_authorizer(None)
            require(bound._db is registered and not observer.failures,"registered scratch handoff mismatch")
        db=CONNECT(name,*args,**kwargs)
        opened.append((path,db))
        return db
    try:
        with patch.object(sqlite3,"connect",new=connect):
            work=Workbench(app,_defer_worker=True)
        with closing(work):
            with closing(bound):
                require(not observer.failures and work.owner is opened[0][1]
                        and work.core._db is opened[1][1] and work.db is opened[2][1]
                        and len({id(c) for _,c in opened}|{id(registered)})==4
                        and work.worker.ident is None,"actual owner/registered/Inbox/Workbench identity mismatch")
                with closing(MarkdownActions(app)) as action:
                    full=schema(work.db)
                    require(external(app,lease)==[(sqlite3.SQLITE_OK,full),(sqlite3.SQLITE_BUSY,())],
                            "live current composition not committed/owned")
            require(closed(registered) and external(lease)==[(sqlite3.SQLITE_BUSY,())],
                    "owner released prematurely")
        require(all(closed(c) for _,c in opened),"current runtime leaked connections")
        require(external(app,lease)==[(sqlite3.SQLITE_OK,full),(sqlite3.SQLITE_OK,())],"final composition did not release")
        for p,i in zip((app,lease),ids):identity(p,i);no_sidecars(p)
    finally:
        if not closed(registered):registered.close()
    return full


def ordinary_full(root):
    app,lease,ids=files(root)
    with closing(Workbench(app,_defer_worker=True)) as work, closing(AssistantStore(app)) as store, closing(MarkdownActions(app)):
        full=schema(store._db)
        require(work.owner.in_transaction and work.worker.ident is None,"ordinary current owner not retained")
        require(external(app,lease)==[(sqlite3.SQLITE_OK,full),(sqlite3.SQLITE_BUSY,())],"current ordinary full store not committed")
    require(external(app,lease)==[(sqlite3.SQLITE_OK,full),(sqlite3.SQLITE_OK,())],"ordinary current release failed")
    for p,i in zip((app,lease),ids):identity(p,i);no_sidecars(p)
    return full


def main(pre):
    require(not pre.is_relative_to(runner.ROOT),"historical input must be outside current checkout")
    with TemporaryDirectory(prefix="portable-registration-") as temp, ExitStack() as guards:
        root=Path(temp).resolve()
        old,current=root/"pinned-old",root/"experimental-current"
        old.mkdir();current.mkdir()
        stage_historical(pre,old);stage_current(current)
        # Only verified local store/helper modules are executed, never the
        # historical server or an arbitrary callback provided by a caller.
        historical=initializer(old,"portable_old")
        candidate=initializer(current,"portable_current")
        for target in ("socket.socket","socket.getaddrinfo","socket.create_connection","ssl.SSLContext","server.ask_model","server.serve"):
            guards.enter_context(patch(target,side_effect=forbidden))
        guards.enter_context(patch.object(Thread,"start",side_effect=forbidden))
        before=ordinary(root/"ordinary")
        past=exercise_registered(historical,root/"old-success")
        current_schema=exercise_registered(candidate,root/"new-success")
        require(current_schema==before,"unreviewed current scratch seam differs from current ordinary DDL")
        removed=set(past)-set(before);added=set(before)-set(past)
        require(not removed and len(added)==1 and {r[:3] for r in added}==
                {("table","assistant_native_turn_origins","assistant_native_turn_origins")},
                "historical schema incompatibility differs from reviewed finding")
        print("Historical PRE/POST: exact pinned bytes; actual old catalog missing assistant_native_turn_origins")
        print(f"Current ordinary vs current scratch registered first schema: {len(before)} exact entries, not a Windows proof")
        for label,init in (("old",historical),("current",candidate)):
            for deny in ("assistant_task_alerts","assistant_drafts","COMMIT"):
                exercise_registered(init,root/(label+"-deny-"+deny),deny=deny)
            for scenario in ("temp","attach"):
                excluded(init,root/(label+"-reject-"+scenario),scenario)
            print(label+": first/late/COMMIT denial rolled back, exact same connection on success, TEMP/ATTACH refused, actual independent process locks and journal cleanup")
        full=compose_current(candidate,root/"current-composition")
        require(full==ordinary_full(root/"current-full"),"experimental current composite schema not byte-exact ordinary catalog")
        print(f"Current scratch composition/current actual full schema: {len(full)} equal catalog entries; observed lease retained, all connections closed")
        print("PASS (portable SQL-only; old pin unchanged; Win11/NTFS ordinary gate remains unproved)")


if __name__=="__main__":
    if len(sys.argv)!=2:raise SystemExit(__doc__)
    main(Path(sys.argv[1]).resolve(strict=True))
