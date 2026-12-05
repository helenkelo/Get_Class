"""The fixed test scope cannot be expanded by ordinary task configuration."""
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit

import json
import os
from pathlib import Path
import tempfile

SCOPE_PATH = Path(__file__).with_name("test_scope.json")
_SCOPE = json.loads(SCOPE_PATH.read_text(encoding="utf-8"))
SUBMIT, INSPECT, LANDINGS = (_SCOPE[key] for key in ("SUBMIT", "INSPECT", "LANDINGS"))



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
            return True
        if source == "jielong.com" or source.endswith(".jielong.com"):
            return target == "jielong.com" or target.endswith(".jielong.com")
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


def authorize(task: dict, account: dict, actual: str | None = None, submit: bool = False) -> None:
    if direct_authorized(task):
        validate_direct_url(task["url"])
        if not account.get("authorized") or not task.get("automation_authorized"):
            raise SafetyError("Explicit account and automation authorization are required")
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
    return sha256(f"{task['account']}|{url}".encode()).hexdigest()
