"""Explicit independent POSIX profile only; no ordinary/production db, model or device."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools import recurring_profile as cycle

UTC = timezone.utc
CLI = Path(__file__).parent / "tools" / "recurring_profile.py"


def at(d):
    return datetime.fromisoformat(d + "+00:00")


@unittest.skipUnless(os.name == "posix", "isolated private POSIX development profile only")
class Cycle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.p = self.tmp / "personal-test-cycle"
        cycle.init(self.p)

    def add(self, z="UTC", t="09:00", w=None, since="2026-01-01T00:00"):
        return cycle.add(self.p, "合成规则", z, t, w, at(since))

    def notices(self):
        return cycle.records(self.p, "notices")

    def tick(self, d):
        return cycle.tick(self.p, at(d))

    def test_daily_weekly_distinct_ids_repeated_poll_no_duplicate(self):
        d, w = self.add(), self.add(w="Thu")
        self.assertEqual(self.tick("2026-01-01T08:59"), 0)
        self.assertEqual(self.tick("2026-01-01T09:00"), 2)
        self.assertEqual(self.tick("2026-01-01T23:00"), 0)
        self.assertEqual(self.tick("2026-01-02T09:00"), 1)
        self.assertEqual(self.tick("2026-01-08T09:00"), 2)
        rows = self.notices()
        self.assertEqual([r["day"] for r in rows if r["rule_id"] == w],
                         ["2026-01-08","2026-01-01"])
        self.assertEqual([r["day"] for r in rows if r["rule_id"] == d],
                         ["2026-01-08","2026-01-02","2026-01-01"])

    def test_no_backfill_precreation_or_stopped_span_no_backward_clock_replay(self):
        key = self.add(since="2026-01-01T12:05")
        self.assertEqual(self.tick("2026-01-01T12:06"), 0)
        self.assertEqual(self.tick("2029-06-12T23:00"), 1)
        self.assertEqual(self.tick("2026-01-02T23:00"), 0)
        cycle.enable(self.p, key, False, at("2029-06-13T00:00"))
        self.assertEqual(self.tick("2030-06-13T23:00"), 0)
        cycle.enable(self.p, key, True, at("2030-07-01T10:00"))
        self.assertEqual(self.tick("2030-07-01T12:00"), 0)
        self.assertEqual(self.tick("2030-07-02T09:00"), 1)
        self.assertEqual(len(self.notices()), 2)

    def test_fold_first_instant_once_gap_skip_including_weekly(self):
        try:
            ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("existing IANA timezone data unavailable")
        fold = self.add(z="America/New_York",t="01:30",w="Sun",since="2026-10-31T00:00")
        self.assertEqual(self.tick("2026-11-01T05:29"),0)
        self.assertEqual(self.tick("2026-11-01T05:30"),1)
        self.assertEqual(self.tick("2026-11-01T06:30"),0)
        self.assertEqual(self.notices()[0]["due"],"2026-11-01T05:30:00.000000+00:00")
        cycle.enable(self.p,fold,False,at("2026-11-01T07:00"))
        self.add(z="America/New_York",t="02:30",w="Sun",since="2026-03-07T00:00")
        self.assertEqual(self.tick("2026-03-08T08:00"),0)
        self.assertEqual(self.tick("2026-03-15T06:30"),1)
        self.assertEqual(len(self.notices()),2)

    def test_no_timezone_guess_or_default_open_or_migration(self):
        for val in ("","not/a/real-zone"):
            with self.assertRaises((ValueError,ZoneInfoNotFoundError)):
                self.add(z=val)
        old=self.tmp/"ordinary"
        old.mkdir(); (old/"assistant.sqlite").write_bytes(b"unchanged")
        with self.assertRaises(OSError):
            cycle.init(old)
        with self.assertRaises((ValueError,OSError)):
            cycle.tick(old)
        self.assertEqual(list(old.iterdir()), [old/"assistant.sqlite"])
        self.assertEqual((old/"assistant.sqlite").read_bytes(),b"unchanged")
        link=self.tmp/"alias"
        link.symlink_to(self.p,target_is_directory=True)
        with self.assertRaises(ValueError):
            cycle.tick(link)
        self.assertEqual(cycle.records(self.p,"rules"),[])

    def test_unsafe_companions_rejected_before_any_sqlite_open_or_sentinel_change(self):
        self.add()
        sentinel=self.tmp/"other-workspace"
        sentinel.write_bytes(b"must not touch this other workspace")
        sentinel.chmod(0o600)
        for suffix in ("-journal","-wal","-shm"):
            leaf=self.p/(cycle.DB+suffix)
            for shape in ("symbolic","dangling","hardlink","permissive","directory","fifo"):
                with self.subTest(suffix=suffix,shape=shape):
                    if shape == "symbolic":
                        leaf.symlink_to(sentinel)
                    elif shape == "dangling":
                        leaf.symlink_to(self.tmp/"nonexistent")
                    elif shape == "hardlink":
                        os.link(sentinel,leaf)
                    elif shape == "permissive":
                        leaf.write_bytes(b"invalid permissions")
                        leaf.chmod(0o644)
                    elif shape == "directory":
                        leaf.mkdir(mode=0o700)
                    else:
                        os.mkfifo(leaf,0o600)
                    try:
                        before=sentinel.read_bytes()
                        with patch.object(cycle.sqlite3,"connect",
                                side_effect=AssertionError("unsafe companion reached SQLite")):
                            with self.assertRaises(ValueError):
                                cycle.tick(self.p,at("2026-01-01T09:00"))
                            with self.assertRaises(ValueError):
                                cycle.records(self.p,"rules")
                            with self.assertRaises(ValueError):
                                cycle.copy_profile(self.p,self.tmp/"unsafe-snapshot",restore=False)
                        self.assertEqual(sentinel.read_bytes(),before)
                        self.assertFalse((self.tmp/"unsafe-snapshot").exists())
                    finally:
                        if shape == "directory":
                            leaf.rmdir()
                        else:
                            leaf.unlink()
        self.assertEqual(self.tick("2026-01-01T09:00"),1)

    def test_foreign_companion_owner_metadata_refused(self):
        from types import SimpleNamespace
        leaf=self.p/(cycle.DB+"-journal")
        leaf.touch(mode=0o600)
        real=Path.lstat
        def foreign(path):
            actual=real(path)
            if path == leaf:
                return SimpleNamespace(st_mode=actual.st_mode,st_nlink=actual.st_nlink,
                                       st_uid=os.getuid()+1)
            return actual
        with patch.object(Path,"lstat",foreign),patch.object(cycle.sqlite3,"connect",
                side_effect=AssertionError("foreign companion reached SQLite")):
            with self.assertRaises(ValueError):
                cycle.recover_profile(self.p)

    def test_parent_symlink_and_dotdot_refuse_before_sqlite_open_or_init(self):
        self.add()
        alias=self.tmp/"parent-alias"
        alias.symlink_to(self.tmp,target_is_directory=True)
        for path in (alias/self.p.name,self.tmp/"nonexistent"/".."/self.p.name):
            with self.subTest(path=path):
                with patch.object(cycle.sqlite3,"connect",
                                  side_effect=AssertionError("linked ancestor reached SQLite")):
                    with self.assertRaises((ValueError,OSError)):
                        cycle.records(path,"rules")
        with self.assertRaises((ValueError,OSError)):
            cycle.init(alias/"unsafe-init")
        self.assertFalse((self.tmp/"unsafe-init").exists())
        self.assertEqual(len(self.notices()),0)

    def test_wal_mode_even_without_companions_is_not_opened(self):
        self.add()
        with closing(sqlite3.connect(self.p/cycle.DB)) as c:
            self.assertEqual(c.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        before=(self.p/cycle.DB).read_bytes()
        self.assertEqual(before[18:20],b"\2\2")
        with patch.object(cycle.sqlite3,"connect",
                          side_effect=AssertionError("WAL mode reached SQLite")):
            with self.assertRaises(ValueError):
                cycle.records(self.p,"rules")
            with self.assertRaises(ValueError):
                cycle.recover_profile(self.p)
        self.assertEqual((self.p/cycle.DB).read_bytes(),before)

    def test_own_hot_rollback_journal_recovers_after_crash_not_replays(self):
        key=self.add()
        self.tick("2026-01-01T09:00")
        # A real child dies after dirty pages spilled into the DB and before
        # commit. Only its genuine SQLite-owned rollback journal can restore
        # our existing private fixture records.
        child = """import os,sqlite3,sys
