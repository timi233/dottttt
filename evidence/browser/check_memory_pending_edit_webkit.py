"""A real delayed SQLite write receipt must not accept a second draft and silently drop it."""
import json
import unittest
from threading import Event
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser import test_dashboard_poll_receipt_webkit as dash
from server import Handler


class PendingEdit(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open
    find = fx.OrdinaryMemoryFilter.find
    held = dash.DashboardPollWebKit.held

    def test_slow_save_blocks_only_its_card_across_filter_and_real_overview(self):
        old, first, second = "相同原文\n北馆", "周末\n北馆", "周日\n北馆"
        target, twin = [self.api.request(fx.ROUTE, {"text": old}) for _ in range(2)]
        self.poll(); self.open()
        self.b.act("window.targetId=" + json.dumps(target["id"]) + ";window.twinId=" + json.dumps(twin["id"]) +
                   ";window.card=id=>document.querySelector('#memory [data-memory-id=\"'+id+'\"]');"
                   "$('memText').value='另一条尚未保存';"
                   "card(targetId).querySelector('button').click();"
                   "card(targetId).querySelector('textarea').value=" + json.dumps(first))
        entered, release, writes = Event(), Event(), []
        handle, reply = AssistantAPI.handle, Handler.reply

        def observe(api, method, path, payload=None):
            if api is self.srv.assistant and method == "POST":
                writes.append((path, payload))
            return handle(api, method, path, payload)

        def delayed(handler, status, body, html=False):
            if (handler.server is self.srv and handler.command == "POST" and handler.path == fx.ROUTE
                    and not entered.is_set()):
                entered.set()
                if not release.wait(18):
                    raise AssertionError("held save receipt was not released")
            return reply(handler, status, body, html)

        with patch.object(AssistantAPI, "handle", observe), patch.object(Handler, "reply", delayed):
            try:
                self.b.act("card(targetId).querySelector('[data-memory-save]').click()")
                self.held(entered)
                self.assertEqual(self.api.request(BASE)["memory"], [twin, {**target, "text": first}])
                self.b.act("card(targetId).querySelector('button').click();"
                           "window.acceptedSecond=!!card(targetId).querySelector('textarea');"
                           "if(acceptedSecond){card(targetId).querySelector('textarea').value=" + json.dumps(second) +
                           ";card(targetId).querySelector('[data-memory-save]').click()}")
                self.b.spin(.15)
                self.assertEqual(len(writes), 1, "a second write escaped the in-flight lock")
                self.assertEqual(self.api.request(BASE)["memory"], [twin, {**target, "text":first}])
                self.b.expect("!acceptedSecond",
                                 "page let the owner enter and submit a second draft while its POST was locked")
                self.find("没有匹配"); self.find("")
                self.poll()  # committed first text visible while its POST acknowledgment is held
                self.b.expect("card(targetId).innerText.includes('正在核对') && "
                              "Array.from(card(targetId).querySelectorAll('button')).every(b=>b.disabled) && "
                              "!card(twinId).querySelector('button').disabled",
                              "filter/poll enabled the same unresolved edit or locked its independent twin")
                self.b.act("card(twinId).querySelector('button').click();"
                           "card(twinId).querySelector('textarea').value='只在本页';"
                           "card(twinId).querySelector('[data-memory-cancel]').click()")
                self.assertEqual(len(writes), 1)
            finally:
                release.set()
            self.b.expect("!card(targetId).querySelector('button').disabled && "
                          "!card(targetId).innerText.includes('正在核对') && $('notice').innerText.includes('记忆已更新')",
                          "explicit decision did not become available after its exact receipt")
            self.b.act("card(targetId).querySelector('button').click();"
                       "card(targetId).querySelector('textarea').value=" + json.dumps(second) +
                       ";card(targetId).querySelector('[data-memory-save]').click()")
            self.b.expect("card(targetId).querySelector('p').textContent===" + json.dumps(second),
                          "later independently confirmed edit not visible")
            self.b.expect("$('memText').value==='另一条尚未保存'", "other draft was lost")
            self.assertEqual(writes, [(fx.ROUTE, {"id":target["id"], "text":text,
                             "if_match":memory_match(target["id"],prior), "epoch":self.srv.assistant._memory_create_epoch})
                             for prior, text in [(old,first),(first,second)]])
        self.assertEqual(self.api.request(BASE)["memory"], [twin, {**target, "text":second}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
