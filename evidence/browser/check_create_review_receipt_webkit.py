"""Private real WebKitGTK + loopback/SQLite approval-create receipt evidence.

Run: bash evidence/mobile/run_webkit_relay_draft.sh review-create-receipt
Synthetic drafts only; never approve or write a file.
"""
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from assistant_api import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class ReviewCreation(DashboardPollWebKit):
    def prepare(self, area):
        action = area == "actions"
        form = "actionForm" if action else "draftForm"
        fields = {"actionTitle": "  Synthetic 预览  ", "actionText": "# Original\n中文 <> ⛳"} if action else {
            "draftText": "  Synthetic 原草稿  "}
        selector = f"#{form} button[type=submit]"
        self.b.act(f"document.querySelector('#{form}').closest('details').open=true")
        self.fill(fields)
        return fields, selector

    def fill(self, fields):
        for key, value in fields.items():
            self.b.act(f"{{const f=document.getElementById({json.dumps(key)});"
                       f"f.value={json.dumps(value)};f.dispatchEvent(new Event('input',{{bubbles:true}}));}}")

    def expect_fields(self, fields, label):
        self.b.expect(" && ".join(f"document.getElementById({json.dumps(k)}).value==={json.dumps(v)}"
                                 for k, v in fields.items()), label)

    def check_late(self, area):
        action = area == "actions"
        fields, selector = self.prepare(area)
        newer = {k: "Next unsent " + k for k in fields}
        enter, release = Event(), Event()
        writes = []
        original = Handler.reply

        def hold(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/" + area:
                self.assertEqual(status, 200)
                writes.append(body)
                enter.set()
                if not release.wait(20):
                    raise AssertionError("fixture POST reply never released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", hold):
            try:
                self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
                self.held(enter)
                self.expect_fields(fields, "pending original must survive")
                self.fill(newer)
                self.expect_fields(newer, "second draft typed")
                self.pause_list.set()
                release.set()
                self.held(self.list_held)
                # A blocked GET cannot erase new editor data, delay release,
                # or hide the exact creation receipt delivered before it.
                self.expect_fields(newer, "late receipt erased next unsent draft")
                label = "仅生成了预览，未写入文件。" if action else "草稿已进入审批队列。"
                self.b.expect(f"document.querySelector('#notice').textContent.includes({json.dumps(label)}) && "
                              "document.querySelector('#notice').textContent.includes('尚未提交') && "
                              f"!document.querySelector({json.dumps(selector)}).disabled",
                              "verified creation did not release form independently of list refresh")
                [receipt] = writes
                card = "data-action-id" if action else "data-draft-id"
                css = f"#{area} li[{card}='{receipt['id']}']"
                value = fields["actionText"] if action else fields["draftText"].strip()
                self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes({json.dumps(value)})",
                              "committed exact review isn't visible")
                self.assertFalse(self.release_list.is_set())
            finally:
                release.set()
                self.release_list.set()
            self.b.expect("document.querySelector('#notice').textContent.includes('其他变化暂未核对')",
                          "list failure must not replace the verified receipt")
        [row] = self.api.request(BASE)[area]
        self.assertEqual(row, writes[0])
        self.assertEqual(row["state"], "pending")
        if action:
            self.assertEqual(row["text"], fields["actionText"])
            self.assertEqual(row["title"], fields["actionTitle"].strip())
            self.assertIsNone(row["written_at"])
            self.assertFalse(self.srv.assistant.actions.root.exists())
        self.assertEqual(len(writes), 1)

    def check_invalid(self, area):
        action = area == "actions"
        fields, selector = self.prepare(area)
        writes = []
        original = Handler.reply

        def wrong(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/" + area:
                self.assertEqual(status, 200)
                writes.append(body)
                # Actual storage is intact, but the transported receipt is
                # wrong. The browser must not infer identity or clear a draft.
                body = {**body, **({"binding": "a" * 64} if action else {"text": "Wrong fixture receipt"})}
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", wrong):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认') && "
                          "document.querySelector('#notice').textContent.includes('不要重复提交') && "
                          f"!document.querySelector({json.dumps(selector)}).disabled",
                          "invalid receipt was not rejected")
            self.expect_fields(fields, "invalid receipt discarded original")
            self.assertEqual(len(writes), 1)
            self.b.act("window.testPoll()")
            r = writes[0]
            card = "data-action-id" if action else "data-draft-id"
            css = f"#{area} li[{card}='{r['id']}']"
            self.b.expect(f"!!document.querySelector({json.dumps(css)})",
                          "read-only refresh cannot find the stored record")
            self.expect_fields(fields, "refresh erased preserved form")
            prefix = "action" if action else "draft"
            self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes('创建回执待核对') && "
                          f"!document.querySelector({json.dumps(css)}).querySelector('button,a')",
                          "unverified receipt exposed a stale approval control")
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原创建编号')",
                          "repeat unknown creation bypassed read-only check")
            self.assertEqual(len(writes),1)
            self.b.act(f"document.querySelector('#{prefix}ReviewCheck').click()")
            self.b.expect(f"document.querySelector('#{prefix}ReviewPending').hidden && "
                          "document.querySelector('#notice').textContent.includes('已按原编号核对')",
                          "matching exact ID read did not reconcile original")
            self.expect_fields({k:'' for k in fields}, "exact read didn't clear matching old fields")

        [row] = self.api.request(BASE)[area]
        self.assertEqual(row, writes[0])
        self.assertEqual("pending", row["state"])
        if action:
            self.assertIsNone(row["written_at"])
            self.assertFalse(self.srv.assistant.actions.root.exists())

    def test_stale_list_after_exact_draft_receipt(self):
        fields, selector = self.prepare("drafts")
        writes, list_count = [], []
        original = Handler.reply

        def stale(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path == BASE + "/drafts":
                    writes.append(body)
                elif handler.command == "GET" and handler.path == BASE and writes:
                    list_count.append(1)
                    if len(list_count) == 1:
                        body = {**body, "drafts": []}
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", stale):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent==='草稿已进入审批队列。' && "
                          "document.querySelector('#listSyncStatus').textContent.includes('暂未核对完整') && "
                          "document.querySelector('#draftText').value==='' && "
                          "document.querySelector('#drafts li[data-draft-id]')?.textContent.includes('Synthetic 原草稿')",
                          "stale successful GET erased the proved receipt or hid list warning")
            [r] = writes
            css = f"#drafts li[data-draft-id='{r['id']}']"
            self.b.act("window.testPoll()")
            self.b.expect("document.querySelector('#listSyncStatus').textContent==='' && "
                          f"!!document.querySelector({json.dumps(css)})",
                          "matching fresh read didn't clear only the list warning")
        self.assertEqual(self.api.request(BASE)["drafts"], writes)

    def test_timeout_preserves_original_without_repost(self):
        fields, selector = self.prepare("drafts")
        enter, release = Event(), Event()
        writes = []
        original = Handler.reply

        def held(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/drafts":
                writes.append(body);enter.set()
                if not release.wait(30):
                    raise AssertionError("fixture POST not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", held):
            try:
                self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
                self.held(enter)
                self.b.expect(f"document.querySelector({json.dumps(selector)}).disabled",
                              "unconfirmed write must keep submit disabled")
                self.b.spin(6)
                self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认') && "
                              f"!document.querySelector({json.dumps(selector)}).disabled",
                              "bounded receipt wait did not return control")
                self.expect_fields(fields, "aborted receipt cleared draft")
                self.assertEqual(len(writes),1)
                self.b.act("window.testPoll()")
                self.b.expect("document.querySelector('#drafts li[data-draft-id]')?.textContent.includes('Synthetic 原草稿')",
                              "read-only refresh missed durable row")
                self.expect_fields(fields, "read refresh cleared draft")
            finally:
                release.set()
        self.assertEqual(self.api.request(BASE)["drafts"], writes)

    def reload_pending(self, area, key, secret):
        prefix = "action" if area == "actions" else "draft"
        storage_key = "dottttt.review-create."+area+".v1"
        raw = f"sessionStorage.getItem({json.dumps(storage_key)})"
        self.b.expect(f"!!{raw} && Object.keys(JSON.parse({raw})).sort().join(',')==='digest,epoch,id,kind' && "
                      f"JSON.parse({raw}).id==={json.dumps(key)} && JSON.parse({raw}).epoch===state.memory_create_epoch && "
                      f"JSON.parse({raw}).kind==={json.dumps(area)} && "
                      f"/^[0-9a-f]{{64}}$/.test(JSON.parse({raw}).digest) && !{raw}.includes({json.dumps(secret)})",
                      "pending storage contains more than minimal exact ID/kind/digest")
        self.b.act("window.retiringReviewPage=true")
        self.b.expect("window.retiringReviewPage===true","old document did not register reload witness")
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect(f"window.retiringReviewPage!==true&&state.ready&&document.querySelector('#{prefix}ReviewId').textContent==={json.dumps(key)} && "
                      f"!document.querySelector('#{prefix}ReviewPending').hidden && "
                      f"document.querySelector('#{prefix}ReviewPending').closest('details').open && "
                      "document.querySelector('#send:not(:disabled)') && window.testPoll",
                      "same-tab reload did not expose original read-only pointer")

    def check_reload_loss(self, area, *, decided=False, mismatch=False):
        action = area == "actions"
        prefix = "action" if action else "draft"
        fields, selector = self.prepare(area)
        writes, reads = [], []
        original = Handler.reply

        def lose(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path == BASE + "/" + area and body.get("state")=="pending":
                    self.assertEqual(status,200)
                    writes.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR)
                    handler.close_connection=True
                    return
                elif handler.command == "GET" and handler.path.startswith(BASE+"/"+area+"/"):
                    reads.append((handler.path,status))
                    if mismatch and len(reads)==1 and status==200:body={**body,"binding":"a"*64}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",lose):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认')",
                          "lost transport didn't retain unknown state")
            self.expect_fields(fields,"lost POST cleared original")
            [receipt]=writes
            key=receipt["id"]
            final=self.api.request(BASE+"/"+area,{"id":key,"approve":False}) if decided else receipt
            secret=fields["actionText"] if action else fields["draftText"].strip()
            self.reload_pending(area,key,secret)
            self.expect_fields({k:'' for k in fields},"reload restored plaintext unexpectedly")
            self.assertEqual(reads,[])
            self.assertEqual(len(writes),1)
            card = "data-action-id" if action else "data-draft-id"
            css = f"#{area} li[{card}='{key}']"
            self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes('创建回执待核对') && "
                          f"!document.querySelector({json.dumps(css)}).querySelector('button,a')",
                          "reload exposed decision before receipt read")
            self.b.act(f"document.querySelector('#{prefix}ReviewCheck').click()")
            if mismatch:
                self.b.expect("document.querySelector('#notice').textContent.includes('摘要不匹配') && "
                              f"!document.querySelector('#{prefix}ReviewPending').hidden",
                              "wrong exact-GET binding was accepted")
                self.assertEqual(len(writes),1)
                self.b.act(f"document.querySelector('#{prefix}ReviewCheck').click()")
            self.b.expect(f"document.querySelector('#{prefix}ReviewPending').hidden && "
                          "document.querySelector('#notice').textContent.includes('已按原编号核对') && "
                          f"!sessionStorage.getItem('dottttt.review-create.{area}.v1')",
                          "same-tab recovered exact original receipt without POST")
            self.assertEqual(reads,[(BASE+"/"+area+"/"+key+"/epoch/"+self.srv.assistant._memory_create_epoch,200)]*(2 if mismatch else 1))
            self.assertEqual(writes,[receipt])
            if decided:self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes('已拒绝') && "
                                     f"!document.querySelector({json.dumps(css)}).querySelector('button,a')",
                                     "late rejection was reverted into approval")
        self.assertEqual(self.api.request(BASE)[area],[final])
        if action:self.assertFalse(self.srv.assistant.actions.root.exists())

    def test_reload_lost_draft(self):
        self.check_reload_loss("drafts",decided=True)

    def test_reload_lost_preview(self):
        self.check_reload_loss("actions",mismatch=True)

    def test_missing_after_reload_requires_exact_original_and_explicit_same_id_choice(self):
        fields, selector=self.prepare("drafts")
        attempted,reads=[],[]
        original=AssistantAPI.handle
        def withhold(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path==BASE+"/drafts":
                attempted.append(dict(payload))
                if len(attempted)==1:raise ValueError("fixture withheld")
            if api is self.srv.assistant and method=="GET" and path.startswith(BASE+"/drafts/"):
                reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",withhold):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认')",
                          "initial 400 failed closed")
            key=attempted[0]["request_id"]
            self.reload_pending("drafts",key,fields["draftText"].strip())
            self.assertEqual(attempted,[{"text":fields["draftText"].strip(),"request_id":key,
                                         "epoch":self.srv.assistant._memory_create_epoch}])
            self.assertEqual(reads,[])
            self.fill(fields)
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对')",
                          "repeat before read attempted a write")
            self.b.act("document.querySelector('#draftReviewCheck').click()")
            self.b.expect("document.querySelector('#draftReviewStatus').textContent.includes('不证明原工作区没有保存')",
                          "HTTP400 wrongly described as definite absence")
            self.fill({"draftText":"Different body"})
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('与原摘要不一致')",
                          "mismatched original allowed retry")
            self.assertEqual(len(attempted),1)
            self.fill(fields)
            self.b.act("window.approvalQuestion='';window.confirm=q=>{window.approvalQuestion=q;return false}")
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("window.approvalQuestion.includes('按原编号')","explicit same-ID choice missing")
            self.assertEqual(len(attempted),1)
            self.b.act("window.confirm=q=>{window.approvalQuestion=q;return true}")
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#draftReviewPending').hidden && "
                          "document.querySelector('#notice').textContent==='草稿已进入审批队列。'",
                          "accepted explicit exact old ID failed")
        self.assertEqual(len(attempted),2)
        self.assertEqual(attempted[0],attempted[1])
        self.assertEqual(reads,[BASE+"/drafts/"+key+"/epoch/"+self.srv.assistant._memory_create_epoch])
        [row]=self.api.request(BASE)["drafts"]
        self.assertEqual(row["id"],key)
        self.assertEqual(row["state"],"pending")
        self.assertEqual(row["text"],fields["draftText"].strip())

    def test_draft_focus_stays_exact_until_state_changes(self):
        # Keyboard navigation must distinguish same-content records by ID.
        a, b = [self.api.request(BASE+"/drafts", {"text":"Same synthetic draft"}) for _ in range(2)]
        self.b.act("window.testPoll()")
        css = f"#drafts li[data-draft-id='{a['id']}']"
        button_css = css+" button"
        self.b.act("document.querySelector('#draftForm').closest('details').open=true")
        self.b.expect(f"!!document.querySelector({json.dumps(button_css)})","original draft card not rendered")
        self.b.act(f"window.originalApprove=document.querySelector({json.dumps(button_css)});window.originalApprove.focus()")
        self.b.expect("document.activeElement===window.originalApprove","approval control not focused")
        self.api.request(BASE+"/memory",{"text":"Synthetic unrelated list update"})
        self.b.act("window.testPoll()")
        self.b.expect("document.querySelector('#memCount').textContent==='(1)'","unrelated list updated")
        self.b.expect("document.activeElement===window.originalApprove && window.originalApprove.isConnected",
                      "unrelated refresh destroyed the exact focused draft approval control")
        c=self.api.request(BASE+"/drafts",{"text":"Same synthetic draft"})
        self.b.act("window.testPoll()")
        other_css=f"#drafts li[data-draft-id='{c['id']}']"
        self.b.expect(f"!!document.querySelector({json.dumps(other_css)})",
                      "same-content new row not rendered")
        self.b.expect("document.activeElement===window.originalApprove && window.originalApprove.isConnected",
                      "same-content new row stole exact approval focus")
        self.api.request(BASE+"/drafts",{"id":a["id"],"approve":False})
        self.b.act("window.testPoll()")
        self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes('已拒绝') && "
                      f"!document.querySelector({json.dumps(button_css)})",
                      "decided row kept approval control")
        # Focus must land on a non-mutating label or panel heading, never
        # another approve/reject button merely because its caption matches.
        self.b.expect("document.activeElement.tagName==='SMALL' || document.activeElement.tagName==='SUMMARY'",
                      "late decision handed focus to an unsafe or missing control")
        self.b.expect("!document.querySelector('#drafts').contains(document.activeElement) || "
                      f"document.activeElement.closest('li')?.dataset.draftId==={json.dumps(a['id'])}",
                      "late decision handed focus to another draft")
        rows={r["id"]:r["state"] for r in self.api.request(BASE)["drafts"]}
        self.assertEqual(rows,{a["id"]:"rejected",b["id"]:"pending",c["id"]:"pending"})

    def test_draft_late(self):
        self.check_late("drafts")

    def test_action_late(self):
        self.check_late("actions")

    def test_draft_mismatched(self):
        self.check_invalid("drafts")

    def test_action_mismatched(self):
        self.check_invalid("actions")


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite(ReviewCreation(n) for n in (
        "test_draft_late", "test_action_late", "test_draft_mismatched", "test_action_mismatched",
        "test_stale_list_after_exact_draft_receipt", "test_timeout_preserves_original_without_repost",
        "test_reload_lost_draft", "test_reload_lost_preview",
        "test_missing_after_reload_requires_exact_original_and_explicit_same_id_choice",
        "test_draft_focus_stays_exact_until_state_changes"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
