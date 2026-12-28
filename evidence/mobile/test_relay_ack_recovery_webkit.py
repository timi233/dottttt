"""Actual HTTPS phone page and mailbox; desktop actor is synthetic (no model).
The fixed reply has already been received and visibly displayed. Only its ACK
is lost. A new explicit continuation may reconcile the exact existing slot.
"""
from contextlib import ExitStack, closing
import json
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest
from uuid import uuid4

from evidence.mobile.run_webkit_relay_draft import Browser, RelayPageHost
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import MobileSessionStore

ANSWER="这条已经完整取回的合成回复；不要再次读取正文。"
PROMPT="一次明确发送的旧合成问题。"
SECOND="恢复连接后，独立的新问题。"

class DeliveryFault:
    def __init__(self,chat):
        self.chat=chat
        self.lock=Lock()
        self.events=[]
        self.next_ack=None
        self.after_ack=None

    def reply(self,**kwargs):
        route=kwargs["raw_target"]
        with self.lock:
            self.events.append((route,json.loads(kwargs["body"])))
            fault=self.next_ack if route==ACK_ROUTE else None
            if fault:self.next_ack=None
        if fault=="before":raise TimeoutError("synthetic lost ACK before mailbox commit")
        response=self.chat.reply(**kwargs)
        if fault=="after":raise TimeoutError("synthetic lost ACK response after mailbox commit")
        if fault=="retire":
            callback,self.after_ack=self.after_ack,None
            callback()  # Genuine owner retirement after real ACK was minted.
        return response

    def take(self):
        with self.lock:return list(self.events)

    def fail_ack(self,mode):
        with self.lock:self.next_ack=mode

