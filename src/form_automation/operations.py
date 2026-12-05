import json
import os
import tempfile
import time
from copy import deepcopy
from pathlib import Path

from .browser import DrissionBrowser
from .configuration import ConfigError, Settings, load, validate
from .contracts import Decision, PageState, ResultState
from .matching import decide, missing, present, select_rule
from .registry import create_adapter
from .runner import run as run_tasks
from .safety import INSPECT, SUBMIT, SafetyError, direct_authorized, validate_direct_url
from .scheduling import normalize_absolute, parse_absolute
from .sessions import AccountLease, CookieVault


ADAPTERS = {
    "tencent": "form_automation.adapters.tencent:TencentAdapter",
    "wps": "form_automation.adapters.wps:WPSAdapter",
    "jielong": "form_automation.adapters.jielong:JielongAdapter",
}

LOGIN_URLS = {
    "tencent": "https://docs.qq.com/",
    "wps": "https://account.wps.cn/",
    "jielong": "https://i.jielong.com/login?redirectTo",
}


def infer_platform(url: str) -> str | None:
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    if host == "docs.qq.com":
        return "tencent"
    if host == "f.wps.cn" or host == "account.wps.cn" or host.endswith(".wps.cn"):
        return "wps"
    if host == "jielong.com" or host.endswith(".jielong.com"):
        return "jielong"
    return None


def infer_adapter(url: str) -> str:
    platform = infer_platform(url)
    if not platform:
        raise ConfigError("Cannot infer platform adapter for this host")
    return ADAPTERS[platform]


def default_account_url(platform: str) -> str:
    platform = platform.lower()
    if platform not in ADAPTERS:
        raise ConfigError("Unsupported platform")
    url = LOGIN_URLS.get(platform) or SUBMIT.get(platform) or INSPECT.get(platform)
    if not url:
        raise ConfigError("No registered URL is available for this platform; pass --url explicitly")
    return url


def _write_json(path: Path, value: dict):
    path = path.resolve()
    if not path.parent.is_dir():
        raise ConfigError("Configuration output directory does not exist")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def _base_task(settings: Settings, url: str) -> dict:
    exact = [task for task in settings.tasks if task["url"] == url]
    if len(exact) == 1:
        return deepcopy(exact[0])
    if len(settings.tasks) == 1:
        return deepcopy(settings.tasks[0])
    platform = infer_platform(url)
    same = [task for task in settings.tasks if infer_platform(task["url"]) == platform]
    if len(same) == 1:
        return deepcopy(same[0])
    raise ConfigError("Base configuration must contain one task or one task matching the target platform")


def schedule_block(at: str, timezone: str = "Asia/Shanghai") -> dict:
    if at.lower() in {"now", "immediate"}:
        parse_absolute("2000-01-01T00:00:00+08:00", timezone)
        return {"timezone": timezone, "after_seconds": 0, "lead_seconds": 0}
    return {"timezone": timezone, "at": normalize_absolute(at, timezone), "lead_seconds": 0}


def _task_id(platform: str, url: str) -> str:
    from hashlib import sha256
    return f"{platform}-{sha256(url.encode()).hexdigest()[:10]}"


def build_dynamic_config(base: Settings, url: str, at: str) -> dict:
    validate_direct_url(url)
    task = _base_task(base, url)
    source_platform = task["platform"]
    platform = infer_platform(url)
    if platform is None:
        raise ConfigError("Unsupported platform host")
    account_alias = task["account"]
    account = deepcopy(base.data["accounts"][account_alias])
    browser = deepcopy(base.data["browser"])
    browser["headless"] = False
    timezone = task.get("schedule", {}).get("timezone", "Asia/Shanghai")
    task.update({
        "id": _task_id(platform, url),
        "platform": platform,
        "url": url,
        "mode": "submit",
        "availability": "open",
        "direct_authorization": True,
        "schedule": schedule_block(at, timezone),
    })
    task.pop("scope", None)
    task.setdefault("login_timeout_seconds", 180)
    task.setdefault("manual_timeout_seconds", 0)
    task.setdefault("timeout_seconds", max(300, task["login_timeout_seconds"] + 180))
    config = {
        "version": 1,
        "runtime_dir": str(base.path("runtime_dir")),
        "artifacts_dir": str(base.path("artifacts_dir")),
        "max_workers": max(1, min(16, base.data["max_workers"])),
        "screenshots": False,
        "browser": browser,
        "accounts": {account_alias: account},
        "platforms": {
            platform: {
                "adapter": ADAPTERS[platform],
                "profile": deepcopy(base.data["platforms"][source_platform].get("profile", {}))
                if source_platform == platform and source_platform in base.data["platforms"] else {},
            }
        },
        "tasks": [task],
    }
    validate(config)
    return config


