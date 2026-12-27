"""Real browser first-create binding, including an old list and mismatched receipt.

Only synthetic SQLite threads and actual local browser requests; no model or
user data. Faults substitute a previous genuine overview / create response
*after* the normal SQLite transaction.
"""
from contextlib import contextmanager
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch
import json

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from server import Handler


CREATE = BASE + "/threads"
RAW = "  合成同名，未绑定草稿  \n"
TITLE = RAW.strip()
LATER = "编辑后的下一条未发送"
OLD_MESSAGE = "此前已保存的独立会话"


class FirstCreateBinding(TestCase):
    setUp = dashboard.DashboardPollWebKit.setUp
    held = dashboard.DashboardPollWebKit.held

    def poll(self):
        self.b.act("window.listDone=false;window.testPoll().then(()=>window.listDone=true)")
        self.b.expect("window.listDone===true", "actual overview not applied")

    def draft(self, text=RAW):
        self.b.act("{const field=$('prompt');field.value="+json.dumps(text)+
                   ";field.dispatchEvent(new Event('input',{bubbles:true}));field.focus()}")
        self.b.expect("document.activeElement.id==='prompt'", "ordinary editor not focused")

    def rows(self):
        return self.api.request(BASE)["threads"]

    def old_thread(self, title=TITLE):
        self.api.request(CREATE, {"title":"合成较早的独立会话"})
        earlier = self.rows()
        old = self.api.request(CREATE, {"title":title})
        self.srv.assistant.store.append(old["id"], "user", OLD_MESSAGE)
        self.poll()
        self.b.expect(f"active===null&&!!document.querySelector('[data-thread-id=\"{old['id']}\"]')",
                      "old thread not already observed by actual browser")
        return old, earlier

    @contextmanager
    def fault(self, replace, *, stale=None):
        original_handle, original_reply = AssistantAPI.handle, Handler.reply
        release, entered = Event(), Event()
        created, posts = [], []
        self.release.set()

        def handle(api, method, path, payload=None):
            if api is self.srv.assistant and method=="POST":
                posts.append((path,dict(payload)))
            return original_handle(api,method,path,payload)

        stale_once = stale is not None

        def reply(handler,status,body,html=False):
            nonlocal stale_once
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="GET" and handler.path==BASE and stale_once and status==200:
                    stale_once=False
                    body={**body,"threads":stale}
                if handler.command=="POST" and handler.path==CREATE and status==200:
                    created.append(body.copy())
                    entered.set()
                    if not release.wait(20):
                        raise AssertionError("real create receipt not released")
                    body=replace(body)
            return original_reply(handler,status,body,html)

        with patch("server.ask_model",side_effect=AssertionError("no model")) as model, \
             patch("assistant_api.AssistantAPI._model_response",side_effect=AssertionError("no chat model")) as chat_model, \
             patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            try:
                yield entered, release, created, posts
            finally:
                release.set()
            model.assert_not_called();chat_model.assert_not_called()

    def assert_no_send(self, posts, created, title=TITLE):
        self.assertEqual(len(created),1)
        self.assertEqual(posts,[(CREATE,{"title":title})],
                         "browser sent a real proposal/turn to an unconfirmed creation destination")
        self.assertEqual(self.srv.assistant.store.history(created[0]["id"]),[])

    def test_old_same_name_row_missing_from_later_list_cannot_receive_first_turn(self):
        old, earlier = self.old_thread()
        with self.fault(lambda _actual:old, stale=earlier) as (entered,release,created,posts):
            # The browser previously displayed / observed the real old ID.
            # Deliver a genuine previous list, omitting that ID in a later GET.
            self.poll()
            self.b.expect(f"active===null&&!document.querySelector('[data-thread-id=\"{old['id']}\"]')",
                          "stale list not delivered")
            self.draft();ctrl_enter(self.b.view);self.held(entered)
            self.assert_no_send(posts,created)
            self.b.expect("active===null&&!$('firstCreatePendingRow').hidden&&$('send').disabled",
                          "first create no longer pending before receipt")
            release.set()
            self.b.expect("!sending", "unconfirmed create did not settle")
            # Check the durable old history before checking UI. On the old
            # implementation this actually obtains a new saved user message.
            self.assertEqual([m["text"] for m in self.srv.assistant.store.history(old["id"])
                              if m["role"]=="user"], [OLD_MESSAGE],
                             "old same-title thread received a new real first turn")
            self.assert_no_send(posts,created)
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(RAW)+
                          "&&$('send').disabled&&!$('createReceiptHelp').hidden&&"
                          "$('notice').textContent.includes('消息没有发送')",
                          "uncertain destination not blocked or unsubmitted original lost")
            ctrl_enter(self.b.view); self.b.spin(.15)
            self.assert_no_send(posts,created)
            self.poll()
            selector=f'document.querySelector(\'[data-thread-id="{old["id"]}"]\')'
            self.b.expect(selector+"!==null", "read-only list recovery missing old ID")
            self.b.act(selector+".click()")
            self.b.expect(f"active==='{old['id']}'&&$('prompt').value==="+json.dumps(RAW)+
                          "&&!$('send').disabled", "explicit choice did not retain draft or release send")
            self.assert_no_send(posts,created)
        self.assertEqual(len(self.rows()),3)

    def test_actual_new_row_wrong_title_is_not_first_turn_authority(self):
        with self.fault(lambda actual:{**actual,"title":"错误的标题"}) as (entered,release,created,posts):
            self.draft();ctrl_enter(self.b.view);self.held(entered)
            self.draft(LATER);release.set()
            self.b.expect("!sending", "first create did not settle")
            self.assert_no_send(posts,created)
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(LATER)+
                          "&&$('send').disabled&&!$('createReceiptHelp').hidden&&!$('firstCreateRecovery').hidden",
                          "wrong-title receipt selected or lost newer draft")
            self.b.act("$('firstCreateRecoveryDetails').open=true;"
                       "$('firstCreateRecoveryDetails').dispatchEvent(new Event('toggle'))")
            self.b.expect("$('firstCreateRecoveryText').value==="+json.dumps(RAW),
                          "edited text displaced the still unbound original")
            ctrl_enter(self.b.view);self.b.spin(.15);self.assert_no_send(posts,created)

    def test_manual_new_with_invalid_created_time_never_binds_draft_or_file_picker(self):
        with self.fault(lambda actual:{**actual,"created_at":"2026-02-31T00:00:00.000000+00:00"}
                        ) as (entered,release,created,posts):
            self.draft()
            self.b.act("$('title').value="+json.dumps(TITLE))
            self.b.act("document.querySelector('#newForm button').click()")
            self.held(entered)
            release.set()
            self.b.expect("!threadBusy","manual create did not settle")
            self.assert_no_send(posts,created)
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(RAW)+
                          "&&$('chatAddFiles').disabled&&$('send').disabled&&$('notice').textContent.includes('核对')",
                          "invalid creation time accepted, allowing first attachment binding")
            ctrl_enter(self.b.view);self.poll();self.b.spin(.1)
            self.assert_no_send(posts,created)

    def test_late_list_and_receipt_must_agree_on_creation_stamp(self):
        def other_time(actual):
            previous=actual["created_at"]
            digit="1" if previous[-7]=="0" else "0"
            return {**actual,"created_at":previous[:-7]+digit+previous[-6:]}
        with self.fault(other_time) as (entered,release,created,posts):
            self.draft();ctrl_enter(self.b.view);self.held(entered)
            self.poll()
            new_id=created[0]["id"]
            self.b.expect(f"active===null&&!!document.querySelector('[data-thread-id=\"{new_id}\"]')",
                          "actual newly committed list row missing")
            release.set()
            self.b.expect("!sending","conflicting real response did not settle")
            self.assert_no_send(posts,created)
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(RAW)+
                          "&&$('send').disabled&&!$('createReceiptHelp').hidden",
                          "same ID conflicting timestamp accepted")
            ctrl_enter(self.b.view);self.b.spin(.15);self.assert_no_send(posts,created)

    def test_ordinary_auto_title_prefix_does_not_split_unicode_or_require_trailing_space(self):
        prefix="字"*34+"😀"
        raw=prefix+" 后面的普通内容"
        with self.fault(lambda actual:actual) as (entered,release,created,posts):
            self.draft(raw);ctrl_enter(self.b.view);self.held(entered)
            self.assert_no_send(posts,created,title=prefix+" ")
            release.set()
            new_id=created[0]["id"]
            self.b.expect(f"!sending&&active==='{new_id}'&&$('prompt').value===''&&"
                          "$('chatTitle').textContent==="+json.dumps(prefix)+
                          "&&document.querySelector('#messages .human p')?.textContent==="+json.dumps(raw),
                          "normal long non-ASCII title failed exact creation binding")
            self.assertEqual([p for p,_ in posts],[CREATE,CREATE+"/"+new_id+"/proposals",CREATE+"/"+new_id+"/turns"])
            self.assertEqual([m["text"] for m in self.srv.assistant.store.history(new_id) if m["role"]=="user"],[raw])

    def test_correct_create_overlapping_list_keeps_newer_draft_and_sends_once(self):
        old,_ = self.old_thread()
        with self.fault(lambda actual:actual) as (entered,release,created,posts):
            self.draft();ctrl_enter(self.b.view);self.held(entered)
            self.assert_no_send(posts,created)
            self.poll()
            new_id=created[0]["id"]
            self.b.expect(f"active===null&&!!document.querySelector('[data-thread-id=\"{new_id}\"]')&&"
                          "$('send').disabled", "held actual create should be observed but not auto selected by its list")
            self.draft(LATER);release.set()
            self.b.expect(f"!sending&&active==='{new_id}'&&$('prompt').value==="+json.dumps(LATER)+
                          "&&document.querySelector('#messages .human p')?.textContent==="+json.dumps(TITLE),
                          "genuine later creation receipt lost original send or newer draft")
            self.assertEqual([p for p,_ in posts],[CREATE,CREATE+"/"+new_id+"/proposals",CREATE+"/"+new_id+"/turns"])
            self.assertEqual([m["text"] for m in self.srv.assistant.store.history(new_id) if m["role"]=="user"],[TITLE])
            self.assertEqual([m["text"] for m in self.srv.assistant.store.history(old["id"]) if m["role"]=="user"],[OLD_MESSAGE])


if __name__=="__main__":
    private_display()
    main(verbosity=2)
