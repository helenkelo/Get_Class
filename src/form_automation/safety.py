"""The fixed test scope cannot be expanded by ordinary task configuration."""
from hashlib import sha256
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

import json
import os
from pathlib import Path
import tempfile

SCOPE_PATH = Path(__file__).with_name("test_scope.json")
_SCOPE = json.loads(SCOPE_PATH.read_text(encoding="utf-8"))
SUBMIT, INSPECT, LANDINGS = (_SCOPE[key] for key in ("SUBMIT", "INSPECT", "LANDINGS"))
REPEAT_TESTS = _SCOPE["REPEAT_TESTS"]


def repeat_test(task):
    return task["url"] == REPEAT_TESTS.get(task["platform"])


def explicit_repeat(task):
    return (task.get("_repeat_once") is True and task.get("allow_repeat") is True
            and task.get("mode") == "submit")


def synthetic_test(task):
    if repeat_test(task):
        return True
    special = _SCOPE.get("SYNTHETIC_TESTS", {}).get(task["url"])
    if special:
        return task["platform"] == special["platform"] and task["account"] == special["account"]
    grant = _SCOPE.get("TIMED_TESTS", {}).get(task["url"])
    if not grant or task["platform"] != grant["platform"] or task["account"] != grant["account"]:
        return False
    if explicit_repeat(task):
        return True
    from .scheduling import parse_absolute
    schedule = task["schedule"]
    return ("at" in schedule and not task["allow_repeat"] and
            parse_absolute(schedule["at"], schedule["timezone"]) == parse_absolute(grant["at"], "Asia/Shanghai"))


def validate_form_url(platform, url):
    import re
    parts = urlsplit(validate_direct_url(url))
    paths = {
        "wjx": ({"www.wjx.top", "v.wjx.cn", "www.wjx.cn"}, r"/(?:vm|vj|jq)/[\w-]+\.aspx"),
        "tencent": ({"docs.qq.com"}, r"/form/page/[A-Za-z0-9_-]+/?"),
        "wps": ({"f.wps.cn"}, r"/(?:g|ksform/w/(?:seq|write))/[A-Za-z0-9]+/?"),
        "jielong": ({"jielong.com", "i.jielong.com"}, r"/(?:s|c|fb)/[A-Za-z0-9_+=%-]+/?"),
    }
    hosts, pattern = paths[platform]
    if (parts.hostname not in hosts or not re.fullmatch(pattern, parts.path)
            or "profile-template" in url or any(c.isspace() for c in url)):
        raise SafetyError("请提供对应平台完整的 HTTPS 表单链接，去掉分享文案")


READ_ONLY_ROUTES = frozenset(_SCOPE.get("READ_ONLY_ROUTES", []))
ONE_TIME_SCHEDULED_SUBMISSIONS = _SCOPE.get("ONE_TIME_SCHEDULED_SUBMISSIONS", {})



class SafetyError(RuntimeError):
    pass


def direct_authorized(task: dict) -> bool:
    return task.get("direct_authorization") is True


def validate_direct_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.port not in (None, 443):
            raise ValueError()
        return url
    except (ValueError, TypeError) as exc:
        raise SafetyError("Direct task URLs must be exact HTTPS URLs without credentials") from exc


def dynamic_landing_allowed(original: str, actual: str) -> bool:
    try:
        left, right = urlsplit(validate_direct_url(original)), urlsplit(validate_direct_url(actual))
        source = left.hostname.lower()
        target = right.hostname.lower()
        if source == target:
            if source == "docs.qq.com" or source.endswith((".wjx.cn", ".wjx.top")):
                return left.path.rstrip("/") == right.path.rstrip("/")
            if source == "f.wps.cn":
                return left.path.rstrip("/").split("/")[-1] == right.path.rstrip("/").split("/")[-1]
            return left.path.rstrip("/") == right.path.rstrip("/")
        if source == "jielong.com" and target == "i.jielong.com":
            import re
            return bool(re.fullmatch(r"/(?:fb|c)/[A-Za-z0-9]+/?", right.path))
        if original in REPEAT_TESTS.values():
            return actual in LANDINGS.get(original, [])
        return False
    except (SafetyError, AttributeError):
        return False


def canonical(url: str) -> str:
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.username or p.password or p.query or p.fragment or p.port not in (None, 443):
            raise ValueError()
        return f"https://{p.hostname}{p.path.rstrip('/')}"
    except (ValueError, TypeError) as exc:
        raise SafetyError("URL must be exact HTTPS test link without query/fragment/credentials") from exc


def classification(platform: str, url: str) -> str:
    link = canonical(url)
    if repeat_test({"platform": platform, "url": url}):
        return "submit_test"
    if platform in SUBMIT and link == canonical(SUBMIT[platform]):
        return "submit_test"
    if platform in INSPECT and link == canonical(INSPECT[platform]):
        return "inspect_only"
    raise SafetyError("Link is outside the user-provided test scope")


