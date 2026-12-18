import json
import os
import tempfile
import time
from copy import deepcopy
from pathlib import Path

from .browser import DrissionBrowser
from .configuration import ADAPTERS, ConfigError, Settings, load, validate
from .contracts import Decision, PageState, ResultState
from .matching import decide, missing, present, select_rule
from .registry import create_adapter
from .runner import run as run_tasks
from .safety import REPEAT_TESTS, authorize, synthetic_test, validate_form_url, INSPECT, SUBMIT, SafetyError, direct_authorized, validate_direct_url
from .scheduling import normalize_absolute, parse_absolute
from .sessions import AccountLease, CookieVault
from .timing import milestone_lines


LOGIN_URLS = {
    "tencent": "https://docs.qq.com/",
    "wps": "https://account.wps.cn/",
    "jielong": "https://i.jielong.com/login?redirectTo",
}


def infer_platform(url: str) -> str | None:
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    if host in ("www.wjx.top", "www.wjx.cn", "v.wjx.cn"):
        return "wjx"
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


def schedule_block(at: str, timezone: str = "Asia/Shanghai", platform: str = "") -> dict:
    if at.lower() in {"now", "immediate"}:
        parse_absolute("2000-01-01T00:00:00+08:00", timezone)
        return {"timezone": timezone, "after_seconds": 0, "lead_seconds": 0}
    return {"timezone": timezone, "at": normalize_absolute(at, timezone),
            "lead_seconds": 60}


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
        "schedule": schedule_block(at, timezone, platform),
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
        task["schedule"] = schedule_block(at, timezone, task["platform"])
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
        generated.pop("fallback", None)
        if decision.strategy in ("random", "random_missing"):
            generated["strategies"] = ["exact"]
            generated.pop("random", None)
            generated.pop("random_when_missing", None)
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
                "field_match": ("按题型" if rule and rule.get("fallback") else
                                "精确" if rule and field.label in [rule["label"], *rule.get("aliases", [])]
                                else "模糊" if rule else "特殊题"),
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
        "schedule": schedule_block(at, task.get("schedule", {}).get("timezone", "Asia/Shanghai"), platform),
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
                if platform == "wjx":
                    raise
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
            if platform == "wjx" and state == PageState.LOGIN:
                time.sleep(.5)
                continue
            # Some logged-in platform pages report UNKNOWN before their
            # question container appears. Parsing fields is the authoritative
            # check that login and the fill page are both ready.
            try:
                candidate = adapter.fields()
                if platform == "wjx" and candidate.issues:
                    raise ConfigError("问卷星题目无法完整解析：" + ", ".join(candidate.issues))
                if candidate.fields and any(
                    not str(field.label).startswith("unlabelled-") for field in candidate.fields
                ):
                    form = candidate
                    print("页面题目已出现，可以读取。", flush=True)
                    break
            except Exception:
                if platform == "wjx":
                    raise
            if time.monotonic() >= next_notice:
                print("仍在等待登录或填写页出现，请在浏览器完成登录并打开填写页。", flush=True)
                next_notice = time.monotonic() + 15
            time.sleep(.5)
        if form is None:
            raise ConfigError("登录后未发现可填写题目，请确认页面已打开填写弹窗")
        try:
            expanded = adapter.prepare_fields()
            if expanded.fields:
                form = expanded
        except Exception:
            if platform == "wjx":
                raise
        if platform == "wjx" and not form.complete:
            raise ConfigError("问卷星存在未支持或不完整的题目，停止生成")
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
            browser.handoff()
        if lease.handle:
            lease.__exit__(None, None, None)


