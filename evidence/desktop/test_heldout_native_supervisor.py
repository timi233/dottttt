"""Actual ordinary Linux GUI with synthetic source-only candidate; never a real model."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import base64, json, os, sys, threading, traceback, unittest
from select import select
from time import monotonic
from weakref import ref
from unittest.mock import patch
from types import SimpleNamespace
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop import heldout_native_supervisor as host
import unix_launcher

def public_set(n=18):
    return json.dumps({"cases":[{"id":f"dev-{k}","question":f"Which label is given in the second physical record for order {k}?",
                      "files":[{"name":"same.txt","text":s} for s in ("only-in-slot1\n","Order header\nconfirmed: Fir 82\n","only-in-slot3\n")]}
                      for k in range(n)]},ensure_ascii=False).encode()

class Plan(unittest.TestCase):
    def test_prepare_only_public_exact_denominator_unique_pins_no_session(self):
        raw=public_set()
        rows=host.prepare(raw,expected_inputs_sha256=sha256(raw).hexdigest())
        self.assertEqual((len(rows),len({r.request_pin for r in rows})),(18,18))
        self.assertEqual(len({n for n,_ in rows[0].manifest}),1)
        mod=public_set(17)
        for data,pin in ((mod,sha256(mod).hexdigest()),(raw,"f"*64)):
            with self.assertRaises(ValueError):host.prepare(data,expected_inputs_sha256=pin)
        with self.assertRaises(ValueError):
            host.run_authorized_batch(raw,expected_inputs_sha256=sha256(raw).hexdigest(),
                                      request_pins=tuple(r.request_pin for r in rows),session=object(),parent_netns_fd=7)

    def test_late_expiry_keeps_earlier_exact_candidates_and_all_remaining_null_rows(self):
        raw=public_set();pin=sha256(raw).hexdigest();rows=host.prepare(raw,expected_inputs_sha256=pin);called=[]
        def observation(row):
            called.append(row.identifier)
            if len(called)>1:raise ValueError("expiry")
            return "  BAD JSON ",{"kind":"withheld","card":"原卡扣留"}, {"private_http_request":b"exact sent",
                                                                   "private_http_envelope":b"exact returned"}
        out=host._collect(rows,pin,observation)
        self.assertEqual(len(called),2)
        self.assertEqual(out["wire_and_visible_journal"]["cases"],[{"id":rows[0].identifier,
                         "request_b64":"ZXhhY3Qgc2VudA==","envelope_b64":"ZXhhY3QgcmV0dXJuZWQ=",
                         "user_visible_reply":"原卡扣留"}])
        self.assertEqual([r["reply"] for r in out["raw_replies"]["cases"]],["  BAD JSON "]+[None]*17)
        self.assertEqual([r["status"] for r in out["private_receipts"]],
                         ["observed","gate_unavailable_or_unverified"]+["not_attempted_after_stop"]*16)
        self.assertTrue(all(r["shown"] is None for r in out["visible_outcomes"][1:]))


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
                     "private Linux network namespace and actual Tk display")
class Native(unittest.TestCase):
    def drive(self,raw,expected, *, revoke=False, wire=False, drift=False, structured=False, suggest=False, reopen=False, public=None):
        public=public or public_set();spec=host.prepare(public,expected_inputs_sha256=sha256(public).hexdigest())[0]
        if structured:
            self.assertTrue(wire)
            from evidence.desktop import structured_native_supervisor as grammar
            from openqa_slot_gbnf_profile import VERSION, GRAMMAR
            dev=json.loads(public.decode().replace("Fir 82","MICA-723").replace("order ","revision "))
            public=json.dumps(dict(dev,profile=VERSION)).encode()
            entries=grammar.prepare(public,expected_inputs_sha256=sha256(public).hexdigest())
            spec=entries[0][0]
        calls=[];errors=[];roots=[]; seen=[]; scope=[]
        ready=threading.Event();continue_peer=threading.Event();wire_claim=[]
        if wire:
            from evidence.desktop import test_pinned_local_attachment_wire as peer_test
            from evidence.desktop import pinned_local_attachment_wire as w
            envelope=peer_test.envelope()
            envelope["choices"][0]["message"]["content"]=raw.decode()
            payload=peer_test.canonical(envelope)
            child,port=peer_test.LocalWire.child(self,payload)
            deck=tuple(r for r,_ in entries) if structured else host.prepare(public,expected_inputs_sha256=sha256(public).hexdigest())
            pins=tuple(r.request_pin for r in deck)
            wire_pins=tuple(w for _,w in entries) if structured else None
            session=peer_test.LocalWire.setup_session(self,child,port,pins,structured_wire_pins=wire_pins)
            if structured:
                self.assertFalse(session.matches_plan(pins))
                self.assertFalse(session.matches_structured_plan(pins,wire_pins[::-1]))
            check_peer=w._owns_connected_fd
            def after_accept(pid,s):
                accepted=check_peer(pid,s)  # real kernel peer/socket check; barrier only
                if accepted and not calls:
                    calls.append("kernel-confirmed peer")
                    if revoke or drift:
                        ready.set()
                        if not continue_peer.wait(5):raise ValueError("test stalled")
                return accepted
            self.enterContext(patch.object(w,"_owns_connected_fd",after_accept))
        def exchange(r):
            calls.append(r)
            self.assertEqual(r.question,spec.question)
            self.assertEqual(r.originals,tuple((n,b,h) for (n,h),b in zip(spec.manifest,spec.originals,strict=True)))
            if revoke:
                ready.set()
                if not continue_peer.wait(6):raise ValueError("scope test timed out")
                wire_claim.append(r.claim_send())
                raise ValueError("no emission")
            self.assertIs(r.claim_send(),True)
            self.assertIs(r.claim_send(),False)
            return raw
        new_window=unix_launcher._window
        click=native.OrdinaryMemoryNative().click
        def window(root,port,**kwargs):
            a=new_window(root,port,**kwargs);roots.append(ref(root)); phase=0;end=monotonic()+15
            if wire and len(roots)>1: # never consent to case 2; later cases remain in denominator
                root.after(80,root.quit)
                return a
            def tick():
                nonlocal phase
                try:
                    self.assertLess(monotonic(),end,"phase "+str(phase))
                    if not a.snapshot or (a.active and not ((revoke or drift) and phase==5 and ready.is_set())):root.after(25,tickref());return
                    owner=a._native_attachment_review_entry._host
                    if reopen and len(roots)>1:
                        thread,task=scope
                        if not a.chat_id:
                            a.activate(thread);root.after(30,tickref());return
                        self.assertEqual(a.chat_id,thread)
                        if a.attachment_history_rows!=((task,"complete"),):
                            a.refresh();root.after(40,tickref());return
                        if not a.attachment_history_open:
                            a.attachment_history_button.invoke();root.after(50,tickref());return
                        entry=a._native_attachment_review_entry
                        if not entry.button.winfo_viewable():root.after(40,tickref());return
                        entry.button.invoke()
                        self.assertEqual(len(calls),1) # even an explicit open cannot infer again
                        self.assertIsNone(entry._lease)
                        self.assertIn("未能打开",a.status.get())
                        self.assertNotIn("模型建议（待核对）",a.attachment_card.get("1.0","end"))
                        self.assertEqual(a.api.task(task)["result"]["mode"],"offline")
                        self.assertIsNone(owner._launch._observation)
                        root.quit();return
                    if phase==0:
                        self.assertEqual(calls,[]);owner._seed_button.invoke()
                    elif phase==1:
                        self.assertEqual(a.compose.get("1.0","end-1c"),spec.question)
                        self.assertEqual([x.filename for x in a.attachment_drafts[a.chat_id]],["same.txt"]*3)
                        self.assertEqual(calls,[]);a.send_button.invoke()
                    elif phase==2:
                        hist=a.attachment_history_rows
                        if not hist or hist[0][1]!="complete":root.after(25,tickref());return
                        self.assertEqual(len(hist),1)
                        self.assertEqual(a.api.task(hist[0][0])["result"]["mode"],"offline")
                        if not a.attachment_history_open:a.attachment_history_button.invoke()
                    elif phase==3:
                        b=a._native_attachment_review_entry.button
                        if not b.winfo_viewable():root.after(25,tickref());return
                        self.assertEqual(calls,[]);b.invoke()
                    elif phase==4:
                        panels=[w for w in root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                        self.assertEqual(len(panels),1);self.assertEqual(calls,[])
                        def labels(w):
                            a=[str(c.cget("text")) for c in w.winfo_children() if c.winfo_class()=="TLabel"]
                            for c in w.winfo_children():a.extend(labels(c))
                            return a
                        text=' '.join(labels(panels[0]))
                        self.assertIn("Qwen3-4B",text);self.assertIn("私有离线评分器",text);self.assertNotIn("无真实模型",text)
                        choices=[c for f in panels[0].winfo_children() for c in f.winfo_children()
                                 if c.winfo_class()=="TCheckbutton" and c.cget("text")=="同时查看待核对的模型建议"]
                        self.assertEqual(len(choices),1)
                        choice=choices[0]
                        self.assertTrue(choice.instate(["!selected"]))
                        if suggest:
                            choice.invoke()
                            self.assertTrue(choice.instate(["selected"]))
                        self.assertEqual(calls,[])
                        click(panels[0],"允许本题本机推理一次")
                        self.assertTrue(choice.instate(["disabled"]))
                    elif phase==5 and (revoke or drift):
                        panel,=[w for w in root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                        if drift:
                            # Keep manifest/registration unchanged; only source bodies changed.
                            import sqlite3
                            with closing(sqlite3.connect(owner._launch.database)) as db, db:
                                db.execute("UPDATE files SET content=content||X'42'")
                        else:click(panel,"取消")
                        continue_peer.set()
                    elif phase==6 and (revoke or drift):
                        if not wire:self.assertEqual(wire_claim,[False])
                        self.assertNotIn("只核实",a.attachment_card.get("1.0","end"))
                        self.assertIsNone(owner._launch._observation)
                        root.quit();return
                    elif phase==5:
                        card=a.attachment_card.get("1.0","end-1c")
                        if owner._launch._observation is None:root.after(25,tickref());return
                        self.assertEqual(len(calls),1)
                        self.assertIn(expected,card);self.assertNotIn(raw.decode(),card)
                        self.assertNotIn("only-in-slot1",card)
                        self.assertEqual(a.api.task(a.attachment_history_rows[0][0])["result"]["mode"],"offline")
                        scope[:]=[a.chat_id,a.attachment_history_rows[0][0]]
                        seen.append(card)
                        if suggest:
                            a._native_attachment_review_entry.button.invoke() # withdraw; erase current view now
                            self.assertNotEqual(a.attachment_card.get("1.0","end-1c"),card)
                            self.assertIsNone(a._native_attachment_review_entry._lease)
                            self.assertEqual(len(calls),1)
                        root.quit();return
                    phase+=1;root.after(25,tickref())
                except Exception:errors.append(traceback.format_exc());root.quit()
            tickref=ref(tick);root.after(60,tick)
            return a
        with patch.object(unix_launcher,"_window",window),patch("server.ask_model",side_effect=AssertionError("No inference")) as forbidden:
            if wire:
                run=grammar.run_authorized_batch if structured else host.run_authorized_batch
                opt={"wire_pins":wire_pins} if structured else {}
                observed=run(public,expected_inputs_sha256=sha256(public).hexdigest(),
                            request_pins=pins,session=session,parent_netns_fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"]),**opt)
            elif reopen:
                with host.OwnedEvaluation._from_heldout(spec.question,spec.manifest,spec.originals,exchange,
                        host._locations,parent_netns_fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"])) as owned:
                    args=["--db",str(owned.database),"--port","0"]
                    self.assertEqual(unix_launcher.main(args,attachment_review=owned),0)
                    observed=owned.take_observation()
                    if not errors:self.assertEqual(unix_launcher.main(args,attachment_review=owned),0)
            else:observed=host._launch(spec,exchange,int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"]))
            forbidden.assert_not_called()
        self.assertEqual(errors,[]);self.assertTrue(all(w() is None for w in roots))
        if wire:
            journal=observed["wire_and_visible_journal"]["cases"]
            if revoke or drift:
                self.assertEqual(journal,[])
                self.assertTrue(all(r["reply"] is None for r in observed["raw_replies"]["cases"]))
                self.assertEqual(select([child.stdout],[],[],.1)[0],[]) # server never received POST
                return
            self.assertEqual(len(journal),1)
            request=base64.b64decode(journal[0]["request_b64"],validate=True)
            if structured:
                body=json.loads(request)
                self.assertEqual(body["grammar"],GRAMMAR)
                self.assertEqual(json.loads(body["messages"][1]["content"])["version"],VERSION)
                self.assertEqual(sha256(request).hexdigest(),wire_pins[0])
                receipt=observed["private_receipts"][0]["evidence"]["transport"]
                self.assertEqual((receipt["structured_request_sha256"],receipt["request_sha256"]),(pins[0],wire_pins[0]))
            self.assertTrue(select([child.stdout],[],[],1)[0])
            self.assertEqual(child.stdout.readline().strip(),"/v1/chat/completions "+sha256(request).hexdigest())
            self.assertEqual(base64.b64decode(journal[0]["envelope_b64"],validate=True),payload)
            self.assertEqual(journal[0]["user_visible_reply"],seen[0])
            self.assertEqual([r["reply"] for r in observed["raw_replies"]["cases"]],[raw.decode()]+[None]*17)
            self.assertEqual(select([child.stdout],[],[],.05)[0],[])
            return
        if revoke:
            self.assertIsNone(observed);return
        self.assertEqual((observed.raw,observed.card),(raw,seen[0]))
        self.assertEqual(observed.registration.slots,spec.manifest)
        return observed

    def test_slot2_candidate_separate_from_actual_same_thread_projection(self):
        raw=b' {"status":"answer","claims":[{"value":"Fir 82","citations":[{"slot":2,"line":2}]}]} '
        o=self.drive(raw,"confirmed: Fir 82");self.assertEqual(o.projected[0][0:2],(2,2))

    def _new_public(self):
        return json.dumps({"cases":[{"id":f"clinic-{k}",
            "question":f"Which shelf marker belongs to shipment G{k}?",
            "files":[{"name":"same.txt","text":x} for x in (
               f"Provisional shelf for G{k}: Tree 17", f"Manifest G{k}\nConfirmed shelf: Iris 92",
               f"Archive G{k}\nOlder shelf: Ash 120")]} for k in range(18)]}).encode()

    def test_explicit_opt_in_shows_source_anchored_suggestion_and_restart_never_resends(self):
        raw=b'{"status":"answer","claims":[{"value":"Iris 92","citations":[{"slot":2,"line":2}]}]}'
        obs=self.drive(raw,"「Iris 92」 · 附件 2 第 2 行",suggest=True,reopen=True,public=self._new_public())
        self.assertEqual(obs.display_kind,"candidate_answer")
        self.assertIn("模型建议（待核对）",obs.card)
        self.assertIn("未核实模型是否答对或引全",obs.card)
        self.assertEqual(len(obs.projected),1)

    def test_opted_in_wire_one_post_and_actual_ui_capture(self):
        raw=b'{"status":"answer","claims":[{"value":"Iris 92","citations":[{"slot":2,"line":2}]}]}'
        self.drive(raw,"「Iris 92」 · 附件 2 第 2 行",suggest=True,wire=True,public=self._new_public())

    def test_conflicting_proposals_have_their_own_lines_and_no_winner(self):
        raw=b'{"status":"conflict","claims":[{"value":"Tree 17","citations":[{"slot":1,"line":1}]},{"value":"Ash 120","citations":[{"slot":3,"line":2}]}]}'
        obs=self.drive(raw,"未确认是同一对象的冲突，未代选",suggest=True,public=self._new_public())
        self.assertEqual(obs.display_kind,"candidate_conflict")
        self.assertIn("「Ash 120」 · 附件 3 第 2 行",obs.card)
        self.assertIn("「Tree 17」 · 附件 1 第 1 行",obs.card)

    def test_valid_insufficiency_does_not_claim_absence_and_malformed_is_not_insufficiency(self):
        obs=self.drive(b'{"status":"missing","claims":[]}',"这不证明三份材料里没有答案",suggest=True,
                       public=self._new_public())
        self.assertEqual((obs.display_kind,obs.projected),("candidate_insufficient",()))
        bad=self.drive(b'{"status":"missing","claims":[1]}',"没有可独立",suggest=True,public=self._new_public())
        self.assertEqual(bad.display_kind,"withheld")

    def test_wrong_same_named_slot_or_partial_identifier_never_appears_as_suggestion(self):
        raw=b'{"status":"answer","claims":[{"value":"Iris 92","citations":[{"slot":1,"line":1}]}]}'
        obs=self.drive(raw,"没有可独立",suggest=True,public=self._new_public())
        self.assertEqual(obs.display_kind,"withheld")
        fragment=b'{"status":"answer","claims":[{"value":"20","citations":[{"slot":3,"line":2}]}]}'
        row=self.drive(fragment,"只核实",suggest=True,public=self._new_public())
        self.assertEqual(row.display_kind,"source_lines_only")
        self.assertNotIn("「20」",row.card)

    def test_malformed_candidate_unmodified_but_not_published(self):
        raw=b'not JSON; candidate says blue without source'
        o=self.drive(raw,"没有可独立");self.assertEqual(o.projected,())

    def test_cancel_during_peer_identification_before_post_cannot_release_source_packet(self):
        self.drive(b"must not be shown",None,revoke=True)

    def test_exact_wire_to_journal_from_real_native_button_and_artificial_child(self):
        self.drive(b' {"status":"answer","claims":[{"value":"Fir 82","citations":[{"slot":2,"line":2}]}]} ',
                   "confirmed: Fir 82",wire=True)

    def test_connected_real_child_sees_no_post_when_native_owner_withdraws(self):
        self.drive(b"must not be sent",None,revoke=True,wire=True)

    def test_connected_real_child_sees_no_post_if_source_changes_before_wire(self):
        self.drive(b"must not be sent",None,drift=True,wire=True)

    def test_suggested_result_source_drift_stops_before_wire(self):
        self.drive(b"must not be sent",None,drift=True,wire=True,suggest=True,public=self._new_public())

    def test_opt_in_grammar_native_consent_raw_wire_and_card(self):
        self.drive(b'{"status":"answer","claims":[{"value":"MICA-723","citations":[{"slot":2,"line":2}]}]}',
                   "confirmed: MICA-723",wire=True,structured=True)

    def test_joint_grammar_and_explicit_suggestion_native_result(self):
        self.drive(b'{"status":"answer","claims":[{"value":"MICA-723","citations":[{"slot":2,"line":2}]}]}',
                   "「MICA-723」 · 附件 2 第 2 行",wire=True,structured=True,suggest=True)

    def test_opt_in_grammar_native_withdrawal_sends_nothing(self):
        self.drive(b"not an answer",None,revoke=True,wire=True,structured=True)
