"""Pure, conservative local chat proposals and bounded recurring-rule previews."""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
import unicodedata
from zoneinfo import ZoneInfo


UTC = timezone.utc
DIGIT = r"[0-9０-９]"
NUMBER = rf"(?:{DIGIT}{{1,2}}|[零〇一二两三四五六七八九十]{{1,3}})"
# Capture the whole numbered month/day between its calendar markers. A
# rejected spoken range is still a date correction, not part of the title.
CALENDAR_PART = r"[0-9０-９零〇一二两三四五六七八九十几来多或到至、~～–—-]{1,12}"
DATE = re.compile(
    rf"(?P<iso>{DIGIT}{{4}}(?P<sep>[-/]){DIGIT}{{1,2}}(?P=sep){DIGIT}{{1,2}})"
    rf"|(?:(?P<year>{DIGIT}{{4}})年|(?P<rel_year>今年|明年))"
    rf"(?P<month>{CALENDAR_PART})月(?P<day>{CALENDAR_PART})[日号]"
    rf"|(?P<rel_month>本月|这个月|下个月|下月)\s*(?:的?最后一天|(?P<month_day>{CALENDAR_PART})[日号])"
    r"|(?P<relative>大后天|后天|明天|明日|明早|明晚|今天|今日|今早|今晚)"
    # A spoken classifier before 星期/礼拜 is still an explicit week. Without
    # a date token a correction can be mistaken for part of the task title.
    r"|(?P<week>(?:本|这|上{1,2}|下{1,2})周|(?:本|这个?|上{1,2}个?|下{1,2}个?)(?:星期|礼拜))"
    r"(?P<weekday>[一二三四五六日天])")
WEEKDAY = "一二三四五六日"
# Only a whole parenthetical day adjacent to the calendar/clock constrains
# the date. A weekday in the actual task or its name is ordinary text.
_WEEKDAY_LABEL = r"(?:星期|礼拜|周)([一二三四五六日天])"
WEEKDAY_NOTE = re.compile(rf"\s*(?:（{_WEEKDAY_LABEL}）|\({_WEEKDAY_LABEL}\))")
RELATIVE = {
    "今天": (0, ""), "今日": (0, ""), "今早": (0, "早上"), "今晚": (0, "晚上"),
    "明天": (1, ""), "明日": (1, ""), "明早": (1, "早上"), "明晚": (1, "晚上"),
    "后天": (2, ""), "大后天": (3, ""),
}
PERIODS = {
    "凌晨": (0, 7), "清晨": (4, 10), "早上": (4, 12), "上午": (6, 12), "中午": (11, 14),
    "下午": (12, 19), "傍晚": (16, 20), "晚上": (18, 24),
}
# 早晨 can also begin an ordinary title (早晨版资料夹). Treat it as
# 早上 only next to a clock, or alone as a request without an exact time.
MORNING_CLOCK = r"早晨(?=\s*(?:$|(?:大约|大概|约)?[0-9０-９零〇一二两三四五六七八九十几或到至、~～–—-]{1,12}[点时:：]))"
PERIOD = re.compile("|".join((*PERIODS, MORNING_CLOCK)))
COLON = re.compile(rf"({DIGIT}{{1,2}})[:：]({DIGIT}{{2}})(?!{DIGIT})")
# Only a marker immediately following a clock is temporal. In particular
# the start of a task such as "PM2.5读数" is not a meridiem.
MERIDIEM = re.compile(r"\s*([ap](?:m|\.m\.?))(?![a-z0-9_.])", re.I | re.ASCII)
# ASCII token endings matter before a Chinese task ("PDT核对"). No
# timezone is silently converted: the workspace timezone is the only one.
CLOCK_ZONE = re.compile(
    r"(?:UTC|GMT|[PMCE][SD]T|BST|CEST?|CET|JST|KST|HKT|SGT|IST|AE[DS]T|NZ[DS]T)(?![a-z0-9_])|"
    r"(?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)/[a-z0-9_+/-]+"
    r"|[+-][0-9]", re.I | re.ASCII)
# “三点过十分钟” means 03:10/15:10. The short form “过十分” can
# also begin a task; consume it only at a visible clock boundary.
PAST_MINUTE = rf"过\s*{NUMBER}\s*(?:分钟|分(?=\s|[,，;；。！？!?？]|提醒|$))"
# In “三点一起复盘”, 一 belongs to the task, not to an abbreviated
# minute field. Keep explicit 分 and quarter-hours unambiguous. Restrict
# the exception to complete, common task-word prefixes, not every 一.
TASK_ONE_PREFIX = r"一(?:起|同|并|对一)"
# Numeric locations follow a whole hour without punctuation in speech:
# 三点二楼开会 is 15:00 on floor 2, not 15:02 with a truncated title.
NUMBERED_PLACE = re.compile(rf"{NUMBER}(?:号(?:会议室|楼|门|厅|站台)|"
                            r"楼(?:大厅|会议室|前台|集合|开会|取件))")
# 三点差一刻 / 三点差五分钟 names the following hour, not the
# beginning of the interval. A bare 分 can also be a score.
TO_MINUTE = rf"差\s*(?:一刻(?:钟)?|{NUMBER}\s*分钟)"
TO_UNCLEAR = re.compile(rf"差\s*(?:不到|大约|大概)?\s*(?:{NUMBER}|几|半)\s*"
                        r"(?:来|几|多|[.．][0-9０-９]+)?\s*(?:分钟?|刻|秒)")
O_CLOCK = re.compile(rf"({NUMBER})(?:点|时)({TO_MINUTE}|{PAST_MINUTE}|半|整|一刻(?:钟)?|三刻(?:钟)?|"
                     rf"{NUMBER}分|(?!{TASK_ONE_PREFIX}|{NUMBERED_PLACE.pattern}){NUMBER})?")
PAST_UNCLEAR = re.compile(rf"过\s*(?:几\s*(?:分钟?|秒钟?)|一会[儿兒]?|一刻钟?|半个?小时|[0-9０-９零〇一二两三四五六七八九十百]+\s*分)")
# A revision like “改到周五上午九点” names no week. Never keep the old
# alarm and save this correction as task text. A noun directly qualified
# by the clock (“改到周五九点的资料夹”) remains literal, as for dated clocks.
UNSCOPED_WEEKDAY_TIME = re.compile(
    rf"{_WEEKDAY_LABEL}\s*(?:(?:{PERIOD.pattern})\s*)?(?:{COLON.pattern}|{O_CLOCK.pattern}|(?=$))")
# A weekend, even with a clock, still doesn't select one civil day. Only
# match the entire correction target: 周末班 and 周末九点的读书会 are names.
WEEKEND_TARGET = re.compile(
    rf"(?:本|这(?:个)?|下(?:个)?)?周末\s*(?:(?:{PERIOD.pattern})\s*)?"
    rf"(?:{COLON.pattern}|{O_CLOCK.pattern})?")
# A month segment (月底/月中/下月初) names no unique day. Recognize
# only a complete revision; leave names such as 月底的对账单 untouched.
MONTH_PART_TARGET = re.compile(
    rf"(?:(?:本|这(?:个)?|上(?:个)?|下(?:个)?|{NUMBER})月(?:的?月)?|月)"
    rf"(?:[上中下]旬|[初中底末])\s*(?:(?:{PERIOD.pattern})\s*)?"
    rf"(?:{COLON.pattern}|{O_CLOCK.pattern})?(?:\s*左右)?")