class AckRecovery(unittest.TestCase):
    def exercise(self,mode=None,cold=False):
        loopback_only_linux()
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            cert,key=folder/"leaf.pem",folder/"leaf.key"
            subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=isolated ACK recovery","-addext","subjectAltName=IP:127.0.0.1",
                "-keyout",str(key),"-out",str(cert)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,check=True,timeout=15)
            tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(cert,key)
            active=Event();server=RelayPageHost(tls,active)
            stack.callback(server.server_close)
            sessions=MobileSessionStore(folder/"phone.sqlite","workspace")
            stack.callback(sessions.revoke_all)
            owner=OwnerMobilePairing(sessions,private_transport_ready=active.is_set)
            leases={}
            pair,chat=open_coordinator_phone_adapter(enabled=True,endpoint=server.endpoint,sessions=sessions,
                                                      resolve=lambda item:leases.get(item.device_id))
            observed=DeliveryFault(chat)
            origin=server.endpoint.origin
            server.configure_phone(pair,observed);active.set()
            worker=Thread(target=server.serve_forever,kwargs={"poll_interval": .05},daemon=True);worker.start()
            def stop():
                active.clear();server.refuse_and_disconnect();server.shutdown();worker.join(3)
                self.assertFalse(worker.is_alive());self.assertTrue(server.join_workers(3))
            stack.callback(stop)
            b=Browser(stack,cert)
            b.navigate(origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","actual pairing")
            invite=owner.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","genuine comparison")
            shown=owner.snapshot().comparison;self.assertTrue(owner.approve(shown,shown.code))
            b.act("document.querySelector('#redeem-action').click()")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","pairing alone no grant")
            paired,=owner.snapshot().phones
            from time import monotonic
            scope=dict(deployment="fixture",desktop="desk",device=paired.device_id,session="session",
                       workspace="workspace",thread_id=uuid4().hex,generation=uuid4().hex)
            desk,phone=object(),object()
            mailbox=stack.enter_context(closing(open_coordinator_mailbox(enabled=True,scope=scope,desktop=desk,
                phone=phone,expires=monotonic()+90,authorize=lambda *_:active.is_set())))
            leases[paired.device_id]=(scope["thread_id"],scope["generation"],mailbox,phone)
            b.act("document.querySelector('#connection-action').click()")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length","explicit relay grant")
            def bind_page():
                b.act("window.q=name=>document.querySelector('[data-el='+name+']');"
                      "window.edit=text=>{q('draft').value=text;q('draft').dispatchEvent(new Event('input',{bubbles:true}))}")
            bind_page()
            b.act("edit("+json.dumps(PROMPT)+");q('send').click()")
            b.expect("q('state').textContent==='等待电脑接收'","genuine original send")
            task=mailbox.desktop_exchange(desk,"poll",{"scope":scope})
            self.assertEqual(task["prompt"],PROMPT);op=task["operation_id"]
            selection={"scope":scope,"operation_id":op}
            self.assertEqual(mailbox.desktop_exchange(desk,"ready",selection)["state"],"ready")
            self.assertEqual(mailbox.desktop_exchange(desk,"publish",dict(selection,reply=ANSWER))["state"],"accepted")
            if cold:
                b.navigate(origin+"/mobile/chat/")
                b.expect("document.querySelector('[data-el=check]')?.textContent==='找回上一条'","same authorized cold pointer")
                bind_page()
            observed.fail_ack("before")
            b.act("q('check').click()")
            b.expect("q('reply').textContent==="+json.dumps(ANSWER)+"&&q('again').getClientRects().length",
                     "actual original reply already displayed, ACK uncommitted")
            self.assertEqual(mailbox.status(phone,op),"reply")
            original=observed.take()
            self.assertEqual([r for r,p in original if r in (SEND_ROUTE,REPLY_ROUTE,ACK_ROUTE)],
                             [SEND_ROUTE,REPLY_ROUTE,ACK_ROUTE])
            exact={"thread_id":scope["thread_id"],"operation_id":op}

            if mode=="different":
                # A different browser can claim the previous result before
                # this page clicks Next, then receive a new exact reply.
                self.assertTrue(mailbox.acknowledge(phone,op))
                foreign=str(uuid4())
                self.assertEqual(mailbox.submit(phone,foreign,"别处的新合成问题"),"waiting")
                next_task=mailbox.desktop_exchange(desk,"poll",{"scope":scope})
                self.assertEqual(next_task["operation_id"],foreign)
                selected={"scope":scope,"operation_id":foreign}
                self.assertEqual(mailbox.desktop_exchange(desk,"ready",selected)["state"],"ready")
                self.assertEqual(mailbox.desktop_exchange(desk,"publish",dict(selected,reply="不属于原页面的新合成回复"))["state"],"accepted")
                b.act("q('again').click()")
                b.expect("q('draft').disabled&&q('reply').textContent==="+json.dumps(ANSWER)+
                         "&&document.querySelector('#connection-title').textContent==='还有回复没有取回'",
                         "different same-thread operation does not inherit repair consent")
                self.assertEqual(observed.take()[len(original):],[(BOOTSTRAP_ROUTE,{})])
                self.assertEqual(mailbox.status(phone,foreign),"reply")
                return
            if mode=="revoked":
                leases.clear();mailbox.revoke()
                b.act("q('again').click()")
                b.expect("q('draft').disabled&&!q('reply').textContent&&!q('question').textContent&&"
                         "document.querySelector('#connection-title').textContent==='续聊权限或回复未能确认'",
                         "owner revocation scrubs and permits no ACK")
                self.assertEqual(observed.take()[len(original):],[(BOOTSTRAP_ROUTE,{})])
                return
            if mode in ("before","after"):observed.fail_ack(mode)
            if mode=="retire":
                def retire():
                    leases.clear();mailbox.revoke()
                observed.after_ack=retire
                observed.fail_ack("retire")
            b.act("q('again').click()")
            if mode=="retire":
                b.expect("q('draft').disabled&&!q('reply').textContent&&!q('question').textContent&&"
                         "document.querySelector('#connection-title').textContent==='续聊权限或回复未能确认'",
                         "minted ACK is not current scope; final bootstrap refuses after retirement")
                self.assertEqual(observed.take()[len(original):],[(BOOTSTRAP_ROUTE,{}),(ACK_ROUTE,exact),(BOOTSTRAP_ROUTE,{})])
                return
            expected=[(BOOTSTRAP_ROUTE,{}),(ACK_ROUTE,exact)]
            if mode in ("before","after"):
                b.expect("q('draft').disabled&&q('reply').textContent==="+json.dumps(ANSWER)+
                         "&&!q('again').disabled&&document.querySelector('#connection-title').textContent==='回复已显示，取回状态待确认'",
                         "lost explicit ACK repair keeps already displayed answer; no editor")
                self.assertEqual(observed.take()[len(original):],expected)
                self.assertEqual(mailbox.status(phone,op),"reply" if mode=="before" else "acknowledged")
                b.act("dispatchEvent(new Event('online'))");b.spin(.15)
                self.assertEqual(observed.take()[len(original):],expected)
                b.act("q('again').click()")
                expected += [(BOOTSTRAP_ROUTE,{})]
                if mode=="before":expected += [(ACK_ROUTE,exact),(BOOTSTRAP_ROUTE,{})]
            else:expected += [(BOOTSTRAP_ROUTE,{})]
            b.expect("!q('draft').disabled&&!q('draft').value&&q('previousReply').textContent==="+json.dumps(ANSWER),
                     "explicit exact ACK reconciliation opened same-page blank draft")
            self.assertEqual(observed.take()[len(original):],expected)
            self.assertEqual(mailbox.status(phone,op),"acknowledged")
            self.assertEqual(mailbox.desktop_exchange(desk,"poll",{"scope":scope})["state"],"idle")
            before=observed.take()
            b.act("edit("+json.dumps(SECOND)+");q('send').click()")
            b.expect("q('state').textContent==='等待电脑接收'","explicit second send only")
            self.assertEqual(len(observed.take()[len(before):]),1)
            after=observed.take()[-1]
            self.assertEqual(after[0],SEND_ROUTE)
            new=mailbox.desktop_exchange(desk,"poll",{"scope":scope})
            self.assertNotEqual(new["operation_id"],op);self.assertEqual(new["prompt"],SECOND)
            self.assertEqual(after[1],{"thread_id":scope["thread_id"],"operation_id":new["operation_id"],"prompt":SECOND})

    def test_one_explicit_same_page_repair_after_lost_ack(self):
        self.exercise()

    def test_cold_reply_has_same_repair_only_after_visible_read(self):
        self.exercise(cold=True)

    def test_repair_ack_lost_before_or_after_stays_explicit(self):
        for mode in ("before","after"):
            with self.subTest(mode=mode):self.exercise(mode)

    def test_repair_refuses_revoked_or_different_exact_operation(self):
        for mode in ("revoked","different"):
            with self.subTest(mode=mode):self.exercise(mode)

    def test_repair_ack_minted_before_owner_retirement_cannot_open_editor(self):
        self.exercise("retire")

if __name__=="__main__":unittest.main()