def _merge_named(target: dict, source: dict, label: str):
    for name, value in source.items():
        if name in target and target[name] != value:
            raise ConfigError(f"Conflicting {label} alias: {name}")
        target.setdefault(name, deepcopy(value))


def merge_configs(paths: list[str | Path]) -> Settings:
    loaded = [load(path) for path in paths]
    first = loaded[0]
    data = {
        "version": 1,
        "runtime_dir": str(first.path("runtime_dir")),
        "artifacts_dir": str(first.path("artifacts_dir")),
        "max_workers": max(item.data["max_workers"] for item in loaded),
        "screenshots": False,
        "browser": deepcopy(first.data["browser"]),
        "accounts": {},
        "platforms": {},
        "tasks": [],
    }
    data["browser"]["headless"] = False
    seen = {}
    for source, item in zip(paths, loaded):
        _merge_named(data["accounts"], item.data["accounts"], "account")
        _merge_named(data["platforms"], item.data["platforms"], "platform")
        for task in item.tasks:
            task = deepcopy(task)
            original = task["id"]
            if original in seen:
                stem = Path(source).stem.replace("_", "-")
                task["id"] = f"{stem}-{original}"[:64]
            if task["id"] in seen:
                raise ConfigError("Duplicate task id after merging configurations")
            seen[task["id"]] = True
            data["tasks"].append(task)
    validate(data)
    return Settings(Path(paths[0]).resolve(), data)


def build_url_schedule(urls: list[str], base_paths: list[str], ats: list[str]) -> Settings:
    if len(base_paths) == 1:
        base_paths = base_paths * len(urls)
    if len(base_paths) != len(urls):
        raise ConfigError("Provide one base configuration or one per URL")
    if not ats:
        ats = ["now"] * len(urls)
    if len(ats) == 1:
        ats = ats * len(urls)
    if len(ats) != len(urls):
        raise ConfigError("Provide one --at value or one per URL")
    configs = [build_dynamic_config(load(path), url, at) for path, url, at in zip(base_paths, urls, ats)]
    first = configs[0]
    data = {
        "version": 1,
        "runtime_dir": first["runtime_dir"],
        "artifacts_dir": first["artifacts_dir"],
        "max_workers": max(config["max_workers"] for config in configs),
        "screenshots": False,
        "browser": deepcopy(first["browser"]),
        "accounts": {},
        "platforms": {},
        "tasks": [],
    }
    for config in configs:
        _merge_named(data["accounts"], config["accounts"], "account")
        _merge_named(data["platforms"], config["platforms"], "platform")
        data["tasks"].extend(config["tasks"])
    validate(data)
    return Settings(Path(base_paths[0]).resolve(), data)


def apply_at_overrides(settings: Settings, ats: list[str]) -> Settings:
    if not ats:
        return settings
    if len(ats) == 1:
        ats = ats * len(settings.tasks)
    if len(ats) != len(settings.tasks):
        raise ConfigError("Provide one --at value or one per task")
    data = deepcopy(settings.data)
    for task, at in zip(data["tasks"], ats):
        timezone = task.get("schedule", {}).get("timezone", "Asia/Shanghai")
        task["schedule"] = schedule_block(at, timezone)
    validate(data)
    return Settings(settings.source, data)