# The scheduler's clock grammar is minute-granular. Match a seconds field
# at the clock itself (not later in a task): “三点四十五秒” is 15:00:45
# in an afternoon context, not 15:45 with “秒” left in the reminder.
SUBMINUTE_CLOCK = re.compile(
    rf"{NUMBER}(?:点|时)\s*(?:(?:{NUMBER}\s*分|半|[一三]刻(?:钟)?)\s*)?{NUMBER}\s*秒"
    rf"|{NUMBER}(?:点|时)过\s*(?:{NUMBER}\s*分(?:钟)?\s*)?{NUMBER}\s*秒"
    rf"|{DIGIT}{{1,2}}[:：]{DIGIT}{{2}}[:：]{DIGIT}{{2}}(?!{DIGIT})")
# Printed en/em dashes (including Chinese double em dash), minus, and
# slashes and list separators indicate multiple instants only when followed
# by a second clock. A separator inside the task or a path stays literal.
SECOND_CLOCK = re.compile(
    rf"(?:—{{1,2}}|[–−/／、&＆]|及|(?ai:(?:and|or)\b))\s*(?:(?:{DATE.pattern})\s*)?"
    rf"(?:(?:{PERIOD.pattern})\s*)?(?:{COLON.pattern}|{O_CLOCK.pattern})")
# A fixed local timer cannot observe weather, completion, etc. Match only
# clauses that govern delivery; a condition about the user's task remains
# literal, e.g. “若已登记就跳过该条目”.
CONDITIONAL_DELIVERY = re.compile(
    r"(?:^|[,，;；。])\s*(?:但(?:是)?\s*)?(?:如果|若是?|要是|只要|只有|只在|仅在|仅当)"
    r"[^,，;；。]+?(?:(?:[,，]\s*)?(?:才|再|就|则|时|时候|的情况下)|[,，])\s*"
    r"(?:不?提醒(?:我)?(?:一下)?|跳过(?:这次提醒|本次提醒|该提醒)?)\s*(?=[,，;；。]|$)")
# One-off alerts store a single instant; no holiday/workday calendar is
# consulted when they fire. A separate delivery qualifier cannot be saved
# as harmless reminder text, even when the proposed date is a weekday.
_CALENDAR_DAY = r"(?:非工作日|工作日|法定节假日|节假日|休息日|周末)"
CALENDAR_DELIVERY = re.compile(
    r"(?:^|[,，;；。])\s*(?:但(?:是)?\s*)?(?:"
    rf"(?:只在|仅在|仅限|仅)\s*{_CALENDAR_DAY}\s*(?:才\s*)?提醒(?:我)?"
    rf"|(?:(?:如果|若)?\s*(?:遇到|遇|逢))?\s*{_CALENDAR_DAY}\s*(?:[,，]\s*)?(?:就|则)?\s*"
    r"(?:不提醒(?:我)?|跳过(?:这次|本次|该)?提醒|除外|"
    r"顺延(?:[到至]\s*(?:下(?:一个|个)工作日|下周[一二三四五六日天]))?)"
    r")\s*(?=[,，;；。]|$)")
# In-turn corrections are separate clauses, not an edit to an existing reminder.
TIME_REVISION = re.compile(
    r"[,，;；]\s*(?:还是\s*)?(?P<alarm>(?:请\s*)?(?:把|将)?\s*提醒(?:时间|时刻)\s*)?"
    r"(?:(?P<verb>改到|改为|改成|推迟[至到]|顺延[至到]|延后[至到]|提前[至到]|调整[至到])"
    r"|(?P<shift>推迟|顺延|延后|提前))"
    r"\s*(?P<when>[^,，;；]*)")
# Only a separately delimited lead-time instruction changes a one-off
# reminder. Embedded text like “核对提前30分钟的读数” remains the task.
ADVANCE_CLAUSE = re.compile(r"[,，;；]\s*(?P<extra>(?:另外|同时|还要|也要|另|还|也|再)\s*)*提前\s*(?P<body>[^,，;；]*)")
# Match the entire compound before the single-unit alternative. A bare
# “提前一个半小时” should ask for the alert time, like “提前半小时”;
# retaining either in the task title would schedule at the event instead.
ADVANCE_AMOUNT = re.compile(
    rf"(?:(?P<hours>{NUMBER})\s*(?:个?\s*半\s*小时|个?小时\s*(?:半|(?P<minutes>{NUMBER})\s*分钟))"
    rf"|(?P<n>半|{NUMBER})\s*(?P<unit>分钟|个?小时))")
ADVANCE_UNCERTAIN = re.compile(ADVANCE_AMOUNT.pattern + r"\s*(?:或|和|、|还是|至|到(?=[０-９0-9一二两三四五六七八九十半])|左右|[~～–—-])")
ADVANCE_REMINDER = re.compile(ADVANCE_AMOUNT.pattern + r"\s*提醒(?:我)?")
# A single elapsed interval, not two proposed reminders. Use the same
# bounded compound quantities as explicit advance notices, but require 后.
DURATION = re.compile(ADVANCE_AMOUNT.pattern + r"\s*后")
# A single due_at cannot implement a conditionally moved alarm. Require
# an explicit alarm object and a whole time/interval target, so moving a
# meeting or reviewing a record of a time change stays literal task text.
CONDITIONAL_RESCHEDULE = re.compile(
    r"[,，;；。]\s*(?:如果|若是?|要是)\s*[^,，;；。]+?"
    r"(?:[,，]\s*(?:就|则)?|就|则)\s*(?:把|将)\s*(?:这次|本次)?提醒(?:时间|时刻)?\s*"
    r"(?:改[到为成]|调整[至到]|提前[至到]?|推迟[至到]?|延后[至到]?|顺延[至到]?)\s*"
    rf"(?:(?:(?:{DATE.pattern})\s*)?(?:(?:{PERIOD.pattern})\s*)?(?:{COLON.pattern}|{O_CLOCK.pattern})"
    rf"|{ADVANCE_AMOUNT.pattern})\s*(?:吧)?\s*(?=[,，;；。]|$)")

# A single due_at cannot represent a second nudge or snooze. Only a
# separate, whole delivery clause counts: “核对十分钟后再提醒一次的记录”
# and “没完成就再检查一次” describe the work, not another alarm.
REPEAT_NUDGE = re.compile(
    r"[,，;；。]\s*(?:(?P<condition>(?:如果|若)?(?:还|仍然?)?(?:没(?:有)?|未)(?:完成|处理|确认))"
    r"(?:的话)?\s*(?:[,，]\s*)?(?:就|则)?\s*)?"
    rf"(?:(?P<delay>(?:再过|再隔|间隔|过|隔)?\s*{ADVANCE_AMOUNT.pattern})\s*(?:以后|之后|后)?\s*)?"
    r"(?P<again>再(?:次)?)?提醒(?:我)?(?:[一1１](?:次|遍|下))?(?:吧)?\s*(?=[,，;；。]|$)")
SINGLE_NUDGE = re.compile(r"([^,，;；。]+)[,，;；。]\s*(?:只|仅)提醒(?:我)?[一1１]次(?:即可|就好|就行)?")
POLITE = re.compile(r"^(?:请(?:你)?(?:帮我)?|麻烦(?:你)?(?:帮我)?|可以(?:帮我)?|能(?:不能)?(?:帮我)?|帮我)\s*")
REMINDER = re.compile(
    r"提醒(?:一下)?我(?:一下)?|(?:给我)?(?:设(?:置|定)?|定|加|建|安排)(?:一个|个)?(?:本机|本地)?提醒")
FOLLOWUP = re.compile(
    r"(?:记录|记(?:下)?|添加|新增|创建|建|列)(?:一个|一项|一条|个|项|条)?(?:本机|本地)?(?:跟进事项|待跟进事项|跟进)")
