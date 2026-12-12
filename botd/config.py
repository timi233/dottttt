"""Load botd.toml, bots/<name>/ and jobs/<name>/ from a home directory.

Nothing here comes from HTTP clients: every path is resolved from the registry.
"""
from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from zoneinfo import ZoneInfo

from .cron import Cron

MEMORY_INDEX_LIMIT = 4000  # characters of MEMORY.md injected into every run


class ConfigError(ValueError):
    pass


@dataclass
class Models:
    default: str
    review: str

    @property
    def allowed(self):
        return {self.default, self.review}


@dataclass
class Settings:
    home: Path
    tz: ZoneInfo
    models: Models
    runner: dict
    notify: dict
    web_host: str = "127.0.0.1"
    web_port: int = 8787
    memory_index_limit: int = MEMORY_INDEX_LIMIT

    @property
    def state_dir(self):
        return self.home / "state"


@dataclass
class Bot:
    name: str
    dir: Path
    model: str
    review_model: str
    description: str = ""

    @property
    def soul_path(self):
        return self.dir / "SOUL.md"

    @property
    def memory_path(self):
        return self.dir / "MEMORY.md"

    @property
    def notes_dir(self):
        return self.dir / "memory"

    def soul(self):
        return _read(self.soul_path)

    def memory(self):
        return _read(self.memory_path)


@dataclass
class Action:
    name: str
    command: list
    description: str = ""
    timeout: int = 300


@dataclass
class Job:
    name: str
    dir: Path
    bot: str
    cron: Cron
    kind: str = "check"              # "check" | "memory-upkeep"
    description: str = ""
    precheck: Path | None = None
    precheck_timeout: int = 120
    prompt_file: Path | None = None
    escalate_on_fail: bool = True
    enabled: bool = True
    catch_up_hours: float = 0.0
    notify_cooldown_minutes: int = 360
    tools: list = field(default_factory=list)   # empty = model gets no tools (--no-tools)
    actions: dict = field(default_factory=dict)

    def prompt_text(self):
        return _read(self.prompt_file) if self.prompt_file else ""


@dataclass
class Registry:
    settings: Settings
    bots: dict
    jobs: dict
    errors: list = field(default_factory=list)   # per-file problems; daemon keeps running


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _toml(path):
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None


def load_settings(home):
    home = Path(home).expanduser().resolve()
    path = home / "botd.toml"
    if not path.exists():
        raise ConfigError(f"找不到 {path}，先按 README 复制 examples/home 过去")
    data = _toml(path)
    models = data.get("models") or {}
    if not models.get("default") or not models.get("review"):
        raise ConfigError("botd.toml 的 [models] 需要 default 和 review 两个模型")
    web = data.get("web") or {}
    host = web.get("host", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("面板只允许监听本机回环地址")
    return Settings(
        home=home,
        tz=ZoneInfo(data.get("timezone", "Asia/Shanghai")),
        models=Models(models["default"], models["review"]),
        runner=data.get("runner") or {"kind": "omp-rpc"},
        notify=data.get("notify") or {"kind": "log"},
        web_host=host,
        web_port=int(web.get("port", 8787)),
        memory_index_limit=int(data.get("memory_index_limit", MEMORY_INDEX_LIMIT)),
    )


def _model(value, settings, where):
    value = value or settings.models.default
    if value in ("default", "flash"):
        value = settings.models.default
    if value in ("review",):
        value = settings.models.review
    if value not in settings.models.allowed:
        raise ConfigError(f"{where}: 模型 {value!r} 不在 [models] 允许名单里（定时任务只用按量模型）")
    return value


def load_bot(directory, settings):
    directory = Path(directory)
    data = _toml(directory / "bot.toml") if (directory / "bot.toml").exists() else {}
    where = f"bots/{directory.name}"
    if not (directory / "SOUL.md").exists():
        raise ConfigError(f"{where}: 缺少 SOUL.md")
    return Bot(
        name=directory.name,
        dir=directory,
        model=_model(data.get("model"), settings, where),
        review_model=_model(data.get("review_model", "review"), settings, where),
        description=data.get("description", ""),
    )


def load_job(directory, settings, bots):
    directory = Path(directory)
    where = f"jobs/{directory.name}"
    data = _toml(directory / "job.toml")
    bot = data.get("bot")
    kind = data.get("kind", "check")
    if kind not in ("check", "memory-upkeep"):
        raise ConfigError(f"{where}: 未知 kind {kind!r}")
    if kind == "check" and bot not in bots:
        raise ConfigError(f"{where}: bot {bot!r} 不存在")
    try:
        cron = Cron.parse(data.get("schedule", ""))
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from None

    def local(name):
        if not name:
            return None
        path = (directory / name).resolve()
        if directory.resolve() not in path.parents:
            raise ConfigError(f"{where}: {name} 必须在任务目录内")
        if not path.exists():
            raise ConfigError(f"{where}: 找不到 {name}")
        return path

    actions = {}
    for name, spec in (data.get("actions") or {}).items():
        command = spec.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
            raise ConfigError(f"{where}: 动作 {name} 的 command 要写成字符串数组")
        actions[name] = Action(name, command, spec.get("description", ""), int(spec.get("timeout", 300)))

    return Job(
        name=directory.name, dir=directory, bot=bot or "", cron=cron, kind=kind,
        description=data.get("description", ""),
        precheck=local(data.get("precheck")),
        precheck_timeout=int(data.get("precheck_timeout", 120)),
        prompt_file=local(data.get("prompt")),
        escalate_on_fail=bool(data.get("escalate_on_fail", True)),
        enabled=bool(data.get("enabled", True)),
        catch_up_hours=float(data.get("catch_up_hours", 0)),
        notify_cooldown_minutes=int(data.get("notify_cooldown_minutes", 360)),
        tools=list(data.get("tools", [])),
        actions=actions,
    )


def load_registry(home):
    settings = load_settings(home)
    bots, jobs, errors = {}, {}, []
    for d in sorted((settings.home / "bots").glob("*/")):
        try:
            bot = load_bot(d, settings)
            bots[bot.name] = bot
        except ConfigError as exc:
            errors.append(str(exc))
    for d in sorted((settings.home / "jobs").glob("*/")):
        if not (d / "job.toml").exists():
            continue
        try:
            job = load_job(d, settings, bots)
            jobs[job.name] = job
        except ConfigError as exc:
            errors.append(str(exc))
    return Registry(settings, bots, jobs, errors)
