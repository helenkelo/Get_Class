"""Strict JSON loading. Business-dependent options must be explicit."""
import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(ValueError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def number(value: Any, low: float, high: float, name: str) -> None:
    require(type(value) in (int, float) and math.isfinite(value) and low <= value <= high,
            f"{name} must be between {low} and {high}")


def identifier(value: Any, name: str) -> None:
    require(isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)),
            f"{name} must contain 1-64 letters, numbers, '_' or '-'")


def no_secrets(value: Any) -> None:
    forbidden = {"password", "passwd", "token", "access_token", "refresh_token", "cookie", "cookies", "authorization", "secret"}
    if isinstance(value, dict):
        require(not forbidden.intersection(k.lower() for k in value),
                "Plaintext credentials/cookies are forbidden in configuration")
        for child in value.values():
            no_secrets(child)
    elif isinstance(value, list):
        for child in value:
            no_secrets(child)


def object_at(value: Any, name: str) -> dict:
    require(isinstance(value, dict), f"{name} must be an object")
    return value


def validate_adapter_profile(profile: dict, name: str) -> None:
    for flag in ("test_handwriting", "test_handwriting_cursive", "synthetic_special_fields", "direct_test_signature"):
        if flag in profile:
            require(type(profile[flag]) is bool, f"{name}.{flag} must be boolean")
    if "test_signature_mode" in profile:
        require(profile["test_signature_mode"] in ("line", "glyphs"), f"{name}.test_signature_mode must be line or glyphs")
    if "test_signature_text" in profile:
        text = profile["test_signature_text"]
        require(isinstance(text, str) and (not text or set(text) <= TEST_SIGNATURE_GLYPHS),
                f"{name}.test_signature_text only supports built-in test glyphs")
    if "draft_mode" in profile:
        require(profile["draft_mode"] in ("manual", "discard", "continue"),
                f"{name}.draft_mode must be manual, discard, or continue")


@dataclass
class Settings:
    source: Path
    data: dict

    @property
    def tasks(self) -> list[dict]:
        return self.data["tasks"]

    def path(self, key: str) -> Path:
        value = Path(self.data[key])
        result = (self.source.parent / value).resolve() if not value.is_absolute() else value.resolve()
        return result


ADAPTERS = {
    "tencent": "form_automation.adapters.tencent:TencentAdapter",
    "wps": "form_automation.adapters.wps:WPSAdapter",
    "jielong": "form_automation.adapters.jielong:JielongAdapter",
}
PLACEHOLDER_URLS = {
    "tencent": "https://docs.qq.com/form/page/profile-template",
    "wps": "https://f.wps.cn/g/profile-template/",
    "jielong": "https://jielong.com/s/profile-template",
}
TEST_SIGNATURE_GLYPHS = set("山水永傻瓜1一")


def _list(value: Any, name: str) -> list:
    if isinstance(value, str):
        value = [value]
    require(isinstance(value, list), f"{name} must be a string or array")
    return value


def _present(value: Any) -> bool:
    return value is not None and value != "" and value != []


def _short_rule(raw: dict, personal: dict, index: int, optional_default: bool | None = None) -> dict:
    object_at(raw, "rule")
    aliases = _list(raw.get("match", raw.get("labels", raw.get("label"))), "rule.match")
    require(bool(aliases) and all(isinstance(alias, str) and alias.strip() for alias in aliases),
            "rule.match must contain nonempty strings")
    source = raw.get("from")
    if source is not None:
        require(isinstance(source, str) and source in personal, "rule.from must name a personal field")
        value = personal[source]
    else:
        value = raw.get("value")
    kind = raw.get("kind", "auto")
    inferred_optional = _present(value) and kind != "auto-special"
    fill_optional = raw.get("fill_optional", optional_default if optional_default is not None else inferred_optional)
    rule = {
        "label": aliases[0].strip(),
        "aliases": aliases[1:],
        "kind": kind,
        "required": raw.get("required", False),
        "fill_optional": fill_optional,
        "field_match": raw.get("field_match", "fuzzy"),
        "threshold": raw.get("threshold", 0.6),
        "normalization": raw.get("normalization", {
            "nfkc": True,
            "casefold": True,
            "whitespace": True,
            "punctuation": False,
        }),
        "strategies": raw.get(
            "strategies",
            ["exact"] if kind in ("signature", "location", "file") else ["exact", "fuzzy"],
        ),
    }
    for name in ("value", "default", "random", "text_candidates", "text_candidate_sources"):
        if name == "value":
            if _present(value):
                rule["value"] = value
        elif name in raw:
            rule[name] = raw[name]
    if "random_when_missing" in raw:
        rule["random_when_missing"] = raw["random_when_missing"]
    return rule