def prepare_schedule(config_paths: list[str], urls: list[str], base_paths: list[str], ats: list[str],
                     allow_repeat_once: bool = False, inspect_only: bool = False) -> Settings:
    if urls:
        import re
        urls = [re.sub(r"^(https://f\.wps\.cn/g/[A-Za-z0-9]+/)邀你填写「[^」]+」$", r"\1", url) for url in urls]
        settings = build_url_schedule(urls, base_paths or ["config/prefill.json"], ats)
    else:
        if not config_paths:
            raise ConfigError("Provide --config or --url")
        settings = apply_at_overrides(merge_configs(config_paths), ats)
    if inspect_only:
        if allow_repeat_once:
            raise ConfigError("只读检查不能与重复提交同时使用")
        for task in settings.tasks:
            task["mode"] = "inspect"
    if allow_repeat_once:
        if len(settings.tasks) != 1:
            raise ConfigError("--allow-repeat-once requires exactly one task")
        if settings.tasks[0]["mode"] != "submit":
            raise ConfigError("--allow-repeat-once 只适用于提交任务")
        data = deepcopy(settings.data)
        data["tasks"][0]["allow_repeat"] = True
        data["tasks"][0]["_repeat_once"] = True
        validate(data)
        settings = Settings(settings.source, data)
    from .safety import receipt_key
    from .state import StateStore
    from .flow import _submission_block_reason
    ledger = StateStore(settings.path("runtime_dir"))
    seen = set()
    for task in settings.tasks:
        validate_form_url(task["platform"], task["url"])
        account = settings.data["accounts"][task["account"]]
        authorize(task, account, submit=task["mode"] == "submit")
        if task["mode"] == "submit":
            if receipt_key(task) in seen:
                raise ConfigError("同一账号的同一表单不可在一次命令中重复排队")
            seen.add(receipt_key(task))
            if reason := _submission_block_reason(ledger, task):
                raise SafetyError(reason)
        task["scheduled_run"] = True
        task["retry"]["preparation_attempts"] = 1
        task["fields"] = [dict(rule, required=False, fill_optional=False) for rule in task.get("fields", [])]
        for kind, options in (("text", {"choices": ["其他", "同意"]}), ("single", {}), ("multi", {"count": 2})):
            if not any(r.get("fallback") and r["kind"] == kind for r in task["fields"]):
                task["fields"].append(dict(kind=kind, label="@"+kind, fallback=True,
                                           required=False, strategies=["random"], random=options))
        if synthetic_test(task):
            from .configuration import _test_signature_profile
            profile = {**settings.data["platforms"][task["platform"]].get("profile", {}),
                       **task.get("profile", {})}
            if not profile.get("test_handwriting"):
                task.setdefault("profile", {}).update(_test_signature_profile("一"))
            for kind in ("signature", "file"):
                if not any(r["kind"] == kind and r.get("fallback") for r in task["fields"]):
                    task["fields"].append(dict(kind=kind, label="@"+kind, fallback=True,
                                               required=False, strategies=["exact"]))
        schedule = task["schedule"]
        if "at" in schedule:
            schedule["lead_seconds"] = max(60, schedule["lead_seconds"])
            if account["session"] == "dpapi_cookies":
                from .sessions import expiry_summary
                saved = CookieVault(settings.path("runtime_dir"), task["account"], task["platform"]).load()
                print(task["platform"], expiry_summary(saved, parse_absolute(schedule["at"], schedule["timezone"])), flush=True)
            print(f"{task['platform']} {task['mode']} | {schedule['timezone']} {schedule['at']} 到点刷新，提前 {schedule['lead_seconds']} 秒启动", flush=True)
    validate(settings.data)
    return settings


def schedule_configs(config_paths: list[str], urls: list[str], base_paths: list[str], ats: list[str],
                     allow_repeat_once: bool = False, inspect_only: bool = False) -> tuple[str, Settings, list]:
    settings = prepare_schedule(config_paths, urls, base_paths, ats, allow_repeat_once, inspect_only)
    run_id, results = run_tasks(settings, quiet=True)
    return run_id, settings, results