c=sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=DELETE")
c.execute("PRAGMA cache_size=4")
c.execute("PRAGMA cache_spill=ON")
c.execute("BEGIN IMMEDIATE")
c.execute("UPDATE rules SET title='uncommitted' WHERE id=?", (sys.argv[2],))
for i in range(300):
    c.execute("INSERT INTO rules VALUES(?, ?, 'UTC','09:00', NULL,1,'2026-01-01T00:00:00.000000+00:00',NULL)",
              ("crash"+str(i),"x"*2000))
os._exit(0)
"""
        proc=subprocess.run([sys.executable,"-B","-c",child,str(self.p/cycle.DB),key],
                            capture_output=True,text=True,timeout=4)
        self.assertEqual(proc.returncode,0,proc.stderr)
        journal=self.p/(cycle.DB+"-journal")
        self.assertTrue(journal.is_file())
        self.assertNotEqual(journal.read_bytes()[:8],bytes(8))
        cycle.private(journal)
        before=(self.p/cycle.DB).read_bytes(),journal.read_bytes()
        with self.assertRaises(sqlite3.OperationalError):
            cycle.records(self.p,"rules")
        self.assertEqual(((self.p/cycle.DB).read_bytes(),journal.read_bytes()),before)
        # Explicit CLI recovery is separate from recurrence scanning.
        proc=subprocess.run([sys.executable,"-B",str(CLI),str(self.p),"recover"],
                            capture_output=True,text=True,timeout=4)
        self.assertEqual(proc.returncode,0,proc.stderr)
        rows=cycle.records(self.p,"rules")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["title"],"合成规则")
        self.assertEqual(len(self.notices()),1)
        self.assertEqual(self.tick("2026-01-01T09:00"),0)
        # Another crash at the same point: an explicit scan itself may allow
        # recovery before it creates only the next occurrence.
        proc=subprocess.run([sys.executable,"-B","-c",child,str(self.p/cycle.DB),key],
                            capture_output=True,text=True,timeout=4)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertNotEqual(journal.read_bytes()[:8],bytes(8))
        self.assertEqual(self.tick("2026-01-02T09:00"),1)
        self.assertEqual(len(cycle.records(self.p,"rules")),1)
        self.assertEqual(len(self.notices()),2)
        self.assertEqual(self.tick("2026-01-02T09:00"),0)

    def test_snapshot_is_consistent_non_runnable_restore_paused_no_overwrite(self):
        key = self.add()
        self.tick("2026-01-01T09:00")
        snap, copy = self.tmp/"archive", self.tmp/"new"
        cycle.copy_profile(self.p,snap,restore=False)
        with self.assertRaises(ValueError):
            cycle.tick(snap,at("2026-01-02T09:00"))
        with self.assertRaises(FileExistsError):
            cycle.copy_profile(snap,self.p,restore=True)
        cycle.copy_profile(snap,copy,restore=True)
        self.assertEqual(cycle.records(copy,"notices"),self.notices())
        self.assertEqual(cycle.records(copy,"rules")[0]["enabled"],0)
        self.assertEqual(cycle.tick(copy,at("2026-01-06T09:00")),0)
        cycle.enable(copy,key,True,at("2026-01-06T10:00"))
        self.assertEqual(cycle.tick(copy,at("2026-01-06T10:01")),0)
        self.assertEqual(cycle.tick(copy,at("2026-01-07T09:00")),1)
        self.assertEqual([x["day"] for x in self.notices()],["2026-01-01"])

    def test_competing_workers_stop_and_new_process_linearize(self):
        key=self.add()
        now=at("2026-01-01T09:00")
        with ThreadPoolExecutor(max_workers=5) as ex:
            self.assertEqual(sum(ex.map(lambda _:cycle.tick(self.p,now),range(10))),1)
        now += timedelta(days=1)
        gate=threading.Barrier(3)
        def stop():
            gate.wait()
            cycle.enable(self.p,key,False,now)
        def scan():
            gate.wait()
            return cycle.tick(self.p,now)
        with ThreadPoolExecutor(max_workers=2) as ex:
            stopped, worker=ex.submit(stop), ex.submit(scan)
            gate.wait()
            stopped.result(4)
            n=worker.result(4)
        self.assertIn(n,(0,1))
        self.assertEqual(len(self.notices()),1+n)
        self.assertEqual(cycle.tick(self.p,now+timedelta(days=1)),0)
        self.assertEqual(cycle.records(self.p,"rules")[0]["enabled"],0)

    def test_independent_cli_processes_compete_for_one_due_occurrence(self):
        now=datetime.now(UTC)
        due=(now-timedelta(minutes=1)).replace(second=0,microsecond=0)
        cycle.add(self.p,"竞争进程","UTC",due.strftime("%H:%M"),at=due-timedelta(minutes=1))
        workers=[]
        try:
            for _ in range(4):
                workers.append(subprocess.Popen(
                    [sys.executable,"-B",str(CLI),str(self.p),"run","--once"],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
            for proc in workers:
                _,err=proc.communicate(timeout=5)
                self.assertEqual(proc.returncode,0,err)
        finally:
            for proc in workers:
                if proc.poll() is None:
                    proc.terminate()
                    proc.communicate(timeout=4)
        self.assertEqual(len(self.notices()),1)

    def test_stop_after_due_read_wins_before_writer_without_stale_dispatch(self):
        key=self.add()
        now=at("2026-01-01T09:00")
        original=cycle.db
        read_finished, resume=threading.Event(),threading.Event()
        @contextmanager
        def hold_scan_writer(*args, **kwargs):
            if kwargs.get("write") and threading.current_thread().name.startswith("cycle-scan"):
                read_finished.set()
                if not resume.wait(4):
                    raise AssertionError("timed out before stop")
            with original(*args, **kwargs) as c:
                yield c
        with patch.object(cycle,"db",hold_scan_writer), ThreadPoolExecutor(
                max_workers=1,thread_name_prefix="cycle-scan") as ex:
            future=ex.submit(cycle.tick,self.p,now)
            try:
                self.assertTrue(read_finished.wait(4))
                cycle.enable(self.p,key,False,now)
            finally:
                resume.set()
            self.assertEqual(future.result(4),0)
        self.assertEqual(self.notices(),[])

    def test_real_foreground_cli_process_restart_persists_one_notice(self):
        now=datetime.now(UTC)
        due=(now-timedelta(minutes=1)).replace(second=0,microsecond=0)
        cycle.add(self.p,"进程重启提醒","UTC",due.strftime("%H:%M"),at=due-timedelta(minutes=1))
        import json
        proc=subprocess.Popen([sys.executable,"-B",str(CLI),str(self.p),"run"],
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            end=time.monotonic()+4
            while time.monotonic()<end and not self.notices() and proc.poll() is None:
                time.sleep(.02)
            self.assertIsNone(proc.poll())
            self.assertEqual(len(self.notices()),1)
        finally:
            proc.terminate();proc.communicate(timeout=4)
        # Explicit fresh process must finish another actual scan successfully.
        subprocess.run([sys.executable,"-B",str(CLI),str(self.p),"run","--once"],
                       check=True,capture_output=True,text=True,timeout=4)
        out=subprocess.run([sys.executable,"-B",str(CLI),str(self.p),"notices"],
                           check=True,capture_output=True,text=True,timeout=4)
        self.assertEqual([r["title"] for r in json.loads(out.stdout)],["进程重启提醒"])

    def test_crash_between_notice_and_watermark_rolls_back_both(self):
        self.add()
        with closing(sqlite3.connect(self.p/cycle.DB)) as c:
            c.execute("CREATE TRIGGER fail_step BEFORE UPDATE OF last_day ON rules "
                      "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.tick("2026-01-01T09:00")
        self.assertEqual(self.notices(),[])
        self.assertIsNone(cycle.records(self.p,"rules")[0]["last_day"])
        with closing(sqlite3.connect(self.p/cycle.DB)) as c:
            c.execute("DROP TRIGGER fail_step")
        self.assertEqual(self.tick("2026-01-01T09:00"),1)

    @unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                         "real isolated X11 Tk owner entry")
    def test_actual_owner_window_actions_close_and_reopen_do_not_start_silently(self):
        import tkinter as tk
        from tools.recurring_window import Window
        root=tk.Tk()
        try:
            win=Window(root,self.p);root.update()
            self.assertFalse(win.running)
            win.title.set("真实界面合成事项");win.zone.set("UTC");win.minute.set("09:05")
            with patch.object(cycle,"current",return_value=at("2026-02-01T09:00")):
                win.add_button.invoke();root.update()
            key=win.rules.selection()[0]
            self.assertEqual(win.rules.item(key,"values")[0],"真实界面合成事项")
            self.assertEqual(self.notices(),[])
            with patch.object(cycle,"current",return_value=at("2026-02-01T09:05")):
                win.poll_button.invoke();root.update()
            self.assertTrue(win.running);self.assertEqual(len(win.notices.get_children()),1)
            win.change_button.invoke();win.poll_button.invoke();root.update()
            self.assertFalse(win.running);self.assertEqual(win.rules.item(key,"values")[-1],"已停用")
        finally:
            win.close()
        root=tk.Tk()
        try:
            win=Window(root,self.p);root.update()
            self.assertFalse(win.running)
            self.assertEqual(len(win.notices.get_children()),1)
            self.assertEqual(win.rules.item(key,"values")[-1],"已停用")
        finally:
            win.close()