def _test_signature_profile(value: Any) -> dict:
    if value is None:
        return {}
    if isinstance(value, str):
        if value in ("line", "横线"):
            mode, text, cursive = "line", "", True
        else:
            mode, text, cursive = "glyphs", value, True
    else:
        rule = object_at(value, "test_signature")
        mode = rule.get("mode", "glyphs")
        require(mode in ("line", "glyphs"), "test_signature.mode must be line or glyphs")
        text = rule.get("text", "")
        cursive = rule.get("cursive", True)
    require(type(cursive) is bool, "test_signature.cursive must be boolean")
    if mode == "line":
        text = ""
    else:
        require(isinstance(text, str) and 1 <= len(text) <= 8 and set(text) <= TEST_SIGNATURE_GLYPHS,
                "test_signature text must use 1-8 built-in test glyphs: 山水永傻瓜1一")
    return {
        "synthetic_special_fields": True,
        "test_handwriting": True,
        "direct_test_signature": True,
        "test_signature_mode": mode,
        "test_signature_text": text,
        "test_handwriting_cursive": cursive,
    }


def expand_short_config(config: dict) -> dict:
    """Expand the concise personal-profile format into the full validated form."""
    if "tasks" in config or "rules" not in config:
        return config
    source = dict(config)
    personal = object_at(source.get("personal", {}), "personal")
    raw_account = source.get("account", "main")
    if isinstance(raw_account, str):
        alias, session = raw_account, "dpapi_cookies"
    else:
        account = object_at(raw_account, "account")
        alias = account.get("alias", "main")
        session = account.get("session", "dpapi_cookies")
    identifier(alias, "account alias")
    platforms = _list(source.get("platforms", list(ADAPTERS)), "platforms")
    optional_default = source.get("optional_fill")
    require(optional_default is None or type(optional_default) is bool,
            "optional_fill must be boolean")
    rules = [
        _short_rule(rule, personal, index, optional_default)
        for index, rule in enumerate(source["rules"], 1)
    ]
    signature_profile = _test_signature_profile(source.get("test_signature"))
    draft_mode = source.get("wps_draft_mode", "manual")
    require(draft_mode in ("manual", "discard", "continue"),
            "wps_draft_mode must be manual, discard, or continue")
    schedule = {"timezone": "Asia/Shanghai", "after_seconds": 0, "lead_seconds": 0}
    tasks = []
    platform_data = {}
    for platform in platforms:
        require(isinstance(platform, str) and platform in ADAPTERS, "Unsupported concise platform")
        platform_data[platform] = {"adapter": ADAPTERS[platform], "profile": deepcopy(signature_profile)}
        if platform == "wps":
            platform_data[platform]["profile"]["draft_mode"] = draft_mode
        tasks.append({
            "id": f"{platform}-profile",
            "platform": platform,
            "url": PLACEHOLDER_URLS[platform],
            "account": alias,
            "mode": "submit",
            "direct_authorization": True,
            "availability": "open",
            "automation_authorized": True,
            "test_data": True,
            "allow_repeat": False,
            "schedule": dict(schedule),
            "refresh": {"enabled": False},
            "retry": {"preparation_attempts": 2, "backoff_seconds": 2},
            "timeout_seconds": 720,
            "login_timeout_seconds": 180,
            "manual_timeout_seconds": 0,
            "fields": deepcopy(rules),
            "success": {
                "selector": "[role=alert], [role=status], h1, h2, h3, .ant-message-notice-content",
                "text": "提交成功",
                "timeout_seconds": 15,
            },
        })
    return {
        "version": source.get("version", 1),
        "runtime_dir": source.get("runtime_dir", "../.runtime"),
        "artifacts_dir": source.get("artifacts_dir", "../artifacts"),
        "max_workers": source.get("max_workers", 2),
        "screenshots": source.get("screenshots", False),
        "browser": source.get("browser", {
            "headless": False,
            "load_timeout_seconds": 30,
            "ready_timeout_seconds": 15,
        }),
        "accounts": {
            alias: {
                "authorized": True,
                "session": session,
            }
        },
        "platforms": platform_data,
        "tasks": tasks,
    }


