"""Run jobs: precheck -> three-level gate -> Flash -> (Kimi) -> notify / approvals.

  ok    precheck exit 0       log only, no model call
  warn  precheck exit 1       Flash reads the short precheck summary and decides
  fail  precheck exit >=2,    Flash diagnoses; Kimi reviews when the job says
        timeout or crash      escalate_on_fail or Flash answers VERDICT: escalate

Models never get tools by default (--no-tools): they read what the precheck
collected and write a report. Anything that changes the world is an ACTION the
job declared up front, and it runs only after the owner approves it in the
dashboard, once.
"""
from datetime import datetime
import logging
import os
import subprocess
import threading

from . import memory as mem
from . import prompts
from .notifier import notify
from .runner import RunRequest

log = logging.getLogger("botd.engine")

OUTPUT_KEEP = 20000


def run_precheck(job, env_extra=None):
    """Returns (level, output). Exit 0=ok, 1=warn, anything else=fail."""
    if job.precheck is None:
        return "warn", "（本任务没有预检脚本，直接交给模型）"
    cmd = [str(job.precheck)] if os.access(job.precheck, os.X_OK) else ["/bin/sh", str(job.precheck)]
    env = {**os.environ, "BOTD_JOB": job.name, "BOTD_BOT": job.bot, **(env_extra or {})}
    try:
        proc = subprocess.run(cmd, cwd=job.dir, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=job.precheck_timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return "fail", f"预检超时（{job.precheck_timeout} 秒）\n{out}"[-OUTPUT_KEEP:]
    except OSError as exc:
        return "fail", f"预检无法启动：{exc}"
    output = proc.stdout
    if proc.stderr.strip():
        output += "\n[stderr]\n" + proc.stderr
    output = output[-OUTPUT_KEEP:]
    if proc.returncode == 0:
        return "ok", output
    if proc.returncode == 1:
        return "warn", output
    return "fail", f"[退出码 {proc.returncode}]\n{output}"


class Engine:
    def __init__(self, registry, store, runner, notifier, clock=None):
        self.registry = registry
        self.store = store
        self.runner = runner
        self.notifier = notifier
        self._clock = clock
        self._lock = threading.Lock()
        self._running = set()

    # ---- helpers -----------------------------------------------------------
    def now(self):
        if self._clock:
            return self._clock()
        return datetime.now(self.registry.settings.tz)

    @property
    def settings(self):
        return self.registry.settings

    def running_jobs(self):
        with self._lock:
            return set(self._running)

    def _claim(self, key):
        with self._lock:
            if key in self._running:
                return False
            self._running.add(key)
            return True

    def _release(self, key):
        with self._lock:
            self._running.discard(key)

    def _call(self, model, prompt, label, tools=()):
        result = self.runner.run(RunRequest(model=model, prompt=prompt, tools=list(tools),
                                            timeout=float(self.settings.runner.get("timeout_seconds", 600)),
                                            label=label))
        step = {"label": label, "model": model, "prompt_chars": len(prompt), "ok": result.ok,
                "duration": round(result.duration, 2), "output": result.text[-OUTPUT_KEEP:],
                "error": result.error[-4000:]}
        return result, step

    # ---- jobs --------------------------------------------------------------
    def run_job(self, name, *, trigger="manual", scheduled_for=None):
        job = self.registry.jobs.get(name)
        if job is None:
            raise KeyError(name)
        if not self._claim(("job", name)):
            return self.store.record_skip(job=name, bot=job.bot, trigger=trigger,
                                          scheduled_for=scheduled_for,
                                          reason="上一次还没跑完，本次跳过")
        try:
            if job.kind == "memory-upkeep":
                return self._upkeep(job, trigger, scheduled_for)
            return self._check(job, trigger, scheduled_for)
        finally:
            self._release(("job", name))

    def _check(self, job, trigger, scheduled_for):
        bot = self.registry.bots[job.bot]
        run_id = self.store.start_run(job=job.name, bot=bot.name, kind="check",
                                      trigger=trigger, scheduled_for=scheduled_for)
        steps, level, output = [], "fail", ""
        try:
            level, output = run_precheck(job)
            if level == "ok":
                self.store.finish_run(run_id, status="ok", level="ok", verdict="ok",
                                      summary="预检正常，未调用模型", precheck_output=output)
                return run_id

            limit = self.settings.memory_index_limit
            diag, step = self._call(bot.model, prompts.diagnose_prompt(bot, job, level, output, limit),
                                    "诊断", job.tools)
            steps.append(step)
            if not diag.ok:
                return self._runner_failed(run_id, job, bot, level, output, steps, diag.error)
            verdict = prompts.parse_verdict(diag.text)
            final_text = diag.text

            if verdict == "escalate" or (level == "fail" and job.escalate_on_fail):
                review, step = self._call(
                    bot.review_model,
                    prompts.review_prompt(bot, job, level, output, diag.text, limit), "复核")
                steps.append(step)
                if review.ok:
                    verdict = prompts.parse_verdict(review.text)
                    final_text = review.text
                else:
                    verdict = "notify"   # cannot get a second opinion: tell the owner
                    final_text = diag.text + f"\n\n（复核失败：{review.error[:300]}）"
                if verdict == "escalate":
                    verdict = "notify"

            summary = prompts.first_line(final_text) or "（模型没有给出结论）"
            actions = prompts.parse_actions(final_text, job.actions)
            for name in actions:
                action = job.actions[name]
                self.store.propose(run_id=run_id, kind="job_action", target=job.name,
                                   title=f"{job.name} · {name}",
                                   payload={"job": job.name, "action": name,
                                            "command": action.command, "run": run_id})
            attention = verdict == "notify" or bool(actions)
            status = "attention" if attention else "ok"
            self.store.finish_run(run_id, status=status, level=level, verdict=verdict,
                                  summary=summary, precheck_output=output, steps=steps)
            mem.append_daily_note(bot, self.now(), f"[{job.name}] {level} → {verdict}：{summary}")
            if attention:
                extra = f"（{len(actions)} 个动作等你批准）" if actions else ""
                notify(self.store, self.notifier, run_id=run_id, job=job.name, level=level,
                       title=f"{bot.name} · {job.name}", body=summary + extra,
                       cooldown_minutes=job.notify_cooldown_minutes)
            return run_id
        except Exception as exc:
            log.exception("任务 %s 出错", job.name)
            self.store.finish_run(run_id, status="error", level=level, summary=f"botd 内部错误：{exc}",
                                  precheck_output=output, steps=steps)
            return run_id

    def _runner_failed(self, run_id, job, bot, level, output, steps, error):
        summary = f"模型调用失败：{error.splitlines()[0] if error else '未知错误'}"
        self.store.finish_run(run_id, status="error", level=level, verdict=None, summary=summary,
                              precheck_output=output, steps=steps)
        mem.append_daily_note(bot, self.now(), f"[{job.name}] {level} → 模型调用失败")
        notify(self.store, self.notifier, run_id=run_id, job=job.name, level=f"{level}-runner",
               title=f"{bot.name} · {job.name}",
               body=f"预检档位 {level}，但模型没跑起来。去面板看详情。",
               cooldown_minutes=job.notify_cooldown_minutes)
        return run_id

    def _upkeep(self, job, trigger, scheduled_for):
        run_id = self.store.start_run(job=job.name, bot=None, kind="upkeep", trigger=trigger,
                                      scheduled_for=scheduled_for)
        steps, proposed, skipped = [], [], []
        today = self.now().date()
        try:
            for bot in self.registry.bots.values():
                notes = mem.recent_notes(bot, today, days=7)
                if not notes.strip():
                    skipped.append(bot.name)
                    continue
                result, step = self._call(bot.model, prompts.upkeep_prompt(
                    bot, notes, self.settings.memory_index_limit), f"整理 {bot.name}")
                steps.append(step)
                if not result.ok or not result.text.strip():
                    continue
                text = prompts.cap(result.text.strip(), self.settings.memory_index_limit * 2)
                self.store.propose(run_id=run_id, kind="memory_apply", target=bot.name,
                                   title=f"更新 {bot.name} 的 MEMORY.md",
                                   payload={"bot": bot.name, "text": text,
                                            "expected_sha": mem.sha(bot.memory()),
                                            "old": bot.memory()})
                proposed.append(bot.name)
            summary = (f"生成 {len(proposed)} 份记忆整理提案，待你确认"
                       if proposed else "最近 7 天没有活动的 bot，无需整理")
            status = "attention" if proposed else "ok"
            self.store.finish_run(run_id, status=status, level=None, verdict=None, summary=summary,
                                  precheck_output=f"跳过（无日记）：{'、'.join(skipped) or '无'}",
                                  steps=steps)
            if proposed:
                notify(self.store, self.notifier, run_id=run_id, job=job.name, level="upkeep",
                       title="botd · 记忆整理", body=summary,
                       cooldown_minutes=job.notify_cooldown_minutes)
            return run_id
        except Exception as exc:
            log.exception("记忆整理出错")
            self.store.finish_run(run_id, status="error", summary=f"botd 内部错误：{exc}", steps=steps)
            return run_id

    # ---- ad hoc question -------------------------------------------------
    def ask(self, bot_name, question):
        bot = self.registry.bots[bot_name]
        run_id = self.store.start_run(job=None, bot=bot.name, kind="ask", trigger="owner")
        result, step = self._call(bot.model, prompts.ask_prompt(
            bot, question, self.settings.memory_index_limit), "提问")
        step["question"] = question
        if result.ok:
            self.store.finish_run(run_id, status="ok", summary=prompts.first_line(result.text),
                                  steps=[step])
            mem.append_daily_note(bot, self.now(), f"[提问] {question.strip()[:80]}")
        else:
            self.store.finish_run(run_id, status="error", summary="模型调用失败", steps=[step])
        return run_id

    # ---- approvals ------------------------------------------------------
    def decide(self, approval_id, *, approve, binding):
        approval = self.store.decide(approval_id, approve=approve, binding=binding)
        if approval is None:
            return None, "这条审批已处理过，或内容和你看到的不一致"
        if not approve:
            return approval, "已拒绝"
        try:
            ok, result = self._execute(approval)
        except Exception as exc:  # recorded, never retried automatically
            ok, result = False, f"执行出错：{exc}"
        self.store.complete(approval_id, ok=ok, result=result)
        return self.store.approval(approval_id), result

    def _execute(self, approval):
        payload = approval["payload"]
        if approval["kind"] == "memory_apply":
            bot = self.registry.bots.get(payload["bot"])
            if bot is None:
                return False, "bot 已不存在"
            try:
                mem.apply_memory(bot, payload["text"], payload["expected_sha"])
            except mem.Conflict as exc:
                return False, str(exc)
            return True, "已写入 MEMORY.md，旧版本存进 memory/archive/"
        if approval["kind"] == "job_action":
            job = self.registry.jobs.get(payload["job"])
            action = job.actions.get(payload["action"]) if job else None
            if action is None or action.command != payload["command"]:
                return False, "任务配置里的动作已改变，为安全起见不执行"
            try:
                proc = subprocess.run(action.command, cwd=job.dir, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=action.timeout)
            except subprocess.TimeoutExpired:
                return False, f"动作超时（{action.timeout} 秒）"
            except OSError as exc:
                return False, f"动作无法启动：{exc}"
            out = (proc.stdout + ("\n[stderr]\n" + proc.stderr if proc.stderr.strip() else ""))[-4000:]
            return proc.returncode == 0, f"退出码 {proc.returncode}\n{out}"
        return False, f"未知审批类型 {approval['kind']}"