def _generated_fields(form, rules: list[dict], signature_plan: str | None = None):
    fields = []
    preview = []
    needs = []
    unmatched_optional = []
    decisions = []
    for field in form.fields:
        rule = select_rule(field, rules)
        decision = (
            Decision(field, signature_plan, "synthetic_test", "Configured authorized test signature")
            if field.kind == "signature" and signature_plan
            else decide(field, rules)
        )
        decisions.append(decision)
        required = field.required is True or bool(rule and rule["required"]) or (field.required is None and rule is None)
        generated = deepcopy(rule) if rule else {"strategies": ["exact"]}
        generated.update({
            "key": field.key,
            "label": field.label,
            "kind": field.kind,
            "required": required,
            "fill_optional": bool(rule and rule.get("fill_optional", False)),
        })
        if decision.matched:
            if field.kind == "text":
                generated["value"] = decision.value
            elif field.kind == "single":
                generated["value"] = decision.value[0]
            elif field.kind == "multi":
                generated["value"] = list(decision.value)
            preview.append({
                "field": field.label,
                "kind": field.kind,
                "required": required,
                "value": decision.value,
                "strategy": decision.strategy,
            })
        fields.append(generated)
    for problem in missing(form.fields, decisions, rules):
        field = next((item for item in form.fields if item.label == problem["field"]), None)
        rule = select_rule(field, rules) if field else None
        if field and field.kind == "signature":
            problem["match"] = "需要人工签名，未自动代签"
        elif rule and not present(rule.get("value")):
            problem["match"] = "个人预留信息为空"
        needs.append(problem)
    required_labels = {item["field"] for item in needs}
    for field, decision in zip(form.fields, decisions):
        if not decision.matched and field.label not in required_labels:
            rule = select_rule(field, rules)
            if field.kind == "signature":
                reason = "需要人工签名，未自动代签"
            elif rule and not present(rule.get("value")):
                reason = "个人预留信息为空"
            else:
                reason = decision.reason
            unmatched_optional.append({
                "field": field.label,
                "kind": field.kind,
                "match": reason,
            })
    return fields, preview, needs, unmatched_optional


def _generated_config(base: Settings, base_task: dict, url: str, at: str, fields: list[dict]) -> dict:
    source_platform = base_task["platform"]
    platform = infer_platform(url)
    if platform is None:
        raise ConfigError("Unsupported platform host")
    task = deepcopy(base_task)
    task.update({
        "id": _task_id(platform, url),
        "platform": platform,
        "url": url,
        "mode": "submit",
        "availability": "open",
        "direct_authorization": True,
        "fields": fields,
        "schedule": schedule_block(at, task.get("schedule", {}).get("timezone", "Asia/Shanghai")),
    })
    config = {
        "version": 1,
        "runtime_dir": str(base.path("runtime_dir")),
        "artifacts_dir": str(base.path("artifacts_dir")),
        "max_workers": 1,
        "screenshots": False,
        "browser": deepcopy(base.data["browser"]),
        "accounts": {task["account"]: deepcopy(base.data["accounts"][task["account"]])},
        "platforms": {
            platform: {
                "adapter": ADAPTERS[platform],
                "profile": deepcopy(base.data["platforms"][source_platform].get("profile", {}))
                if source_platform == platform and source_platform in base.data["platforms"] else {},
            }
        },
        "tasks": [task],
    }
    config["browser"]["headless"] = False
    validate(config)
    return config