def inspect_template(platform: str, url: str, account: str, adapter: str,
                     runtime_dir: str = "../.runtime", artifacts_dir: str = "../artifacts",
                     session: str = "ephemeral") -> dict:
    config = {
        "version": 1,
        "runtime_dir": runtime_dir,
        "artifacts_dir": artifacts_dir,
        "max_workers": 1,
        "screenshots": False,
        "browser": {
            "headless": False,
            "load_timeout_seconds": 30,
            "ready_timeout_seconds": 15,
        },
        "accounts": {
            account: {
                "authorized": True,
                "session": session,
            }
        },
        "platforms": {
            platform: {
                "adapter": adapter,
                "profile": {},
            }
        },
        "tasks": [
            {
                "id": f"{platform[:55]}-inspect",
                "platform": platform,
                "url": url,
                "account": account,
                "mode": "inspect",
                "availability": "open",
                "automation_authorized": True,
                "test_data": True,
                "allow_repeat": False,
                "schedule": {
                    "timezone": "Asia/Shanghai",
                    "after_seconds": 0,
                    "lead_seconds": 0,
                },
                "refresh": {"enabled": False},
                "retry": {
                    "preparation_attempts": 2,
                    "backoff_seconds": 2,
                },
                "timeout_seconds": 300,
                "login_timeout_seconds": 180,
                "manual_timeout_seconds": 0,
                "fields": [],
            }
        ],
    }
    validate(config)
    return config


def load(path: str | Path) -> Settings:
    path = Path(path).resolve()
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ConfigError("Cannot read JSON configuration") from exc
    config = expand_short_config(config)
    validate(config)
    settings = Settings(path, config)
    runtime, artifacts = settings.path("runtime_dir"), settings.path("artifacts_dir")
    require(runtime != artifacts and runtime not in artifacts.parents and artifacts not in runtime.parents,
            "runtime_dir and artifacts_dir must be separate directories")
    return settings


