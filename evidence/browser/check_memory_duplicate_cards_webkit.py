"""Same-text saved memories must be distinguishable without opening an edit."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser import test_ordinary_memory_filter_webkit as existing


class DuplicateMemoryCards(unittest.TestCase):
    setUp = existing.OrdinaryMemoryFilter.setUp
    poll = existing.OrdinaryMemoryFilter.poll
    open = existing.OrdinaryMemoryFilter.open
    find = existing.OrdinaryMemoryFilter.find

    def test_current_list_distinguishes_coincident_duplicates_without_writes(self):
        # Exercise the real ordinary API and SQLite with literal synthetic
        # IDs/timestamps. Both short IDs and creation instants collide.
        text = "合成周报：用表格排列。"
        ids = ["77aa3311" + "0"*23 + "1", "77aa3311" + "0"*23 + "2"]
        stamp = "2026-09-15T07:00:04.123456+00:00"
        with patch("assistant_store.new_id", side_effect=ids), patch("assistant_store.utc", return_value=stamp):
            twins = [self.api.request(existing.ROUTE, {"text": text}) for _ in ids]
        self.assertEqual([r["id"] for r in twins], ids)
        solo = self.api.request(existing.ROUTE, {"text": "单独的合成周报"})
        self.poll(); self.open()
        self.b.act("window.memNodes=[...document.querySelectorAll('#memory li.record')];"
                   "{const d=new Date("+json.dumps(stamp)+"), pad=n=>String(n).padStart(2,'0');"
                   "window.fixtureLocalDay=[d.getFullYear(),pad(d.getMonth()+1),pad(d.getDate())].join('-')}")
        self.b.expect("window.memNodes.length===3", "three saved rows not shown")
        self.b.expect("window.memNodes[1].innerText!==window.memNodes[2].innerText",
                      "two memories with the same text and creation instant are visually identical")
        before = self.api.request("/api/assistant")["memory"]
        http = []
        handle = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant: http.append((method, path))
            return handle(service, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            self.find("用表格")
            self.b.expect("document.querySelectorAll('#memory li.record').length===2 && "
                          "window.memNodes[1].innerText.includes('同文记忆 2 / 2') && "
                          "window.memNodes[2].innerText.includes('同文记忆 1 / 2') && "
                          "window.memNodes.slice(1).every(n=>n.isConnected && !n.innerText.includes(n.dataset.memoryId)) && "
                          "window.memNodes.slice(1).every(n=>n.innerText.includes('保存于') && n.innerText.includes(window.fixtureLocalDay))",
                          "the tied cards lack their visible time and distinct local ordinals")
            self.b.act("document.getElementById('memFilterClear').click()")
            self.b.expect("document.querySelector('#memory li.record').dataset.memoryId==="+json.dumps(solo["id"])+" && "
                          "!document.querySelector('#memory li.record').innerText.includes('同文') && "
                          "window.memNodes.slice(1).every(n=>n.isConnected)", "single card clutter or duplicate nodes replaced")
            self.assertEqual(http, [], "simply identifying a duplicate contacted the service")
        self.assertEqual(self.api.request("/api/assistant")["memory"], before)
        # A newly saved copy updates only the denominator of the previous
        # cards; an unrelated list refresh must not replace their buttons.
        self.b.act("window.memControl=window.memNodes[2].querySelector('button');window.memControl.focus()")
        self.api.request(existing.ROUTE, {"text": text})
        self.poll()
        self.b.expect("document.activeElement===window.memControl && window.memNodes.slice(1).every(n=>n.isConnected) && "
                      "window.memNodes[1].innerText.includes('同文记忆 2 / 3') && "
                      "window.memNodes[2].innerText.includes('同文记忆 1 / 3') && "
                      "document.querySelector('#memory li.record').innerText.includes('同文记忆 3 / 3')",
                      "adding a newer duplicate shifted the older records or rebuilt their controls")

if __name__ == "__main__":
    unittest.main()
