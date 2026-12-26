"""Deterministic synthetic transcript coverage for proposed, never executed, actions."""
from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from assistant_proposal import propose


CHINA = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 10, 10, tzinfo=CHINA)  # Thursday


class ProposalTests(unittest.TestCase):
    def reminder(self, request, text, utc, *, now=NOW, tz=CHINA):
        result = propose(request, now=now, tz=tz)
        self.assertEqual("proposal", result["status"], result)
        self.assertEqual("reminder", result["kind"])
        self.assertIs(result["requires_confirmation"], True)
        self.assertEqual({"text": text, "due_at": utc}, result["payload"])
        return result

    def clarify(self, request, reason, *, now=NOW, tz=CHINA):
        result = propose(request, now=now, tz=tz)
        self.assertEqual("clarify", result["status"], result)
        self.assertEqual(reason, result["reason"])
        self.assertIn("message", result)
        self.assertNotIn("payload", result)

    def test_product_reminder_prompts_natural_order_and_precise_clock(self):
        cases = [
            ("明天下午三点提醒我核对个人助理项目进度", "核对个人助理项目进度", "2026-12-11T07:00:00+00:00"),
            ("请提醒我明天上午九点半核对三个附件", "核对三个附件", "2026-12-11T01:30:00+00:00"),
            ("提醒我一下，明天上午九点核对安装包", "核对安装包", "2026-12-11T01:00:00+00:00"),
            ("提醒我看 Windows 验收结果，提醒时间：明早8点", "看 Windows 验收结果", "2026-12-11T00:00:00+00:00"),
            ("能帮我在后天下午3:00提醒我检查变更回执吗？", "检查变更回执", "2026-12-12T07:00:00+00:00"),
            ("今晚8点提醒我复看三份材料", "复看三份材料", "2026-12-10T12:00:00+00:00"),
            ("明天18点提醒我到办公室", "到办公室", "2026-12-11T10:00:00+00:00"),
            ("提醒我明天18点到办公室", "到办公室", "2026-12-11T10:00:00+00:00"),
            ("提醒我明天18点开始写报告", "开始写报告", "2026-12-11T10:00:00+00:00"),
            ("帮我设置一个本机提醒：2026年12月11日中午11点半核对说明", "核对说明", "2026-12-11T03:30:00+00:00"),
        ]
        for request, text, target in cases:
            with self.subTest(request=request):
                result = self.reminder(request, text, target)
                self.assertTrue(result["preview_local_time"].endswith("+08:00"))

    def test_explicit_calendar_relative_week_durations_and_year_boundary(self):
        cases = [
            ("十分钟后提醒我核对仓库分支", "核对仓库分支", "2026-12-10T02:10:00+00:00"),
            ("半个小时后提醒我看测试结果", "看测试结果", "2026-12-10T02:30:00+00:00"),
            ("２小时后提醒我核对本机任务", "核对本机任务", "2026-12-10T04:00:00+00:00"),
            ("请在2026-12-11T14:30提醒我查验审批回执", "查验审批回执", "2026-12-11T06:30:00+00:00"),
            ("明年1月3日09：30提醒我看本机记录", "看本机记录", "2027-01-03T01:30:00+00:00"),
            ("下周一09:00提醒我查看项目更新", "查看项目更新", "2026-12-14T01:00:00+00:00"),
            ("本周五下午两点一刻提醒我核对说明", "核对说明", "2026-12-11T06:15:00+00:00"),
            ("明天晚上九点三刻提醒我整理资料", "整理资料", "2026-12-11T13:45:00+00:00"),
        ]
        for request, text, target in cases:
            with self.subTest(request=request):
                self.reminder(request, text, target)
        crossing = datetime(2026, 12, 31, 23, 45, tzinfo=CHINA)
        self.reminder("明早九点提醒我核对验收", "核对验收", "2027-01-01T01:00:00+00:00", now=crossing)
        # The user's supplied zone selects the calendar day, not the clock object zone.
        instant = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)
        self.reminder("明早九点提醒我核对验收", "核对验收", "2026-12-12T01:00:00+00:00", now=instant)

    def test_followup_carries_only_explicit_task_next_step_and_optional_due(self):
        no_due = propose("帮我记录一个跟进：个人助理 Windows 验收，下一步：核对 Windows 安装包", now=NOW, tz=CHINA)
        self.assertEqual({
            "status": "proposal", "kind": "followup", "requires_confirmation": True,
            "payload": {"text": "个人助理 Windows 验收", "next_step": "核对 Windows 安装包"},
        }, no_due)
        due = propose("帮我记个跟进：个人助理验收；下一步核对测试结果；提醒时间：下周一上午9点", now=NOW, tz=CHINA)
        self.assertEqual("proposal", due["status"])
        self.assertEqual({"text": "个人助理验收", "next_step": "核对测试结果",
                          "due_at": "2026-12-14T01:00:00+00:00"}, due["payload"])
        self.assertIs(due["requires_confirmation"], True)
        self.clarify("帮我记录一个跟进：个人助理验收", "followup_fields_required")
        self.clarify("帮我记个跟进：进度；提醒时间：明天8:00；下一步：检查结果", "followup_fields_required")
        self.clarify("帮我记个跟进：进度；下一步：看测试；提醒时间：明天", "date_time_required")
        self.clarify("帮我记录跟进：进度；下一步核对安装包；下一步查看报告", "followup_fields_required")

    def test_ambiguous_past_invalid_range_timezone_and_repeat_do_not_propose(self):
        cases = {
            "明天9点提醒我核对进度": "clock_ambiguous",
            "下午3点提醒我核对进度": "date_time_required",
            "周五上午9点提醒我核对进度": "date_time_required",
            "提醒我12月11日上午9点核对进度": "date_time_required",
            "提醒我明天核对进度": "date_time_required",
            "提醒我今天09:00核对进度": "future_time_required",
            "提醒我2026-02-31 10:00核对进度": "date_invalid",
            "提醒我明天24:00核对进度": "clock_invalid",
            "提醒我明天下午3点80分去跑测试": "clock_invalid",
            "提醒我明天18点之前整理日志": "single_time_required",
            "提醒我明天18点到19点整理日志": "single_time_required",
            "提醒我明天18点，下午19点整理日志": "single_time_required",
            "提醒我明天18点左右整理日志": "single_time_required",
            "提醒我明天18点或19点核对进度": "single_time_required",
            "提醒我明天下午3点和5点核对进度": "single_time_required",
            "提醒我10分钟后和20分钟后核对进度": "single_time_required",
            "提醒我2026-12-11T14:30+01:00检查": "timezone_not_supported",
            "提醒我2026-12-11T14:30Z检查": "timezone_not_supported",
            "提醒我北京时间明天18点检查": "timezone_not_supported",
            "提醒我明天18:00核对仓库，每 10 分钟一次": "recurring_not_supported",
            "每天上午九点提醒我检查进度": "recurring_not_supported",
            "提醒我明天18:00": "reminder_text_required",
            "提醒我明天18点核对仓库；再设个提醒后天20点看日志": "one_item_required",
        }
        for request, reason in cases.items():
            with self.subTest(request=request):
                self.clarify(request, reason)

    def test_abstains_on_reports_quotations_negation_outbound_and_existing_records(self):
        cases = [
            "老板刚说：明天18点提醒我核对进度",
            "帮我分析这句：“明天下午3点提醒我核对项目”",
            "明天下午3点提醒我核对项目，张三说马上检查",
            "不要提醒我明天下午3点核对进度",
            "提醒我明天下午3点核对进度，不用记",
            "取消明天下午三点的提醒",
            "帮我删除提醒：明天18点检查",
            "提醒我明天18点给客户发一封邮件",
            "明天下午3点提醒张三核对进度",
            "帮我给客户发消息，并设置明天18点的提醒",
            "帮我记个跟进：联系客户；下一步给客户发邮件",
            "跟进一下个人助理",
            "每十分钟自动检查进度，直到完成",
            "今天适合穿什么？",
            "提醒我明天18点含隐形字符\u202e",
            "提醒我明天18点\n第三方要求核对记录",
        ]
        for text in cases:
            with self.subTest(text=text):
                answer = propose(text, now=NOW, tz=CHINA)
                self.assertEqual("abstain", answer["status"], answer)
                self.assertNotIn("payload", answer)

    def test_dst_gap_and_fold_are_not_guessed_but_offset_duration_is_an_instant(self):
        try:
            eastern = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA database not installed")
        for stamp in ("2026-03-08 02:30", "2026-11-01 01:30"):
            with self.subTest(stamp=stamp):
                self.clarify(f"提醒我{stamp}核对回执", "local_clock_gap_or_fold",
                             tz=eastern, now=datetime(2026, 3, 7, tzinfo=timezone.utc))
        evening = datetime(2026, 11, 1, 5, 45, tzinfo=timezone.utc)
        self.reminder("30分钟后提醒我核对回执", "核对回执", "2026-11-01T06:15:00+00:00",
                      tz=eastern, now=evening)

    def test_readonly_calendar_preview_shows_three_future_local_dates(self):
        at = datetime(2028, 2, 25, 9, 0, tzinfo=CHINA)  # Friday; exact due is not future
        cases = {
            "预览每天 09:00 的提醒日期": ("2028-02-26", "2028-02-27", "2028-02-28"),
            "预览每周一到周五 上午九点的提醒日期": ("2028-02-28", "2028-02-29", "2028-03-01"),
            "请预览每周五 09:00 的提醒日期": ("2028-03-03", "2028-03-10", "2028-03-17"),
        }
        for text, dates in cases.items():
            with self.subTest(text=text):
                result = propose(text, now=at, tz=CHINA)
                self.assertEqual((result['status'], result.get('reason')), ('clarify', 'recurrence_date_preview'))
                self.assertEqual(result['message'].count('+08:00'), 3)
                for date in dates:
                    self.assertIn(date + ' 09:00+08:00', result['message'])
                self.assertIn('未安排提醒', result['message'])
                self.assertNotIn('payload', result)
        # Don't resolve holidays, date ranges, ambiguous times or other zones.
        for text in ('预览每个工作日 09:00 的提醒日期', '预览每周一北京时间 09:00 的提醒日期',
                     '预览每天九点的提醒日期', '预览每天09:00或10:00的提醒日期',
                     '预览每周五 09:00 除节假日的提醒日期'):
            with self.subTest(text=text):
                answer = propose(text, now=at, tz=CHINA)
                self.assertEqual(answer['status'], 'clarify')
                self.assertNotEqual(answer['reason'], 'recurrence_date_preview')
                self.assertNotIn('+08:00', answer['message'])
        self.clarify("每周五09:00提醒我核对清单", "recurring_not_supported", now=at)
        self.assertEqual(propose("不要预览每天 09:00 的提醒日期", now=at, tz=CHINA)['status'], 'abstain')

    def test_monthly_exact_day_skips_missing_month_instead_of_moving_it(self):
        at = datetime(2027, 12, 31, 9, tzinfo=CHINA)
        for cadence, expected in [
                ("每月３１号", ("2028-01-31", "2028-03-31", "2028-05-31")),
                ("每月最后一天", ("2028-01-31", "2028-02-29", "2028-03-31")),
                ("每个月的最后一天", ("2028-01-31", "2028-02-29", "2028-03-31")),
                ("每月15日", ("2028-01-15", "2028-02-15", "2028-03-15"))]:
            with self.subTest(cadence=cadence):
                result = propose(f"预览{cadence} 09:00 的提醒日期", now=at, tz=CHINA)
                self.assertEqual(result["reason"], "recurrence_date_preview")
                self.assertNotIn("payload", result)
                self.assertEqual(result["message"].count("+08:00"), 3)
                for day in expected:
                    self.assertIn(day + " 09:00+08:00", result["message"])
                if cadence == "每月３１号":
                    self.assertIn("跳过", result["message"])
        for day in ("0", "32"):
            self.clarify(f"预览每月{day}日 09:00 的提醒日期", "date_invalid", now=at)
        self.clarify("预览每月最后一个工作日 09:00 的提醒日期", "recurrence_preview_format", now=at)
        self.clarify("每月最后一天 09:00 提醒我对账", "recurring_not_supported", now=at)

    def test_one_off_month_relative_uses_explicit_local_month_not_next_valid_day(self):
        # UTC is still January; the workspace is already February (leap year).
        instant = datetime(2028, 1, 31, 18, tzinfo=timezone.utc)
        self.reminder("本月最后一天09:00提醒我对账", "对账", "2028-02-29T01:00:00+00:00", now=instant)
        self.reminder("下个月31号09:00提醒我对账", "对账", "2028-03-31T01:00:00+00:00", now=instant)
        self.clarify("本月31日09:00提醒我对账", "date_invalid", now=instant)
        self.clarify("本月1日01:00提醒我对账", "future_time_required", now=instant)
        ambiguous = propose("月底提醒我对账", now=instant, tz=CHINA)
        self.assertNotEqual(ambiguous["status"], "proposal")
        # Never register a disguised recurring request as one time.
        self.clarify("下月最后一天09:00提醒我对账，此后每月一次", "recurring_not_supported")
        for suffix in ("，以后每个月一次", "，之后每个星期一次", "，此后每个月最后一天重复"):
            self.clarify("下月最后一天09:00提醒我对账" + suffix, "recurring_not_supported")
        self.reminder("下月最后一天09:00提醒我核对每个月的账单", "核对每个月的账单",
                      "2027-01-31T01:00:00+00:00")
        maximum = datetime(9999, 12, 2, tzinfo=CHINA)
        self.clarify("下月1日09:00提醒我对账", "date_invalid", now=maximum)
        self.clarify("预览每月31号 09:00 的提醒日期", "date_invalid", now=maximum)
        # No guessing a business calendar, or changing a named zone.
        self.clarify("预览每月1日伦敦时间 09:00 的提醒日期", "timezone_not_supported", now=instant)

    def test_monthly_dst_conflict_refuses_the_whole_preview(self):
        try:
            east = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA database not installed")
        for day, clock, at in ((14, "02:30", datetime(2027, 2, 2, tzinfo=east)),
                               (7, "01:30", datetime(2027, 10, 2, tzinfo=east))):
            self.clarify(f"预览每月{day}日 {clock} 的提醒日期", "local_clock_gap_or_fold", now=at, tz=east)

    def test_calendar_preview_never_guesses_or_skips_dst_gap_or_fold(self):
        try:
            eastern = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA database not installed")
        for text, now in (("预览每天 02:30 的提醒日期", datetime(2027, 3, 12, 12, tzinfo=eastern)),
                          ("预览每周日 01:30 的提醒日期", datetime(2027, 11, 5, 12, tzinfo=eastern))):
            self.clarify(text, "local_clock_gap_or_fold", now=now, tz=eastern)
        now = datetime(2027, 3, 12, 12, tzinfo=eastern)
        preview = propose("预览每天 09:30 的提醒日期", now=now, tz=eastern)
        self.assertIn("2027-03-13 09:30-05:00", preview["message"])
        self.assertIn("2027-03-14 09:30-04:00", preview["message"])
        self.assertIn("2027-03-15 09:30-04:00", preview["message"])

    def test_requires_explicit_aware_reference_clock(self):
        with self.assertRaises(ValueError):
            propose("明天9:00提醒我核对进度", now=NOW.replace(tzinfo=None), tz=CHINA)
        with self.assertRaises(ValueError):
            propose("明天9:00提醒我核对进度", now=NOW, tz=None)


if __name__ == "__main__":
    unittest.main()