def validate(config: dict) -> None:
    object_at(config, "configuration")
    no_secrets(config)
    require(config.get("version") == 1, "version must be 1")
    for name in ("runtime_dir", "artifacts_dir"):
        require(isinstance(config.get(name), str) and bool(config[name].strip()), f"{name} is required")
    number(config.get("max_workers"), 1, 16, "max_workers")
    require(type(config["max_workers"]) is int, "max_workers must be integer")
    accounts = object_at(config.get("accounts"), "accounts")
    for alias, account in accounts.items():
        identifier(alias, "account alias")
        object_at(account, "account")
        require(type(account.get("authorized")) is bool, "account.authorized must be explicit boolean")
        require(account.get("session", "ephemeral") in ("ephemeral", "dpapi_cookies"), "Invalid session storage")
    platforms = object_at(config.get("platforms"), "platforms")
    require(bool(platforms), "At least one platform is required")
    for name, platform in platforms.items():
        identifier(name, "platform name")
        require(isinstance(object_at(platform, "platform").get("adapter"), str) and ":" in platform["adapter"], "adapter must be module:Class")
        profile = object_at(platform.get("profile", {}), "platform profile")
        validate_adapter_profile(profile, "platform.profile")
    browser = object_at(config.get("browser"), "browser")
    require(type(browser.get("headless")) is bool, "browser.headless must be explicit boolean")
    number(browser.get("load_timeout_seconds"), 1, 300, "browser.load_timeout_seconds")
    number(browser.get("ready_timeout_seconds", 10), 0, 120, "browser.ready_timeout_seconds")
    require(type(config.get("screenshots")) is bool, "screenshots must be explicit boolean")
    tasks = config.get("tasks")
    require(isinstance(tasks, list) and bool(tasks), "tasks must be a nonempty array")
    ids = set()
    for task in tasks:
        object_at(task, "task")
        identifier(task.get("id"), "task id")
        require(task["id"] not in ids, "Duplicate task id")
        ids.add(task["id"])
        require(task.get("platform") in platforms, "Unknown platform")
        require(task.get("account") in accounts, "Unknown account")
        require(isinstance(task.get("url"), str), "url is required")
        task.setdefault("mode", "submit")
        require(task.get("mode") in ("inspect", "fill", "submit"), "mode must be inspect/fill/submit")
        for flag in ("automation_authorized", "test_data", "allow_repeat"):
            require(type(task.get(flag)) is bool, f"{flag} must be explicit boolean")
        require(type(task.get("repeat_authorized_after_unknown", False)) is bool,
                "repeat_authorized_after_unknown must be boolean")
        if task["mode"] != "inspect":
            require(task["automation_authorized"] and task["test_data"] and accounts[task["account"]]["authorized"],
                    "Filling requires explicit automation/account authorization and test_data")
        require(task.get("availability") in ("open", "not_started_visible", "not_started_hidden"), "User-defined availability is required")
        if task.get("success"):
            selector = object_at(task["success"], "success").get("selector")
            require(isinstance(selector, str) and bool(selector.strip()), "success.selector must be nonempty string")
            number(task["success"].get("timeout_seconds"), 1, 120, "success.timeout_seconds")
        number(task.get("submit_attempts", 1), 1, 3, "submit_attempts")
        require(type(task.get("submit_attempts", 1)) is int, "submit_attempts must be integer")
        if task.get("rejection"):
            rule = object_at(task["rejection"], "rejection")
            require(bool(rule.get("selector")) and rule.get("confirms_not_submitted") is True, "rejection rule must explicitly confirm no submission was accepted")
            number(rule.get("timeout_seconds"), 1, 120, "rejection.timeout_seconds")
        if task.get("submit_attempts", 1) > 1:
            require(bool(task.get("rejection")), "Submission retries need an explicit confirmed-not-submitted rule")
        schedule = object_at(task.get("schedule"), "schedule")
        require(not ("at" in schedule and "after_seconds" in schedule), "Choose absolute or relative schedule")
        try:
            ZoneInfo(schedule["timezone"])
        except (KeyError, ZoneInfoNotFoundError, TypeError) as exc:
            raise ConfigError("An installed IANA schedule.timezone is required") from exc
        if "at" in schedule:
            from .scheduling import parse_absolute
            parse_absolute(schedule["at"], schedule["timezone"])
        if "after_seconds" in schedule:
            number(schedule["after_seconds"], 0, 31536000, "after_seconds")
        number(schedule.get("lead_seconds"), 0, 3600, "lead_seconds")
        number(task.get("timeout_seconds"), 1, 86400, "timeout_seconds")
        refresh = object_at(task.get("refresh"), "refresh")
        require(type(refresh.get("enabled")) is bool, "refresh.enabled must be explicit boolean")
        if refresh["enabled"]:
            number(refresh.get("interval_seconds"), 5, 3600, "refresh.interval_seconds")
            number(refresh.get("max_refreshes"), 1, 100, "refresh.max_refreshes")
            require(type(refresh["max_refreshes"]) is int, "max_refreshes must be integer")
        retry = object_at(task.get("retry"), "retry")
        number(retry.get("preparation_attempts"), 1, 10, "retry.preparation_attempts")
        require(type(retry["preparation_attempts"]) is int, "preparation_attempts must be integer")
        number(retry.get("backoff_seconds"), 1, 3600, "retry.backoff_seconds")
        number(task.get("login_timeout_seconds"), 0, 3600, "login_timeout_seconds")
        number(task.get("manual_timeout_seconds", 0), 0, 3600, "manual_timeout_seconds")
        require(not (browser["headless"] and (task["login_timeout_seconds"] > 0 or task.get("manual_timeout_seconds", 0) > 0)), "Manual login/filling needs a visible browser")
        profile = object_at(task.get("profile", {}), "task.profile")
        validate_adapter_profile(profile, "task.profile")
        rules = task.get("fields", [])
        require(isinstance(rules, list), "fields must be an array")
        for rule in rules:
            object_at(rule, "field rule")
            require(isinstance(rule.get("label"), str) and bool(rule["label"]), "field.label is required")
            require(type(rule.get("required")) is bool, "field.required must be explicit boolean")
            require(rule.get("kind") in ("auto", "text", "single", "multi", "signature", "location", "file"), "Unsupported configured kind")
            aliases = rule.get("aliases", [])
            require(isinstance(aliases, list) and all(isinstance(a, str) and bool(a) for a in aliases), "aliases must be nonempty strings")
            candidates = rule.get("text_candidates", [])
            require(isinstance(candidates, list) and all(isinstance(a,str) for a in candidates), "text_candidates must be strings")
            sources = rule.get("text_candidate_sources", ["text_candidates"])
            require(isinstance(sources, list) and bool(sources) and all(isinstance(source, str) and bool(source) for source in sources),
                    "text_candidate_sources must be a nonempty string array")
            if "text_candidate_sources" in rule:
                require(all(source in rule for source in sources), "text_candidate_sources must name fields in the same rule")
            strategies = rule.get("strategies")
            require(isinstance(strategies, list) and bool(strategies) and all(s in ("exact", "fuzzy", "default", "random") for s in strategies), "Explicit matching strategies required")
            require(type(rule.get("fill_optional", False)) is bool, "fill_optional must be boolean")
            require(type(rule.get("random_when_missing", False)) is bool,
                    "random_when_missing must be boolean")
            if rule.get("random_when_missing"):
                require(rule.get("kind") in ("auto", "single", "multi"),
                        "random_when_missing only supports single/multi choices")
            require(rule.get("field_match", "exact") in ("exact", "fuzzy"), "Invalid field_match")
            if "fuzzy" in strategies or rule.get("field_match") == "fuzzy":
                number(rule.get("threshold"), 0, 1, "field.threshold")
                normal = object_at(rule.get("normalization"), "field.normalization")
                for flag in ("nfkc", "casefold", "whitespace", "punctuation"):
                    require(type(normal.get(flag)) is bool, f"normalization.{flag} must be explicit boolean")
            if "random" in strategies:
                require(rule["kind"] in ("auto", "single", "multi"), "Random only supports single/multi choice")
                random = object_at(rule.get("random"), "field.random")
                require(isinstance(random.get("choices"), list) and bool(random["choices"]) and all(isinstance(s,str) and bool(s) for s in random["choices"]), "Explicit random candidate labels required")
                number(random.get("count"), 1, len(set(random["choices"])), "random.count")
                require(type(random["count"]) is int and (rule["kind"] != "single" or random["count"] == 1), "Invalid random count")
            if rule["kind"] in ("signature", "location", "file"):
                require(not any(s in strategies for s in ("random", "fuzzy")), "Special fields require manual handling")