def format_schedule_output(run_id: str, settings: Settings, results: list):
    tasks = {task["id"]: task for task in settings.tasks}
    labels = {
        ResultState.INSPECTED: "已只读检查",
        ResultState.SUCCESS: "成功",
        ResultState.UNKNOWN: "不确定",
        ResultState.FAILED: "失败",
        ResultState.FILLED: "已填写未提交",
        ResultState.CANCELLED: "已取消",
        ResultState.TIMEOUT: "超时",
        ResultState.BLOCKED: "已停止",
        ResultState.NEEDS_INPUT: "需要人工处理",
    }
    print(f"运行编号：{run_id}", flush=True)
    for index, result in enumerate(results, 1):
        task = tasks.get(result.task_id, {})
        timing = result.timing
        print("", flush=True)
        print(f"任务 {index}/{len(results)}", flush=True)
        print(f"链接：{task.get('url', result.task_id)}", flush=True)
        print(f"结果：{labels.get(result.status, result.status)}", flush=True)
        print(f"说明：{result.reason}", flush=True)
        for line in milestone_lines(timing):
            print(line, flush=True)
        if result.manual_handoff:
            print("浏览器已保留，请人工核对。结果不明时不要重复提交。", flush=True)
        if result.status == ResultState.INSPECTED:
            print(f"页面状态：{result.page_state}，题目数：{result.fields}", flush=True)
            missing_reasons = {
                "No unique configured field match": "未找到唯一题名规则",
                "Optional field left unselected by default": "按配置跳过选填题",
                "Special field requires authorized manual completion": "特殊题需人工处理",
                "Field is disabled or readonly": "题目不可编辑",
                "No strategy matched visible candidates": "配置值与题型或可见选项不符",
            }
            for item in result.inspection:
                required = {True: "必填", False: "选填"}.get(item["required"], "必填状态待确认")
                strategy = {"exact": "已有答案", "fuzzy": "候选模糊匹配", "default": "使用默认值",
                            "random": "按配置随机", "random_missing": "按配置随机",
                            "manual": "页面已有值", "missing": "需补充或核对"}.get(item["strategy"], item["strategy"])
                if item["strategy"] == "missing":
                    strategy = missing_reasons.get(item["reason"], strategy)
                print(f"  {item['key']} {item['name']}（{item['kind']}，{required}） → {strategy}", flush=True)
    counts = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    print("\n========================================", flush=True)
    print("本次执行完成", flush=True)
    for status, label in labels.items():
        if counts.get(status):
            print(f"{label}：{counts[status]}", flush=True)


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
        check_url = REPEAT_TESTS.get(platform) or url
        if platform == "wps":
            check_url = url
        adapter = create_adapter({"adapter": ADAPTERS[platform], "profile": {}}, browser,
                                 {"availability": "open", "direct_authorization_url": check_url})
        account_page = platform == "wps" and check_url == LOGIN_URLS["wps"]
        if not account_page:
            adapter.open(check_url)
        deadline = time.monotonic() + 30
        confirmed = False
        while time.monotonic() < deadline:
            if account_page:
                if infer_platform(browser.url) == "wps" and browser.js(
                    "return /退出登录|退出账号|注销登录/.test(document.body.innerText)"
                ):
                    confirmed = True
                    break
                time.sleep(.5)
                continue
            state = adapter.state()
            if state in (PageState.BLOCKED, PageState.MANUAL):
                raise SafetyError(f"登录后检查页需要人工处理：{state}")
            if getattr(adapter, "session_ready", lambda: False)():
                if platform == "jielong":
                    adapter.enter_if_needed()
                    if adapter.state() != PageState.OPEN:
                        raise SafetyError("未能确认接龙登录状态")
                confirmed = True
                break
            try:
                form = adapter.fields()
            except Exception:
                form = None
            if form and form.fields:
                confirmed = True
                break
            if state in (PageState.OPEN, PageState.NOT_STARTED_VISIBLE, PageState.NOT_STARTED_HIDDEN):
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
            browser.handoff()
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