def landing_allowed(original: str, actual: str) -> bool:
    try:
        candidates = [original]
        candidates.extend(v for key, values in LANDINGS.items() if canonical(key) == canonical(original) for v in values)
        def identity(url):
            parts = urlsplit(url)
            base = canonical(urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")))
            return base + ("?" + parts.query if parts.query else "") + ("#" + parts.fragment if parts.fragment else "")
        return identity(actual) in {identity(v) for v in candidates}
    except SafetyError:
        return False


def register_inspect(platform: str, url: str, landings=(), replace: bool = False, path: Path = SCOPE_PATH) -> dict:
    from .configuration import identifier
    identifier(platform, "platform alias")
    link = canonical(url)
    approved_landings = []
    for landing in landings:
        parts = urlsplit(landing)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.port not in (None, 443):
            raise SafetyError("Landing URLs must be exact HTTPS URLs without credentials or a nonstandard port")
        approved_landings.append(landing)

    scope = json.loads(path.read_text(encoding="utf-8"))
    submit = scope.setdefault("SUBMIT", {})
    inspect = scope.setdefault("INSPECT", {})
    landing_map = scope.setdefault("LANDINGS", {})
    if platform in submit:
        raise SafetyError("Platform alias is already used for a submit URL; choose a separate inspect-only alias")
    current = inspect.get(platform)
    if current and canonical(current) != link and not replace:
        raise SafetyError("Platform alias already has a different inspect URL; choose another alias or pass --replace")
    inspect[platform] = link
    if approved_landings:
        entries = landing_map.setdefault(link, [])
        entries.extend(value for value in approved_landings if value not in entries)

    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(scope, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    return {"registered": platform, "url": link, "landings": approved_landings, "scope": str(path)}


def route_without_query(url: str) -> str:
    parts = urlsplit(url)
    return f"https://{parts.hostname}{parts.path.rstrip('/')}"


def authorize(task: dict, account: dict, actual: str | None = None, submit: bool = False) -> None:
    if submit:
        timed = _SCOPE.get("TIMED_TESTS", {}).get(task["url"])
        if timed and not synthetic_test(task):
            raise SafetyError("定时测试请核对原账号，另选时间请对单个任务使用 --allow-repeat-once")
        if timed and not explicit_repeat(task) and datetime.now().date() != datetime.fromisoformat(timed["at"]).date():
            raise SafetyError("原定日期已过，重新预约请使用 --allow-repeat-once")
        if task.get("repeat_authorized_after_unknown") or task.get("submit_attempts", 1) != 1:
            raise SafetyError("结果不明须先核实，禁止自动重提")
        if task.get("allow_repeat") and not (explicit_repeat(task) or repeat_test(task)):
            raise SafetyError("请使用 schedule --allow-repeat-once 显式授权单个任务")
        if direct_authorized(task):
            validate_form_url(task["platform"], task["url"])
    if submit or task["mode"] != "inspect":
        if any(route_without_query(task["url"]) == route_without_query(link) for link in INSPECT.values()):
            raise SafetyError("已登记的只读地址禁止填写与提交")
        for url in (task["url"], actual):
            if url is None:
                continue
            route = route_without_query(url)
            if route in READ_ONLY_ROUTES:
                from .scheduling import parse_absolute
                permission = ONE_TIME_SCHEDULED_SUBMISSIONS.get(route)
                schedule = task["schedule"]
                if not (
                    permission and task["url"] == permission["url"] and url == permission["url"]
                    and task["platform"] == "wjx" and task["mode"] == "submit"
                    and direct_authorized(task) and "at" in schedule
                    and not task.get("allow_repeat") and not task.get("repeat_authorized_after_unknown")
                    and task.get("submit_attempts", 1) == 1
                    and os.environ.get("WJX_CONSENT_URL") == permission["url"]
                ):
                    raise SafetyError("该问卷仅允许只读检查或本次授权的预约提交")
                allowed_at = datetime.fromisoformat(permission["at"])
                if (
                    parse_absolute(schedule["at"], schedule["timezone"]) != allowed_at
                    or datetime.now(allowed_at.tzinfo).date() != allowed_at.date()
                ):
                    raise SafetyError("该问卷的一次提交授权仅适用指定日期和时间")
    if direct_authorized(task):
        validate_direct_url(task["url"])
        if not account.get("authorized") or not task.get("automation_authorized"):
            raise SafetyError("Explicit account and automation authorization are required")
        if actual and task.get("_landing") and actual != task["_landing"]:
            raise SafetyError("接龙填写地址发生变化")
        if actual is not None and not dynamic_landing_allowed(task["url"], actual):
            raise SafetyError("Actual URL left the direct task's exact platform domain")
        return
    category = classification(task["platform"], task["url"])
    if not account.get("authorized") or not task.get("automation_authorized") or not task.get("test_data"):
        raise SafetyError("Explicit account/automation authorization and test data are required")
    if submit and category != "submit_test":
        raise SafetyError("This test link must never submit")
    if actual is not None and not landing_allowed(task["url"], actual):
        raise SafetyError("Actual URL is outside the exact approved landing URLs")


def receipt_key(task: dict) -> str:
    url = validate_direct_url(task["url"]) if direct_authorized(task) else canonical(task["url"])
    route = route_without_query(url)
    if route in ONE_TIME_SCHEDULED_SUBMISSIONS:
        return sha256(route.encode()).hexdigest()
    if direct_authorized(task):
        if task["platform"] == "wps":
            route = "https://f.wps.cn/g/" + route.split("/")[-1] + "/"
        url = route
    return sha256(f"{task['account']}|{url}".encode()).hexdigest()
