"""Speaker attribution must stay in view while reading a long authorized history row.

Real local WebKitGTK, HTTP and SQLite; no physical phone or model inference.
"""
import json
import unittest

from evidence.mobile import test_phone_recent_history_position_webkit as fixture
from evidence.mobile.test_recent_history_reader_webkit import BOOT, READ


class PhoneHistorySpeaker(unittest.TestCase):
    setUp = fixture.RecentHistoryPosition.setUp
    long_history = fixture.RecentHistoryPosition.long_history

    def test_scrolling_mid_message_keeps_only_its_real_speaker_in_view(self):
        with self.long_history() as (b, probe, draft, wire, before, _control, _phone):
            missing=[]
            for index, (width, height) in enumerate(((320,568), (390,844))):
                with self.subTest(width=width):
                    b.size(width,height); b.activate('#history-action')
                    b.expect("!hist.hidden&&hist.children.length===6","six real authorized rows")
                    # Place the reader on screen as for touch reading. Offset
                    # calculations use only the existing scrollable transcript.
                    b.act("hist.scrollIntoView({block:'center'});hist.focus();"
                          "window.rows=[...hist.children];window.who=i=>rows[i].querySelector('strong');"
                          "window.box=e=>e.getBoundingClientRect();"
                          "window.jump=(i,dy)=>{hist.scrollTop+=box(rows[i]).top-box(hist).top+dy};"
                          "window.shown=i=>{const r=box(who(i)),h=box(hist);return r.top>=h.top-1&&"
                          "r.bottom<=h.bottom+1&&document.elementFromPoint(r.left+2,r.top+r.height/2)===who(i)}")
                    for i, role in ((2, "你"), (3, "助手")):
                        # Read well into the next user's long question; then
                        # cross into the next reply. Never substitute one
                        # sticky label for its neighbour's actual speaker.
                        delta = "hist.clientHeight*1.5" if i==2 else "1"
                        b.act(f"jump({i},{delta})")
                        if i==2:
                            b.expect("box(rows[2]).top<box(hist).top-hist.clientHeight&&"
                                     "box(rows[2]).bottom>box(hist).bottom",
                                     "viewport inside a single question, not at its start or end")
                        label = probe.read(f"who({i}).textContent","original speaker label")
                        self.assertEqual(label, role)
                        coords = probe.read(f"[box(who({i})).top,box(hist).top,box(hist).bottom]","speaker and viewport")
                        if not probe.read(f"shown({i})","speaker at current reading position"):
                            missing.append((width,role,coords))
                        self.assertFalse(probe.read(f"shown({i-1})", "previous speaker must travel with its row"))
                    b.expect("document.activeElement===hist&&d.value==="+json.dumps(draft)+
                             "&&d.selectionStart===2&&d.selectionEnd===6","no draft movement")
                    self.assertEqual(probe.read("rows.map(r=>r.querySelector('p').textContent)","unchanged text"),
                                     [r['text'] for r in before])
                    self.assertEqual(wire.count(READ),index+1)
                    b.activate('#history-action')
                    b.expect("hist.hidden&&!hist.childElementCount&&!hist.textContent","full transcript and labels disposed")
                    self.assertTrue(all(route in (BOOT, READ) for route in wire[wire.index(READ):]))
            self.assertFalse(missing, f"Speaker outside the reading viewport (width, role, positions): {missing!r}")


if __name__=='__main__':
    unittest.main()
