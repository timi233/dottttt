"""Ordinary Web follow-up completion: the owner sees the exact item and notice effect."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display


class FollowupCompletionDisclosure(unittest.TestCase):
    setUp = fixture.DashboardPollWebKit.setUp

    def test_same_named_fired_target_and_no_plan_completion_preview(self):
        b, store = self.b, self.srv.assistant.store
        title, step, past = "核对合成样稿", "确认两份样稿", "2020-01-01T01:02:03+00:00"
        target, sibling = [store.new_followup(title, step, past) for _ in range(2)]
        plain = store.new_followup(title, step)
        store.tick()
        unread = set(r["reminder_id"] for r in store.alerts())
        self.assertEqual(unread, {target["reminder_id"], sibling["reminder_id"]})
        route = BASE + "/followups"
        posts = []
        handle = AssistantAPI.handle
        def record(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                posts.append((path, dict(payload)))
            return handle(api, method, path, payload)
        with patch.object(AssistantAPI, "handle", record):
            b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            b.expect("state.followups.length===3&&state.alerts.length===2", "cold page reads durable fixture")
            b.act("$('followupPanel').open=true;window.reviewAccept=false;window.reviews=[];"
                  "window.confirm=message=>{reviews.push(message);return reviewAccept};"
                  "window.card=id=>document.querySelector('#followups [data-followup-id=\"'+id+'\"]');"
                  "$('prompt').value='未发送的合成草稿';$('prompt').dispatchEvent(new Event('input'))")
            # Capture the ordinary page's actual confirmation arguments; do not
            # replace its click handler, HTTP route, receipt, or storage.
            for item in (target, sibling, plain):
                b.act(f"card('{item['id']}').querySelector('button').click()")
            b.expect("reviews.length===3", "three explicit declines observed")
            self.assertEqual(posts, [])
            self.assertEqual({r["reminder_id"] for r in store.alerts()}, unread)
            for i,item in enumerate((target,sibling,plain)):
                ident=item["id"]
                b.expect(f"reviews[{i}].includes('{ident}')&&reviews[{i}].includes({json.dumps(title)})&&"
                         f"card('{ident}').innerText.includes('{ident}')",
                         "two same-title rows and confirmations must identify the exact selected item")
            b.expect("reviews[0].includes('未触发')&&reviews[0].includes('未读通知')&&"
                     "reviews[0].includes('移出未读列表')&&reviews[1].includes('移出未读列表')&&"
                     "reviews[2].includes('未设置关联提醒')&&!reviews[2].includes('移出未读列表')",
                     "explain linked consequences without claiming an unlinked plan or a delivery")
            b.act(f"window.reviewAccept=true;card('{target['id']}').querySelector('button').click()")
            b.expect("state.alerts.length===1&&$('prompt').value==='未发送的合成草稿'&&reviews.length===4",
                     "single intentional completion only retires its linked notice")
            self.assertEqual(posts, [(route, {"id":target["id"], "complete":True,
                                               "epoch":self.srv.assistant._memory_create_epoch})])
            b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            b.expect("state.followups.length===3&&state.alerts.length===1&&"
                     f"state.followups.find(r=>r.id==='{target['id']}').state==='done'&&"
                     f"state.followups.find(r=>r.id==='{sibling['id']}').state==='open'&&"
                     f"state.followups.find(r=>r.id==='{plain['id']}').state==='open'&&"
                     f"state.alerts[0].reminder_id==='{sibling['reminder_id']}'", "durable after reload")
            self.assertEqual(len(posts),1)
        self.assertFalse(self.turns)


if __name__ == "__main__":
    private_display()
    unittest.main(defaultTest="FollowupCompletionDisclosure", verbosity=2)