def extract_template(base_path: str | Path, url: str, at: str, out_path: str | Path) -> dict:
    started = time.monotonic()
    base = load(base_path)
    base_task = _base_task(base, url)
    schedule_block(at, base_task.get("schedule", {}).get("timezone", "Asia/Shanghai"))
    platform = infer_platform(url)
    if platform is None:
        raise ConfigError("Unsupported platform host")
    runtime = base.path("runtime_dir")
    account_alias = base_task["account"]
    account = base.data["accounts"][account_alias]
    browser = None
    lease = AccountLease(runtime, account_alias)
    try:
        lease.__enter__()
        browser = DrissionBrowser(base.data["browser"], runtime)
        vault = CookieVault(runtime, account_alias, platform)
        persisted = account.get("session") == "dpapi_cookies"
        if persisted:
            cookies = vault.load()
            if cookies:
                browser.restore_cookies(cookies)
        adapter = create_adapter(
            {"adapter": ADAPTERS[platform], "profile": base.data["platforms"][base_task["platform"]].get("profile", {})
             if base_task["platform"] == platform and base_task["platform"] in base.data["platforms"] else {}},
            browser,
            {**base_task.get("profile", {}), "availability": base_task["availability"],
             "success": base_task.get("success"), "rejection": base_task.get("rejection")},
        )
        print("检查登录状态……", flush=True)
        print("如未登录，请在浏览器中完成扫码或微信登录；登录确认后工具会尝试打开平台正常填写入口。", flush=True)
        adapter.open(url)
        deadline = time.monotonic() + max(180, base_task.get("login_timeout_seconds", 180))
        login_notice = False
        next_notice = time.monotonic() + 15
        form = None
        while time.monotonic() < deadline:
            try:
                state = adapter.state()
            except Exception:
                time.sleep(.5)
                continue
            if state in (PageState.BLOCKED, PageState.MANUAL):
                raise SafetyError(f"页面需要人工处理：{state}")
            if state in (PageState.NOT_STARTED_HIDDEN, PageState.NOT_STARTED_VISIBLE):
                print("登录状态：已确认；平台页面尚未开放填写。", flush=True)
                raise ConfigError("页面尚未开放，当前无法提取真实题目")
            if state == PageState.CLOSED:
                print("登录状态：已确认；平台页面已结束。", flush=True)
                raise ConfigError("页面已结束，当前无法提取真实题目")
            if state == PageState.LOGIN and not login_notice:
                print("当前未登录，请在打开的浏览器中扫码或微信登录……", flush=True)
                login_notice = True
            if getattr(adapter, "session_ready", lambda: False)():
                if not login_notice:
                    print("登录状态：已确认，正在检查填写页。", flush=True)
                    login_notice = True
                try:
                    adapter.enter_if_needed()
                except Exception as exc:
                    raise SafetyError(f"无法打开平台正常填写入口：{exc}") from exc
            # Some logged-in platform pages report UNKNOWN before their
            # question container appears. Parsing fields is the authoritative
            # check that login and the fill page are both ready.
            try:
                candidate = adapter.fields()
                if candidate.fields and any(
                    not str(field.label).startswith("unlabelled-") for field in candidate.fields
                ):
                    form = candidate
                    print("登录状态：已确认，页面题目已出现。", flush=True)
                    break
            except Exception:
                pass
            if time.monotonic() >= next_notice:
                print("仍在等待登录或填写页出现；请在浏览器完成登录并打开接龙填写页。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(.5)
        if form is None:
            raise ConfigError("登录后未发现可填写题目，请确认页面已打开填写弹窗")
        try:
            expanded = adapter.prepare_fields()
            if expanded.fields:
                form = expanded
        except Exception:
            pass
        signature_plan = None
        adapter_profile = getattr(adapter, "profile", {})
        if adapter_profile.get("synthetic_special_fields") and adapter_profile.get("test_handwriting"):
            signature_plan = (
                "横线"
                if adapter_profile.get("test_signature_mode") == "line"
                else adapter_profile.get("test_signature_text", "山水")
            )
        fields, preview, needs, unmatched_optional = _generated_fields(
            form, base_task.get("fields", []), signature_plan=signature_plan
        )
        if persisted:
            cookies = browser.cookies()
            if cookies:
                vault.save(cookies)
        config = _generated_config(base, base_task, url, at, fields)
        output = Path(out_path).resolve()
        _write_json(output, config)
        return {
            "url": url,
            "config_path": str(output),
            "preview": preview,
            "needs_input": needs,
            "unmatched_optional": unmatched_optional,
            "elapsed": time.monotonic() - started,
        }
    finally:
        if browser:
            browser.close()
        if lease.handle:
            lease.__exit__(None, None, None)


def schedule_configs(config_paths: list[str], urls: list[str], base_paths: list[str], ats: list[str],
                     allow_repeat_once: bool = False) -> tuple[str, Settings, list]:
    if urls:
        settings = build_url_schedule(urls, base_paths or ["config/prefill.json"], ats)
    else:
        if not config_paths:
            raise ConfigError("Provide --config or --url")
        settings = apply_at_overrides(merge_configs(config_paths), ats)
    if allow_repeat_once:
        if len(settings.tasks) != 1:
            raise ConfigError("--allow-repeat-once requires exactly one task")
        data = deepcopy(settings.data)
        data["tasks"][0]["allow_repeat"] = True
        validate(data)
        settings = Settings(settings.source, data)
    run_id, results = run_tasks(settings, quiet=True)
    return run_id, settings, results


def format_schedule_output(run_id: str, settings: Settings, results: list):
    tasks = {task["id"]: task for task in settings.tasks}
    labels = {
        ResultState.SUCCESS: "成功",
        ResultState.UNKNOWN: "不确定",
        ResultState.FAILED: "失败",
        ResultState.FILLED: "已填写未提交",
        ResultState.CANCELLED: "已取消",
        ResultState.TIMEOUT: "超时",
        ResultState.BLOCKED: "已停止",
        ResultState.NEEDS_INPUT: "需要人工处理",
    }
    total = 0
    print(f"运行编号：{run_id}", flush=True)
    for index, result in enumerate(results, 1):
        task = tasks.get(result.task_id, {})
        timing = result.timing
        task_seconds = timing.get("task_seconds") or 0
        total += task_seconds
        print("", flush=True)
        print(f"任务 {index}/{len(results)}", flush=True)
        print(f"链接：{task.get('url', result.task_id)}", flush=True)
        print(f"结果：{labels.get(result.status, result.status)}", flush=True)
        print(f"说明：{result.reason}", flush=True)
        fill_seconds = timing.get("fill_to_submit_seconds")
        print(f"填写至提交结束：{'未提交' if fill_seconds is None else f'{fill_seconds:.3f} 秒'}", flush=True)
        print(f"提交动作耗时：{timing.get('submit_action_seconds') or 0:.3f} 秒", flush=True)
        print(f"任务总耗时：{task_seconds:.3f} 秒", flush=True)
    counts = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    print("\n========================================", flush=True)
    print("本次执行完成", flush=True)
    for status, label in labels.items():
        if counts.get(status):
            print(f"{label}：{counts[status]}", flush=True)
    print(f"任务总耗时：{total:.3f} 秒", flush=True)


def account_login(platform: str, account_alias: str, url: str | None = None) -> dict:
    started = time.monotonic()
    platform = platform.lower()
    if platform not in ADAPTERS:
        raise ConfigError("Unsupported platform")
    url = url or default_account_url(platform)
    inferred = infer_platform(url)
    if inferred != platform:
        raise ConfigError("The explicit URL does not belong to the selected platform")
    root = Path(__file__).resolve().parents[2]
    prefill = root / "config" / "prefill.json"
    base = load(prefill)
    runtime = base.path("runtime_dir")
    browser = None
    lease = AccountLease(runtime, account_alias)
    try:
        lease.__enter__()
        browser = DrissionBrowser({**base.data["browser"], "headless": False}, runtime)
        vault = CookieVault(runtime, account_alias, platform)
        cookies = vault.load()
        if cookies:
            browser.restore_cookies(cookies)
        print(f"已打开登录页：{url}", flush=True)
        print("请在浏览器中完成登录，完成后回到终端按 Enter。", flush=True)
        browser.open(url)
        input()
        check_url = SUBMIT.get(platform) or INSPECT.get(platform) or url
        adapter = create_adapter({"adapter": ADAPTERS[platform], "profile": {}}, browser, {"availability": "open"})
        browser.open(check_url)
        deadline = time.monotonic() + 30
        confirmed = False
        while time.monotonic() < deadline:
            state = adapter.state()
            if state in (PageState.BLOCKED, PageState.MANUAL):
                raise SafetyError(f"登录后检查页需要人工处理：{state}")
            if getattr(adapter, "session_ready", lambda: False)():
                confirmed = True
                break
            try:
                form = adapter.fields()
            except Exception:
                form = None
            if form and form.fields:
                confirmed = True
                break
            if state in (PageState.OPEN, PageState.NOT_STARTED_VISIBLE, PageState.NOT_STARTED_HIDDEN, PageState.CLOSED):
                confirmed = True
                break
            time.sleep(.5)
        if not confirmed:
            raise ConfigError("登录后未能通过平台页面自动确认登录状态")
        cookies = browser.cookies()
        if not cookies:
            raise ConfigError("登录后没有可保存的 Cookie")
        vault.save(cookies)
        print(f"登录状态：已确认\n检查页：{check_url}", flush=True)
        return {"platform": platform, "url": url, "account": account_alias,
                "logged_in": True, "elapsed": time.monotonic() - started}
    finally:
        if browser:
            browser.close()
        if lease.handle:
            lease.__exit__(None, None, None)


def account_logout(platform: str, account_alias: str) -> dict:
    platform = platform.lower()
    if platform not in ADAPTERS:
        raise ConfigError("Unsupported platform")
    root = Path(__file__).resolve().parents[2]
    prefill = load(root / "config" / "prefill.json")
    vault = CookieVault(prefill.path("runtime_dir"), account_alias, platform)
    existed = vault.path.exists()
    if existed:
        vault.path.unlink()
    return {"platform": platform, "account": account_alias, "logged_out": True, "session_removed": existed}
