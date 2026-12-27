"""Real private WebKit approval creation wire identity and no overwrite witness."""
from hashlib import sha256
import json
import re
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_create_review_receipt_webkit import ReviewCreation


class PreviewIdentity(ReviewCreation):
    def test_two_equal_bodies_have_distinct_bound_ids_and_decisions(self):
        # Capture the payload after the actual same-origin HTTP handler. Retain
        # all keys, so unexpected authority/legacy fields cannot be ignored.
        calls = []
        handle = AssistantAPI.handle
        area = ROOT + '/actions'
        epoch = self.api.request(ROOT)['memory_create_epoch']
        body = '# 合成文件\n\n保留两个空格。  \n\t保留制表符。\n'
        titles = ['合成拒绝', '合成批准']
        self.b.act("document.querySelector('#actionPanel').open=true")

        def recorded(api, method, path, payload=None):
            if method == 'POST' and path == area and api is self.srv.assistant:
                calls.append(payload.copy())
            return handle(api, method, path, payload)

        with patch.object(AssistantAPI, 'handle', recorded):
            for title in titles:
                self.fill({'actionTitle': title, 'actionText': body})
                self.b.act("document.querySelector('#actionForm button').click()")
                self.b.expect("document.querySelector('#notice').textContent==='仅生成了预览，未写入文件。' && "
                              "!document.querySelector('#actionForm button').disabled && "
                              "document.querySelector('#actionText').value===''",
                              'exact creation receipt before second submission')
            rows = {r['title']:r for r in self.api.request(ROOT)['actions']}
            self.assertEqual(set(rows), set(titles))
            self.assertEqual(calls,[{'title':t,'text':body,'request_id':rows[t]['id'],'epoch':epoch} for t in titles])
            self.assertNotEqual(rows[titles[0]]['id'], rows[titles[1]]['id'])
            for title in titles:
                row = rows[title]
                self.assertRegex(row['id'],r'^[a-f0-9]{32}$')
                self.assertEqual((row['text'],row['state'],row['content_sha256']),
                                 (body,'pending',sha256(body.encode()).hexdigest()))
                self.assertTrue(row['destination'].endswith(row['id']+'.md'))
                css = '#actions li[data-action-id="'+row['id']+'"] pre'
                self.b.expect(f"document.querySelector({json.dumps(css)})?.textContent==={json.dumps(body)}",
                              'exact visible original preview')
            self.assertFalse(self.srv.assistant.actions.root.exists())
            reject, accept = (rows[t] for t in titles)
            def click(row, label, accept_choice):
                css = '#actions li[data-action-id="'+row['id']+'"]'
                source = f"""window.confirm=q=>{{window.reviewQuestion=q;return {str(accept_choice).lower()}}};
                    Array.from(document.querySelectorAll({json.dumps(css+' button')})).find(b=>b.textContent==={json.dumps(label)}).click()"""
                self.b.act(source)
                self.b.expect(f"window.reviewQuestion.includes({json.dumps(row['destination'])})",
                              'confirmation refers to exact reviewed destination')
            click(accept,'批准并写入',False)
            self.assertEqual(len(calls),2)
            self.assertFalse(self.srv.assistant.actions.root.exists())
            click(reject,'拒绝写入',True)
            self.b.expect("document.querySelector('#notice').textContent==='已拒绝，未写入。'",'exact rejection')
            self.assertEqual(calls[-1], {'id':reject['id'],'binding':reject['binding'],'approve':False,'epoch':epoch})
            self.assertFalse(self.srv.assistant.actions.root.exists())

            exports = self.srv.assistant.actions.root
            exports.mkdir(mode=0o700)
            unrelated = exports/'unrelated.md'
            unrelated.write_bytes(b'synthetic owner file')
            before = unrelated.stat()
            click(accept,'批准并写入',True)
            self.b.expect("document.querySelector('#notice').textContent==='已收到文件写入回执。'",
                          'single explicit approved preview written')
            self.assertEqual(calls[-1], {'id':accept['id'],'binding':accept['binding'],'approve':True,'epoch':epoch})
            self.assertEqual(len(calls),4)
            written = {r['title']:r for r in self.api.request(ROOT)['actions']}
            self.assertEqual((written[titles[0]]['state'],written[titles[1]]['state']),('rejected','written'))
            self.assertEqual((exports/(accept['id']+'.md')).read_bytes(),body.encode())
            self.assertFalse((exports/(reject['id']+'.md')).exists())
            self.assertEqual(unrelated.read_bytes(),b'synthetic owner file')
            self.assertEqual((unrelated.stat().st_ino, unrelated.stat().st_mtime_ns),(before.st_ino,before.st_mtime_ns))


if __name__ == '__main__':
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([
        PreviewIdentity('test_two_equal_bodies_have_distinct_bound_ids_and_decisions')
    ])).wasSuccessful())