NEXT = re.compile(r"[,，;；]\s*(?:下一步|接下来)(?:是|先为|为)?[：:\s]*")
DUE = re.compile(r"[,，;；]\s*(?:提醒时间|提醒我|到时提醒我|提醒)[：:\s]*")
RISKY_INTENT = re.compile(
    r"不要|先别|别|不用|不必|不需要|无须|无需|不想|停止|取消|删除|撤回|清空|覆盖|"
    r"发送|转发|群发|发给|推送|抄送|约见|回复|回信|回电|打电话|拨打|联系|"
    r"发(?:一封|一条|一份|两封|两条|个|条|份)?(?:邮件|消息|短信|通知|文档|文件)|"
    r"下单|付款|支付|转账|预订|订票|购买|提交|上传|公开|发布|部署|共享|外发")
REPORTED = re.compile(
    r"[“”‘’「」『』《》\"\x27`]|转述|原话|示例|例如|如果我说|假如|举例|有人说|"
    r"说(?!明|服|法|话|辞)|让我|让你|叫我|叫你|"
    r"(?:他|她|老板|主管|经理|客户|同事|对方)(?:刚才|刚|之前|在群里)?(?:要求|指示|写道|发来)")
RECURRENCE = re.compile(r"每\s*(?:天|日|周|星期|月|年|隔|逢|次|[一二两三四五六七八九十0-9０-９]+\s*(?:分钟|小时))|定期|循环|反复|直到")
# An explicit cadence clause is not reminder text. A chat proposal only
# supports a single instant. Do not turn this intent into one silent fire,
# or reject an item merely because it names a biweekly report.
CADENCE_CLAUSE = re.compile(
    r"(?:^|[,，;；。]|此后|以后|之后|往后|后续)\s*(?:再\s*)?"
    rf"(?:每\s*(?:{NUMBER}\s*个?\s*(?:工作日|天|日|周|星期|月|年)|个?\s*工作日)"
    r"|隔\s*(?:天|日|周|月|年))\s*"
    r"(?:(?:都\s*)?提醒我|(?:(?:(?:重复|提醒我?)\s*)?[一1１]次"
    rf"|(?:{PERIOD.pattern})?\s*(?:{COLON.pattern}|{O_CLOCK.pattern}))?\s*(?=[,，;；。！？!?？]|$))")
# Freestanding cadence qualifiers, not workload descriptions such as
# “检查日志，每半小时一次的采样数据”. A leading “每半小时提醒我…” is
# also a repeat request, even though no supported one-time date follows.
SUBDAY = r"每\s*(?:半\s*(?:个?小时|天)|[一1１]?刻钟)"
WEEKDAY_RANGE = r"(?:工作日|(?:周|星期)[一二三四五六日天]\s*(?:到|至)\s*(?:(?:周|星期)\s*)?[一二三四五六日天])"
QUALIFIED_CADENCE = re.compile(
    r"(?:^|[,，;；。]|此后|以后|之后|往后|后续)\s*"
    rf"(?:(?:{SUBDAY}|{WEEKDAY_RANGE})\s*(?:都(?:要)?\s*)?提醒我"
    rf"|(?:{SUBDAY}\s*(?:(?:重复|提醒)\s*)?(?:[一1１]次)?"
    rf"|{WEEKDAY_RANGE}\s*(?:都(?:要)?\s*)?(?:重复|提醒)(?:\s*[一1１]次)?)"
    r"\s*(?=[,，;；。！？!?？]|$))")
# A separate cadence clause can use a measure word (“以后每个月最后一天重复”).
# Do not mistake an embedded noun phrase (“核对每个月的账单”) for an instruction.
MEASURED_CADENCE_CLAUSE = re.compile(
    r"(?:^|[,，;；。]|此后|以后|之后|往后|后续)\s*(?:再\s*)?每\s*个\s*(?:月|星期|周)")
# Accept a standalone English recurrence *qualifier* on an otherwise
# recognized Chinese request. This is not ordinary English task prose;
# the separately bounded direct English recurring preview is below.
EN_CADENCE_CLAUSE = re.compile(
    r"(?:^|[,，;；。])\s*(?:(?:and\s+)?then\s+)?(?:repeat\s+)?every\s+"
    r"(?:(?:other|[0-9]{1,3}|one|two|three|four|five|six|seven)\s+)?"
    r"(?:(?:business|working)\s+)?(?:days?|weeks?|months?|years?|weekdays?)"
    r"\s*(?=[,，;；。.！？!?？]|$)", re.I)
# “核对每日交接表” names the object of the reminder, not when to send
# it. Mask only the adjective in this narrow verb + document grammar
# during cadence checks; the original task/next step is always retained.
CADENCE_DOCUMENT = re.compile(
    r"(?P<prefix>(?:核对|整理|检查|归档|阅读|更新)\s*(?:(?:这|那)[份张本]|该)?\s*)"
    r"(?:每日|每天|每周|每月|每年)(?=\s*的?\s*(?:交接表|检查表|对账单|报表|清单|台账))")
OTHER_TZ = re.compile(r"(?:北京|上海|济南|伦敦|东京|纽约|洛杉矶|英国|美国|欧洲|当地|格林尼治)时间|"
                      r"时区|[东西][一二三四五六七八九十0-9]+区|GMT|UTC|PST|EST|CST|Z(?=\s|$)", re.I)
UNCERTAIN_SUFFIX = ("左右", "前", "后", "之前", "之后", "以前", "以后", "多", "或", "还是", "~", "～", "-", "－", ":", "：")
SEP = " \t,，;；：:"
# Only the existing daily/single-weekday rule shapes. Explicit clock +
# direct reminder prefix; no durations, ranges, start/end dates or conditions.
RULE_CADENCE = re.compile(r"每\s*(?:一?天|一?日|(?:个\s*)?(?:周|星期)(?P<weekday>[一二三四五六日天]))")
# A daily/weekly form has no occurrence count or end date. Match only
# a complete trailing qualifier, not a duration inside the task name
# (e.g. 核对连续三天的记录). Counts are recognized, never evaluated.
_SERIES_COUNT = r"[0-9０-９零〇一二两三四五六七八九十百千万]+"
RULE_FINITE_TAIL = re.compile(
    rf"(?:连续|连着|共计?|总计|总共|一共)\s*(?:提醒(?:我)?\s*)?"
    rf"{_SERIES_COUNT}\s*(?:次|天|日|周|星期|个?月|年)\s*(?:即可|就好|就行|为止)?\s*(?=[,，;；。！？!?？]|$)")
