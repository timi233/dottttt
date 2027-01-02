"""A spoken calendar correction must replace the old day or request clarification."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request

TZ = timezone(timedelta(hours=8))


class SpokenCalendarDay(TestCase):
    def test_corrected_date_uses_local_calendar_without_eating_a_task_name(self):
        for now, target, expected in (
            (datetime(2027, 1, 1, tzinfo=timezone.utc), "下个月十五号上午九点", "2027-02-15"),
            (datetime(2027, 12, 31, 20, tzinfo=timezone.utc), "下月二十九日上午九点", "2028-02-29"),
            (datetime(2027, 12, 1, tzinfo=timezone.utc), "明年二月二十九日上午九点", "2028-02-29"),
        ):
            with self.subTest(target=target):
                original = "提醒我明天下午三点取书，改到"
                corrected = propose(original + target, now=now, tz=TZ)
                self.assertEqual((corrected.get("preview_local_time"), corrected.get("payload", {}).get("text")),
                                 (expected + "T09:00:00+08:00", "取书"))
                self.assertTrue(corrected["requires_confirmation"])
                title = target + "的资料夹"
                literal = propose(original + title, now=now, tz=TZ)
                self.assertEqual(literal["payload"]["text"], "取书，改到" + title)

    def test_invalid_ambiguous_and_past_dates_never_retain_original_alarm(self):
        for date in ("下个月三十一号", "下月二三号", "下个月十几号", "下月十五或十六号",
                     "下月二十来号", "下月十五、十六号", "下月15或16号", "下月二十多号",
                     "下月015号", "今年二月二十九日", "2095年十三月一日", "本月一日"):
            with self.subTest(date=date):
                p = propose("提醒我明天下午三点取书，改到" + date + "上午九点",
                            now=datetime(2027, 1, 2, tzinfo=timezone.utc), tz=TZ)
                self.assertEqual(p["status"], "clarify")
                self.assertNotIn("payload", p)

    def test_http_preview_confirm_and_cold_receipt(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "calendar.sqlite"
            def call(port, route, body=None):
                status, data = request(port, route, body)
                self.assertEqual(status, 200, data)
                return data
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成取书"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def draft(day):
                    return call(port, route, {"text": "提醒我2095-02-01下午三点取书，改到2095年二月" + day + "号上午九点",
                                              "timezone": "+08:00"})
                self.assertEqual(draft("三十一")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                p = draft("十五")["proposal"]
                self.assertEqual((p["state"], p["preview_local_time"], p["payload"]["text"]),
                                 ("pending", "2095-02-15T09:00:00+08:00", "取书"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                choice = {"id": p["id"], "decision": "approve"}
                saved = call(port, route, choice)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, choice)["proposal"], saved)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], row["due_at"]),
                                 (saved["receipt"]["reminder_id"], "取书", "2095-02-15T01:00:00.000000+00:00"))