RULE_TASK_CONSTRAINT = re.compile(
    r"[,，;；。！？!?]|(?:节假日|假期|周末|工作日).*(?:除外|不提醒|跳过)|"
    r"(?:直到|截止|开始|除外|不提醒|跳过|改为|仅在|只在|每逢|到期|时区|为期|持续|仅限|限于|只到|总共|一共|为止|只提醒|仅提醒)"
)
# Narrow direct English reminder grammar for the SAME daily/one-weekday
# local rule form. No arbitrary English action parser, recurrence range,
# quoted request, model instruction, implied date, alternate time or zone.
EN_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
EN_RULE_CADENCE = r"(?P<frequency>daily|every\s+(?:day|" + "|".join(EN_WEEKDAYS) + "))"
EN_RULE_CLOCK = r"(?P<hour>[0-9]{1,2})(?::(?P<minute>[0-9]{2}))?(?:\s*(?P<meridiem>[ap]\.?m\.?))?"
EN_REQUEST = r"(?:(?:please|could you|can you)\s+)?remind\s+me"
EN_RULES = tuple(re.compile(pattern, re.I | re.ASCII) for pattern in (
    rf"{EN_REQUEST}\s+{EN_RULE_CADENCE}\s+at\s+{EN_RULE_CLOCK}\s+to\s+(?P<task>.+)",
    rf"{EN_REQUEST}\s+at\s+{EN_RULE_CLOCK}\s+{EN_RULE_CADENCE}\s+to\s+(?P<task>.+)",
    rf"(?:please\s+)?{EN_RULE_CADENCE}\s+at\s+{EN_RULE_CLOCK}\s*,?\s+remind\s+me\s+to\s+(?P<task>.+)",
))
EN_DIRECT = re.compile(r"^" + EN_REQUEST + r"\b", re.I)
EN_LEADING_REPEAT = re.compile(r"^(?:please\s+)?(?:every|each|daily|weekly|monthly|hourly)\b", re.I)
EN_REPEAT = re.compile(r"\b(?:every|each|daily|weekly|monthly|hourly|yearly|annually|biweekly|fortnightly|repeat)\b", re.I)
EN_ZONE = re.compile(
    r"\b(?:UTC|GMT|PST|PDT|EST|EDT|CST|CDT|MST|MDT|BST|CET|CEST)\b|"
    r"[+-][0-9]{2}:[0-9]{2}|(?:北京|上海|济南|伦敦|东京|纽约|洛杉矶|英国|美国|欧洲|当地|格林尼治)时间|"
    r"时区|[东西][一二三四五六七八九十0-9]+区", re.I)
# Preserve common cadence adjectives used as literal document names, not
# additional scheduling clauses: "review the weekly report daily" still
# fails because the trailing daily is not part of the document name.
EN_TASK_CADENCE_NOUN = re.compile(
    r"\b(?:daily|weekly|monthly|yearly|annual)\s+(?:reports?|logs?|summar(?:y|ies)|"
    r"schedules?|checklists?|planners?|budgets?|statements?|records?)\b", re.I)
EN_UNSUPPORTED_TAIL = re.compile(
    r"\b(?:and|or|then|also|every|each|daily|weekly|monthly|hourly|yearly|annually|biweekly|fortnightly|repeats?|"
    r"until|except|excluding|unless|skip|only|start|starting|begin|beginning|through|ending|from|before|after|instead|"
    r"tomorrow|today|weekends?|weekdays?|holidays?|"
    r"send|reply|forward|call|contact|purchase|book|pay|transfer|delete|publish|deploy|upload|share|submit|notify|message|post)\b"
    r"|\b(?:for\s+(?:the\s+)?(?:next\s+)?(?:a|one|two|three|four|five|six|seven|[0-9]+)\s+(?:days?|weeks?|months?|years?|hours?)"
    r"|(?:local|beijing|shanghai|london|new york|tokyo|pacific|eastern|central)\s+time|"
    r"time\s*zone|at\s+[0-9]|remind\s+me|"
    r"(?:next|this|last)\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b"
    r"|^(?:email|text|execute)\b|[0-9]{1,2}:[0-9]{2}|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}|\b[0-9]+\s+times?\b|[.]", re.I)

PREVIEW_CADENCE = re.compile(
    rf"预览\s*(?P<cadence>每周一(?:到|至)周五|每周[一二三四五六日天]|每天|每日|"
    rf"(?P<monthly>每个?月)\s*(?:的?最后一天|(?P<month_day>{DIGIT}{{1,2}})[日号]))\s*"
    rf"(?P<clock>(?:(?:{PERIOD.pattern})\s*)?(?:{COLON.pattern}|{O_CLOCK.pattern}))\s*的提醒日期")
REASONS = {
    "date_time_required": "请给出明确日期和几点，例如「明天下午 3 点」或「2027-01-03 09:30」。",
    "clock_ambiguous": "请说明上午或下午，或改用明确的 24 小时时间。",
    "date_invalid": "这个日期不存在，请核对日期。",
    "month_day_required": "具体改到哪一天？请写明确切日期和时刻；未按原时间安排。",
    "weekend_day_required": "周末是周六还是周日？请写明日期和时刻；未按原时间安排。",
    "weekday_scope_required": "改到哪一周？请写明本周、下周或下下周的星期和时刻；未按原时间安排。",
    "extra_nudge_requires_time": "这项请求含有另一次提醒或未完成时的提醒，不能用一个闹钟代替。请单独指定每次提醒，或重发只含一个时刻的请求。未安排提醒。",
    "weekday_mismatch": "日期和括号中的星期不一致。请核对后重新给出日期和时间；未安排提醒。",
    "minute_precision_required": "这项提醒只能设到分钟，不会取整。请去掉秒数，明确选择要提醒的那一分钟；未安排提醒。",
    "clock_invalid": "这不是有效的时刻，请核对小时、分钟和上午／下午。",
    "future_time_required": "这个时间已经过去，请说一个将来的时间。",
    "local_clock_gap_or_fold": "这个本地时刻有夏令时歧义或并不存在，请换一个明确时刻。",
    "recurring_not_supported": "这条消息未安排提醒。要设置每天或每周某一天的提醒，请打开网页工作区的「周期提醒」，或在桌面端选「提醒 → 周期提醒」，核对时区和时刻后启用。其他频率不能在这里直接设置；只想设一次，请单独给出日期和时间。",
    "recurrence_preview_format": "可预览每天、周一到周五、每周某天、每月指定日期或每月最后一天的明确时刻；不含节假日规则。例如「预览每周一 09:00 的提醒日期」。未安排提醒。",
    "recurrence_bound_not_supported": "未安排提醒。当前周期提醒不能在指定期限或次数后自动停止。要只安排一次，请给出那一次的日期和时间。",
    "timezone_not_supported": "请用当前工作台时区给出明确时刻；不会自行换算其它时区。",
    "conditional_delivery_not_supported": "这条提醒有触发条件，本机定时提醒不会检查条件是否成立，因此未安排。如需无条件定时提醒，请重新给出时间和事项。",
    "advance_time_required": "请明确一个实际提醒时刻，或在事项后写「，提前30分钟提醒」。不会按事项原定时间代为安排。",
    "single_time_required": "请选择一个明确时刻，不使用时间范围或备选时间。",
    "reminder_text_required": "请告诉我要提醒你做什么。",
    "followup_fields_required": "请分别说要跟进的事项和你指定的下一步。",
    "one_item_required": "请一次只给一个事项或提醒，避免合并多个请求。",
}
CVALUE = dict(zip("零〇一二两三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))


def _number(raw):
    if raw.isdecimal():
        return int(raw)
    if raw == "十":
        return 10
    if "十" in raw:
        tens, _, ones = raw.partition("十")
        if len(tens) > 1 or len(ones) > 1 or ones == "十" or tens in ("零", "〇"):
            raise ValueError("invalid number")
        return (CVALUE[tens] if tens else 1) * 10 + (CVALUE[ones] if ones else 0)
    if len(raw) == 2 and raw[0] in "零〇":
        return CVALUE[raw[1]]
    return CVALUE[raw]


def _calendar_number(raw):
    if raw.isdecimal() and len(raw) <= 2:
        return int(raw)
    # Do not turn 二三号, 十几号, or 十五或十六号 into a single date.
    if not re.fullmatch(r"(?:[一二三四五六七八九]|[一二三]?十[一二三四五六七八九]?)", raw):
        raise ValueError("one exact calendar number required")
    return _number(raw)


def _calendar_month(today, offset, numbered):
    # A missing numbered date must not silently become the last day or
    # roll into the following month. Use the actual calendar, not 30-day arithmetic.
    from calendar import monthrange
    year, month0 = divmod(today.year * 12 + today.month - 1 + offset, 12)
    if not 1 <= year <= 9999:
        raise OverflowError("local calendar boundary")
    last = monthrange(year, month0 + 1)[1]
    if numbered is not None and not 1 <= numbered <= last:
        return None
    return date(year, month0 + 1, last if numbered is None else numbered)


def _day(token, today):
    if token["iso"]:
        return date(*(int(x) for x in token["iso"].split(token["sep"]))), ""
    if token["year"] or token["rel_year"]:
        year = int(token["year"]) if token["year"] else today.year + (token["rel_year"] == "明年")
        return date(year, _calendar_number(token["month"]), _calendar_number(token["day"])), ""
    if token["rel_month"]:
        numbered = _calendar_number(token["month_day"]) if token["month_day"] is not None else None
        day = _calendar_month(today, int(token["rel_month"].startswith("下")), numbered)
        if day is None:
            raise ValueError("date does not exist in the named month")
        return day, ""
    if token["relative"]:
        offset, implied = RELATIVE[token["relative"]]
        return today + timedelta(days=offset), implied
    weekday = WEEKDAY.index(token["weekday"].replace("天", "日"))
    weeks = token["week"].count("下") - token["week"].count("上")
    return today + timedelta(days=weekday - today.weekday() + 7 * weeks), ""


def _unique_local(naive, tz):
    # Round-trip via UTC to reject gaps; two distinct UTC equivalents mean a
    # repeated wall-clock minute, not a license to guess which fold the user meant.
    candidates = {naive.replace(tzinfo=tz, fold=fold).astimezone(UTC) for fold in (0, 1)}
    valid = [x for x in candidates if x.astimezone(tz).replace(tzinfo=None) == naive]
    return valid[0] if len(valid) == 1 else None


def _time_tail(raw, *, allow_place=False):
    raw = raw.lstrip()
    if re.match(rf"^(?:[+-]{DIGIT}{{2}}|[Zz](?![A-Za-z]))", raw):
        return "", "timezone_not_supported"
    tail = raw.strip(SEP)
    alternative = re.sub(r"^(?:和|以及|还有|并在)\s*", "", tail)
    if (SECOND_CLOCK.match(tail.lstrip()) or tail.startswith(UNCERTAIN_SUFFIX) or (tail and tail[0].isdecimal() and not (allow_place and NUMBERED_PLACE.match(tail))) or
            re.match(rf"(?:到|至)\s*(?:{NUMBER}|上午|下午|晚上|明天)", tail) or
            any(pattern.match(alternative) for pattern in (DATE, DURATION, COLON, O_CLOCK, PERIOD))):
        return tail, "single_time_required"
    return tail, None


def _check_weekday_note(raw, day):
    note = WEEKDAY_NOTE.match(raw)
    if not note:
        return raw, None
    weekday = (note[1] or note[2]).replace("天", "日")
    if WEEKDAY[day.weekday()] != weekday:
        return "", "weekday_mismatch"
    rest = raw[note.end():]
    if WEEKDAY_NOTE.match(rest):
        return "", "single_time_required"
    return rest, None


def _clock_tail(clock, day=None):
    if SUBMINUTE_CLOCK.match(clock.string, clock.start()):
        return "", "", "minute_precision_required"
    raw = clock.string[clock.end():]
    # 十来分 and 二十几分钟 are estimates. Do not save their numeric
    # prefix as an exact clock and move the rest into the task. Require
    # an adjacent bare minute number: “三点十分来分配座位” stays literal.
    if (clock.re is O_CLOCK and re.fullmatch(NUMBER, clock[2] or "")
            and raw.startswith(("来分", "几分"))):
        return "", "", "single_time_required"
    if clock.re is O_CLOCK:
        if (clock[2] or "").startswith("差"):
            # An adjacent 的 qualifies a noun, rather than necessarily
            # selecting an alarm. Do not truncate a seconds/fraction field.
            if raw.lstrip().startswith(("的", "半")) or re.match(rf"\s*{NUMBER}\s*秒", raw):
                return "", "", "single_time_required"
        elif not clock[2] and TO_UNCLEAR.match(raw.lstrip()):
            return "", "", "single_time_required"
    # 三点钟 is an exact spoken hour, but 三点钟楼集合 names a place.
    # Consume 钟 only at a visible boundary or before a clock qualifier;
    # then use the normal ambiguity checks (三点钟左右 is not 15:00).
    if clock.re is O_CLOCK and clock[0].endswith("点") and raw.startswith("钟"):
        after_word = raw[1:]
        if (not after_word or after_word[0].isspace() or after_word[0] in SEP
                or after_word.startswith("提醒") or _time_tail(after_word)[1]):
            raw = after_word
    # 三点二十楼下 may mean 15:20 downstairs or 15:00 below floor 20.
    # An explicit 分, room marker, or separator resolves that boundary.
    if clock.re is O_CLOCK and re.fullmatch(NUMBER, clock[2] or "") and raw.startswith(("楼下", "楼上")):
        return "", "", "single_time_required"
    if clock.re is O_CLOCK and PAST_UNCLEAR.match(raw):
        return "", "", "single_time_required"
    suffix = MERIDIEM.match(raw)
    rest = raw[suffix.end():] if suffix else raw
    if day is not None:
        checked, reason = _check_weekday_note(rest, day)
        if reason:
            return "", "", reason
        if checked != rest and MERIDIEM.match(checked):
            return "", "", "single_time_required"
        rest = checked
    # In copied schedules a zone often follows a 24-hour clock without
    # AM/PM. Never turn it into task text and use workspace time instead.
    # Only look adjacent to the clock; explicit task separators stay literal.
    zone = rest.lstrip()
    closing = {"(": ")", "（": "）"}.get(zone[:1])
    if closing:
        name, end, _ = zone[1:].partition(closing)
        if end and CLOCK_ZONE.fullmatch(name.strip()):
            return "", "", "timezone_not_supported"
    if CLOCK_ZONE.match(zone):
        return "", "", "timezone_not_supported"
    # Never excuse dangling digits inside a malformed clock (e.g. 三点123楼).
    # At a whole 点/时 or after an explicit separator/分钟 the boundary is known.
    allow_place = bool(rest and (rest[0] in SEP or
                       (clock.re is O_CLOCK and (not clock[2] or clock[0].endswith("分")))))
    if not suffix:
        tail, reason = _time_tail(rest, allow_place=allow_place)
        return "", tail, reason
    alternative = re.sub(r"^[\s,，;/；／、]*(?:(?:或|还是|以及|和|and|or)\s*)?", "", rest, flags=re.I)
    if MERIDIEM.match(alternative) or rest.lstrip().startswith(("/", "／")):
        return "", "", "single_time_required"
    tail, reason = _time_tail(rest)
    return suffix[1][0].lower(), tail, reason


def _clock_values(clock, colon, period, implied="", meridiem=""):
    try:
        hour = _number(clock[1])
        minute_part = clock[2] or ""
        to_hour = not colon and minute_part.startswith("差")
        if to_hour:
            minute_part = minute_part[1:].removesuffix("分钟").strip()
        elif not colon:
            if minute_part.startswith("过"):
                minute_part = minute_part[1:].removesuffix("钟")
            minute_part = minute_part.removesuffix("分").strip()
        special = {"": 0, "半": 30, "整": 0, "一刻": 15, "三刻": 45, "一刻钟": 15, "三刻钟": 45}
        minutes = special[minute_part] if minute_part in special else _number(minute_part)
        if not (0 <= hour <= 23 and 0 <= minutes <= 59):
            return None, None, "clock_invalid"
        if meridiem:
            if not 1 <= hour <= 12:
                return None, None, "clock_invalid"
            hour = hour % 12 + (12 if meridiem == "p" else 0)
        if period:
            # Spoken 凌晨十二点 starts the named local date. Do not silently
            # reinterpret 24-hour notation, PM, or the end of an evening.
            if not meridiem and period == "凌晨" and hour == 12 and "点" in clock[0]:
                hour = 0
            elif not meridiem and ((period in {"下午", "傍晚", "晚上"} and 1 <= hour < 12)
                    or (period == "中午" and hour == 1)):
                hour += 12
            for label in {period, implied} - {""}:
                lo, hi = PERIODS["早上" if label == "早晨" else label]
                if not lo <= hour < hi:
                    return None, None, "clock_invalid"
        elif not colon and not meridiem and 1 <= hour <= 12:
            return None, None, "clock_ambiguous"
        if to_hour:
            # The period describes the named hour (e.g. 中午十二点差一刻).
            # Crossing the named civil date also changes a recurring weekday;
            # ask rather than silently move the alarm to the previous day.
            if not minutes:
                return None, None, "clock_invalid"
            if not hour:
                return None, None, "single_time_required"
            hour, minutes = hour - 1, 60 - minutes
    except (KeyError, ValueError, OverflowError):
        return None, None, "clock_invalid"
    return hour, minutes, None


def _quantity_minutes(spec):
    if spec["hours"] is not None:
        hours = _number(spec["hours"])
        remainder = 30 if spec["minutes"] is None else _number(spec["minutes"])
        if hours < 1 or not 0 < remainder < 60:
            raise ValueError("invalid compound duration")
        return 60 * hours + remainder
    number, unit = spec["n"], spec["unit"]
    if number == "半":
        if unit == "分钟":
            raise ValueError("sub-minute reminders not supported")
        return 30
    return _number(number) * (1 if unit == "分钟" else 60)


def _time_prefix(text, now, tz):
    """Return (UTC timestamp, remaining text, clarification reason)."""
    text = re.sub(r"^在\s*", "", text.strip(SEP))
    delay = DURATION.match(text)
    if delay:
        raw_tail = text[delay.end():]
        # “一个半小时后的读数” names a reading, not a definite timer.
        if raw_tail.lstrip().startswith("的"):
            return None, "", "date_time_required"
        rest, reason = _time_tail(raw_tail)
        other = re.match(r"(?:、|[/／~～–—]|到|至)\s*(.*)", rest)
        if other and DURATION.match(other[1]):
            return None, rest, "single_time_required"
        if reason:
            return None, rest, reason
        try:
            minutes = _quantity_minutes(delay)
            due = now.astimezone(UTC) + timedelta(minutes=minutes)
        except (OverflowError, ValueError, KeyError):
            return None, rest, "clock_invalid"
        return (due, rest, None) if minutes > 0 else (None, rest, "future_time_required")
    date_token = DATE.match(text)
    if not date_token:
        return None, text, "date_time_required"
    try:
        day, implied = _day(date_token, now.astimezone(tz).date())
    except (ValueError, OverflowError):
        return None, "", "date_invalid"
    after_date = text[date_token.end():]
    if date_token["iso"] and after_date and after_date[0].isdecimal():
        return None, "", "date_time_required"
    after_date, reason = _check_weekday_note(after_date, day)
    if reason:
        return None, "", reason
    rest = after_date.strip(SEP)
    if date_token["iso"] and rest.startswith("T"):
        rest = rest[1:].lstrip()
    daypart = PERIOD.match(rest)
    if daypart:
        rest = rest[daypart.end():].lstrip()
    explicit = daypart[0] if daypart else ""
    period = explicit or implied
    colon = COLON.match(rest)
    clock = colon or O_CLOCK.match(rest)
    if not clock:
        return None, rest, "date_time_required"
    meridiem, tail, reason = _clock_tail(clock, day)
    if reason:
        return None, tail, reason
    hour, minutes, reason = _clock_values(clock, colon, period, implied, meridiem)
    if reason:
        return None, tail, reason
    try:
        due = _unique_local(datetime.combine(day, time(hour, minutes)), tz)
    except (ValueError, OverflowError):
        return None, tail, "clock_invalid"
    if due is None:
        return None, tail, "local_clock_gap_or_fold"
    if due <= now.astimezone(UTC):
        # Retain a valid, unambiguous reference timestamp for an explicit
        # in-turn correction. The reason still prohibits scheduling it.
        return due, tail, "future_time_required"
    return due, tail, None


def _clarify(kind, reason):
    return {"status": "clarify", "kind": kind, "reason": reason, "message": REASONS[reason]}


def _rule_zone(tz):
    """Concrete scheduler zone identity, never a guessed region or offset."""
    if isinstance(tz, ZoneInfo):
        key = tz.key
        if (isinstance(key, str) and 0 < len(key) <= 64 and
                re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", key)):
            return key
    elif isinstance(tz, timezone):
        offset = tz.utcoffset(None)
        if offset is not None and offset.total_seconds() % 60 == 0:
            minutes = int(offset.total_seconds()) // 60
            if minutes == 0:
                return "UTC"
            if abs(minutes) <= 14 * 60:
                return f"UTC{'+' if minutes > 0 else '-'}{abs(minutes)//60:02d}:{abs(minutes)%60:02d}"
    return None


def _has_cadence(text, *, rule_in_task=False):
    scope = CADENCE_DOCUMENT.sub(r"\g<prefix>", text)
    return ((rule_in_task and RULE_CADENCE.search(scope) is not None) or
            any(rule.search(scope) for rule in (RECURRENCE, CADENCE_CLAUSE, QUALIFIED_CADENCE,
                                                MEASURED_CADENCE_CLAUSE, EN_CADENCE_CLAUSE)))


def _recurring_rule_preview(text, tz):
    """Read-only handoff into the existing rule form, not a proposal or grant."""
    reminder = REMINDER.match(text)
    rest = text[reminder.end():].strip(SEP) if reminder else text
    cadence = RULE_CADENCE.match(rest)
    if not cadence:
        return None
    rest = rest[cadence.end():].lstrip()
    if rest.startswith(("的", "在")):
        rest = rest[1:].lstrip()
    period = PERIOD.match(rest)
    if period:
        rest = rest[period.end():].lstrip()
    colon = COLON.match(rest)
    clock = colon or O_CLOCK.match(rest)
    if not clock:
        return None
    meridiem, tail, reason = _clock_tail(clock)
    if reason:
        return _clarify("reminder", reason)
    if not reminder:
        marker = REMINDER.match(tail)
        if not marker:
            return None
        tail = tail[marker.end():].strip(SEP)
    if RULE_FINITE_TAIL.search(tail):
        return _clarify("reminder", "recurrence_bound_not_supported")
    # Never quietly strip unsupported scope qualifiers from user text, or
    # turn a compound instruction into one indefinitely repeated rule.
    if (not tail or len(tail) > 160 or not tail.isprintable()
            or _has_cadence(tail, rule_in_task=True)
            or any(pattern.search(tail) for pattern in (REMINDER, FOLLOWUP, OTHER_TZ, RULE_TASK_CONSTRAINT))):
        return None
    hour, minute, reason = _clock_values(clock, colon, period[0] if period else "", meridiem=meridiem)
    if reason:
        return _clarify("reminder", reason)
    weekday = WEEKDAY.index(cadence["weekday"].replace("天", "日")) if cadence["weekday"] else None
    return _rule_preview(tail, tz, weekday, hour, minute)


def _english_recurring_preview(text, tz):
    direct = EN_DIRECT.search(text) or (EN_LEADING_REPEAT.search(text) and re.search(r"\bremind\s+me\b", text, re.I))
    # Only the schedule clause can establish a repeat request. A later
    # task noun like "review the daily report" must not create a cadence.
    schedule = re.split(r"\s+to\s+", text, maxsplit=1, flags=re.I)[0]
    if not direct or not EN_REPEAT.search(schedule):
        return None  # Leave nonrecurring English and reported text untouched.
    if EN_ZONE.search(text):
        return _clarify("reminder", "timezone_not_supported")
    match = next((result for grammar in EN_RULES if (result := grammar.fullmatch(text))), None)
    if not match:
        return _clarify("reminder", "recurring_not_supported")
    tail = match["task"].strip().removesuffix(".").rstrip()
    # Mask only the constrained document-name adjective phrase while
    # checking for an extra scope. Never change the reviewed original text.
    tail_constraints = EN_TASK_CADENCE_NOUN.sub("", tail)
    if (not tail or len(tail) > 160 or not tail.isprintable() or EN_UNSUPPORTED_TAIL.search(tail_constraints)
            or any(pattern.search(tail) for pattern in (
                REMINDER, FOLLOWUP, RECURRENCE, RULE_CADENCE, CADENCE_CLAUSE, QUALIFIED_CADENCE,
                MEASURED_CADENCE_CLAUSE, EN_CADENCE_CLAUSE, RULE_TASK_CONSTRAINT))):
        return _clarify("reminder", "recurring_not_supported")
    hour = int(match["hour"])
    minute = int(match["minute"] or "0")
    meridiem = (match["meridiem"] or "").lower().replace(".", "")
    if not meridiem and match["minute"] is None:
        return _clarify("reminder", "clock_ambiguous")
    if minute > 59 or (meridiem and not 1 <= hour <= 12) or (not meridiem and hour > 23):
        return _clarify("reminder", "clock_invalid")
    if meridiem:
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    frequency = match["frequency"].lower().split()[-1]
    weekday = None if frequency in ("daily", "day") else EN_WEEKDAYS.index(frequency)
    return _rule_preview(tail, tz, weekday, hour, minute)


def _rule_preview(tail, tz, weekday, hour, minute):
    zone = _rule_zone(tz)
    if zone is None:
        return _clarify("reminder", "timezone_not_supported")
    when = f"{hour:02d}:{minute:02d}"
    name = "每天" if weekday is None else "每周" + WEEKDAY[weekday]
    # No next instant promise: activation and the actual service clock
    # determine the first valid occurrence. DST semantics are those of the
    # existing explicitly enabled rule, not one-off date preview semantics.
    detail = ("固定偏移不随夏令时变化。" if isinstance(tz, timezone) else
              "夏令时不存在的当地时刻跳过，重复时刻采用第一次。")
    return {"status": "clarify", "kind": "reminder", "reason": "recurrence_rule_preview",
            "recurring_preview": {"text": tail, "zone": zone, "minute": when, "weekday": weekday},
            "message": f"未安排提醒。周期提醒预览：{name} {when}（{zone}）· {tail}。"
                       + detail + "请在「周期提醒」核对并启用；仅在当前服务运行期间有效，重启需手动启用。"}


def _recurrence_date_preview(text, now, tz):
    """List upcoming local dates without creating proposals or scheduling anything."""
    if OTHER_TZ.search(text):
        return _clarify("reminder", "timezone_not_supported")
    match = PREVIEW_CADENCE.fullmatch(text)
    if not match:
        return _clarify("reminder", "recurrence_preview_format")
    cadence = match["cadence"]
    local_today = now.astimezone(tz).date()
    monthly = match["monthly"] is not None
    numbered = int(match["month_day"]) if match["month_day"] is not None else None
    if monthly:
        if numbered is not None and not 1 <= numbered <= 31:
            return _clarify("reminder", "date_invalid")
        # Even the 31st occurs at least three times in the next six months.
        candidates = (_calendar_month(local_today, n, numbered) for n in range(7))
    else:
        if cadence in ("每天", "每日"):
            days = range(7)
        elif cadence in ("每周一到周五", "每周一至周五"):
            days = range(5)  # Weekdays, NOT a business/holiday calendar.
        else:
            days = (WEEKDAY.index(cadence[-1].replace("天", "日")),)
        candidates = (local_today + timedelta(days=n) for n in range(22)
                      if (local_today.weekday() + n) % 7 in days)
    dates = []
    while True:
        try:
            day = next(candidates)
        except (StopIteration, OverflowError, ValueError):
            return _clarify("reminder", "date_invalid")
        if day is None or day < local_today:
            continue
        due, tail, reason = _time_prefix(f"{day.isoformat()} {match['clock']}", now, tz)
        if reason == "future_time_required":
            continue
        if reason or tail:
            return _clarify("reminder", reason or "recurrence_preview_format")
        dates.append(due.astimezone(tz).isoformat(sep=" ", timespec="minutes"))
        if len(dates) == 3:
            rule = "。不含指定日期的月份跳过" if numbered is not None and numbered >= 29 else ""
            return {"status": "clarify", "kind": "reminder", "reason": "recurrence_date_preview",
                    "message": "仅预览，未安排提醒。最近三次：" + "、".join(dates) + rule +
                               "。只设其中一次可说「" + dates[0][:16] +
                               " 提醒我核对清单」，替换日期和事项后再单独确认。"}


def _proposal(kind, payload, due, tz):
    result = {"status": "proposal", "kind": kind, "payload": payload, "requires_confirmation": True}
    if due is not None:
        payload["due_at"] = due.isoformat()
        result["preview_local_time"] = due.astimezone(tz).isoformat()
    return result


def _reminder(text, now, tz):
    head = REMINDER.match(text)
    if head:
        body = text[head.end():].strip(SEP)
        due, task, reason = _time_prefix(body, now, tz)
        if reason == "date_time_required" and not DATE.match(body.lstrip("在 ")):
            # The one clearly separated trailing time clause is not part of the task.
            split = re.split(r"[,，;；]", body)
            if len(split) == 2:
                when = re.sub(r"^\s*(?:提醒时间|时间)[：:\s]*", "", split[1])
                due, remainder, reason = _time_prefix(when, now, tz)
                if not reason and remainder:
                    reason = "single_time_required"
                task = split[0].strip(SEP)
    else:
        due, rest, reason = _time_prefix(text, now, tz)
        after = REMINDER.match(POLITE.sub("", rest, count=1))
        if not after:
            marker = REMINDER.search(text)
            lead = text[:marker.start()].strip(SEP) if marker else ""
            lead = lead.removeprefix("在").lstrip()
            if marker and (DATE.match(lead) or DURATION.match(lead) or PERIOD.match(lead) or
                           COLON.match(lead) or O_CLOCK.match(lead) or
                           re.match(r"^(?:星期|周)[一二三四五六日天]", lead)):
                return _clarify("reminder", reason or "single_time_required")
            return {"status": "abstain", "reason": "not_supported"}
        task = POLITE.sub("", rest, count=1)[after.end():].strip(SEP)
    elapsed_reference = reason == "future_time_required" and due is not None
    if reason and not (elapsed_reference and TIME_REVISION.search(task)):
        return _clarify("reminder", reason)
    if not task:
        return _clarify("reminder", "reminder_text_required")
    if any(m["again"] or m["delay"] or m["condition"] for m in REPEAT_NUDGE.finditer(task)):
        return _clarify("reminder", "extra_nudge_requires_time")
    if CONDITIONAL_DELIVERY.search(task) or CALENDAR_DELIVERY.search(task) or CONDITIONAL_RESCHEDULE.search(task):
        return _clarify("reminder", "conditional_delivery_not_supported")
    revisions = []
    for change in TIME_REVISION.finditer(task):
        when = change["when"].strip().removesuffix("吧").rstrip()
        if change["shift"]:
            # Only an explicitly named alarm is the reference instant. A
            # bare “推迟半小时的会议记录” describes the task; don't shift it.
            if not change["alarm"]:
                continue
            amount = ADVANCE_AMOUNT.fullmatch(when)
            try:
                minutes = _quantity_minutes(amount) if amount else 0
                if minutes <= 0:
                    return _clarify("reminder", "single_time_required")
                delta = timedelta(minutes=minutes)
                revised = due - delta if change["shift"] == "提前" else due + delta
                revised.astimezone(tz)  # Reject an out-of-range local preview.
            except (ValueError, KeyError, OverflowError):
                return _clarify("reminder", "clock_invalid")
            revisions.append((change, revised, "", "future_time_required" if revised <= now.astimezone(UTC) else None))
            continue
        relative_change = DURATION.match(when)
        if relative_change and not when[relative_change.end():].lstrip().startswith("的"):
            # “改到一个半小时后” has no explicit anchor (now or the event).
            # Do not preserve the old alarm with the correction as task text.
            return _clarify("reminder", "single_time_required")
        if MONTH_PART_TARGET.fullmatch(when):
            return _clarify("reminder", "month_day_required")
        if WEEKEND_TARGET.fullmatch(when):
            return _clarify("reminder", "weekend_day_required")
        unscoped = UNSCOPED_WEEKDAY_TIME.match(when)
        if unscoped:
            rest = when[unscoped.end():].lstrip()
            if not change["alarm"] and rest.startswith("的") and len(rest) > 1:
                continue
            return _clarify("reminder", "weekday_scope_required")
        dated = DATE.match(when)
        if not dated and not any(p.match(when) for p in (PERIOD, COLON, O_CLOCK)):
            if change["alarm"]:
                # An explicitly revised alarm with an unknown target (such
                # as “午饭后”) cannot safely retain the original time.
                return _clarify("reminder", "date_time_required")
            continue  # e.g. “改到二楼会议室” is ordinary task text.
        # A clock with no date can only correct the original civil date.
        # Never infer a midnight rollover merely from the direction verb.
        stamp = when if dated else due.astimezone(tz).date().isoformat() + " " + when
        revised, rest, error = _time_prefix(stamp, now, tz)
        if not change["alarm"] and rest.startswith("的") and len(rest) > 1:
            continue  # “改到14:30的申请表” names an item, not a new alarm.
        revisions.append((change, revised, rest, error))
    if revisions:
        change, revised, rest, error = revisions[0]
        if len(revisions) != 1 or change.end() != len(task) or ADVANCE_CLAUSE.search(task[:change.start()]):
            return _clarify("reminder", "single_time_required")
        if error or rest:
            return _clarify("reminder", error or "single_time_required")
        verb = change["verb"] or change["shift"]
        if ((verb.startswith(("推迟", "顺延", "延后")) and revised <= due)
                or (verb.startswith("提前") and revised >= due)):
            return _clarify("reminder", "single_time_required")
        task = task[:change.start()].rstrip()
        if not task:
            return _clarify("reminder", "reminder_text_required")
        due = revised
    elif elapsed_reference:
        # A location revision or a clock in a document title is not a new
        # alarm. Never use the past reference as the approved due time.
        return _clarify("reminder", "future_time_required")
    offsets = [m for m in ADVANCE_CLAUSE.finditer(task)
               if ("提醒" in m["body"] or ADVANCE_AMOUNT.fullmatch(m["body"].strip())
                   or ADVANCE_UNCERTAIN.match(m["body"].strip()))]
    if offsets:
        lead = offsets[0]
        spec = ADVANCE_REMINDER.fullmatch(lead["body"].strip())
        if len(offsets) != 1 or lead["extra"] or lead.end() != len(task) or not spec:
            return _clarify("reminder", "advance_time_required")
        if not task[:lead.start()].strip(SEP):
            return _clarify("reminder", "reminder_text_required")
        try:
            minutes = _quantity_minutes(spec)
            if minutes <= 0:
                return _clarify("reminder", "advance_time_required")
            # Elapsed time before the event, not arithmetic on its wall clock.
            # Keep its full local instant visible in the approved alert body.
            event = due.astimezone(tz).isoformat(sep=" ", timespec="minutes")
            due = due - timedelta(minutes=minutes)
        except (ValueError, KeyError, OverflowError):
            return _clarify("reminder", "advance_time_required")
        if due <= now.astimezone(UTC):
            return _clarify("reminder", "future_time_required")
        task = f"{task[:lead.start()].rstrip()}（事项时间：{event}）"
    if single := SINGLE_NUDGE.fullmatch(task):
        task = single[1].rstrip()
    if len(task) > 2048 or REMINDER.search(task):
        return _clarify("reminder", "one_item_required")
    return _proposal("reminder", {"text": task}, due, tz)


def _followup(body, now, tz):
    if len(DUE.findall(body)) > 1 or len(NEXT.findall(body)) != 1:
        return _clarify("followup", "followup_fields_required")
    parts = DUE.split(body, maxsplit=1)
    fields = NEXT.split(parts[0], maxsplit=1)
    if len(fields) != 2:
        return _clarify("followup", "followup_fields_required")
    todo, step = (part.strip(SEP) for part in fields)
    if not (0 < len(todo) <= 160 and 0 < len(step) <= 2048):
        return _clarify("followup", "followup_fields_required")
    due = None
    if len(parts) == 2:
        due, rest, reason = _time_prefix(parts[1], now, tz)
        if reason or rest:
            return _clarify("followup", reason or "single_time_required")
    if any(REMINDER.search(part) or FOLLOWUP.search(part) for part in (todo, step)):
        return _clarify("followup", "one_item_required")
    return _proposal("followup", {"text": todo, "next_step": step}, due, tz)


def propose(text, *, now, tz):
    """Classify one utterance. No writes, model calls, I/O or implied consent."""
    if isinstance(tz, str):
        tz = ZoneInfo(tz)
    if not isinstance(tz, tzinfo) or not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("An explicit timezone and an aware clock are required")
    if (not isinstance(text, str) or not text.strip() or len(text) > 3000 or
            any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in text)):
        return {"status": "abstain", "reason": "invalid_text"}
    if REPORTED.search(text) or RISKY_INTENT.search(text):
        return {"status": "abstain", "reason": "not_direct_local_intent"}
    clean = text.strip().rstrip("。！？?!").rstrip()
    if clean.startswith(("可以", "能")):
        clean = clean.removesuffix("吗")
    clean = POLITE.sub("", clean, count=1).strip(SEP)
    if clean.startswith("预览") and clean.endswith("提醒日期"):
        return _recurrence_date_preview(clean, now, tz)
    english = _english_recurring_preview(clean, tz)
    if english is not None:
        return english
    head = FOLLOWUP.match(clean)
    kind = "followup" if head else "reminder"
    if head or REMINDER.search(clean):
        # Additional explicit cadence spellings are recognized only at the
        # reminder's head. An interval noun phrase inside a task remains text.
        reminder_head = REMINDER.match(clean)
        direct_cadence = RULE_CADENCE.match(clean[reminder_head.end():].strip(SEP) if reminder_head else clean)
        if direct_cadence or _has_cadence(clean):
            if not head and not OTHER_TZ.search(clean):
                preview = _recurring_rule_preview(clean, tz)
                if preview is not None:
                    return preview
            return _clarify(kind, "recurring_not_supported")
        if OTHER_TZ.search(clean):
            return _clarify(kind, "timezone_not_supported")
    return _followup(clean[head.end():], now, tz) if head else _reminder(clean, now, tz)
