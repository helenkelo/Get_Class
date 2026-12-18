import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit


def redact(value, key: str = ""):
    if any(word in key.lower() for word in ("password", "token", "cookie", "secret", "answer", "value", "authorization")):
        return "[redacted]"
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        def safe_url(match):
            url = match.group()
            return f"{urlsplit(url).hostname}/[link:{sha256(url.encode()).hexdigest()[:10]}]"
        value = re.sub(r"https?://[^\s<>]+", safe_url, value)
        value = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email]", value)
        value = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[phone]", value)
        return value[:2000]
    return value


class Reporter:
    def __init__(self, directory: Path, task: dict, run_id: str, quiet: bool = False):
        self.directory = directory / run_id / task["id"]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.task = task
        self.run_id = run_id
        self.quiet = quiet

    def event(self, event: str, level: str = "INFO", **details):
        record = redact({"time": datetime.now(timezone.utc).isoformat(), "level": level,
                         "run": self.run_id, "task": self.task["id"],
                         "platform": self.task["platform"], "account": self.task["account"],
                         "url": self.task["url"], "event": event, **details})
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        if not self.quiet:
            print(json.dumps(record, ensure_ascii=False), flush=True)
        if event == "missing_required" and not self.quiet:
            # Console only: original URL is a fixed approved test link, never credentials.
            print(f"缺少必填项 | 字段: {redact(details.get('field',''))} | 题型: {details.get('kind','')} | 链接: {self.task['url']} | 账号: {self.task['account']} | 匹配: {details.get('match','')} | 建议: {details.get('action','')}", flush=True)

    def save_review(self, rows):
        from .sessions import _dpapi
        target = self.directory / "review.dpapi"
        temporary = target.with_suffix(".new")
        temporary.write_bytes(_dpapi(json.dumps(rows, ensure_ascii=False).encode(), True))
        temporary.replace(target)

    def result(self, result: dict):
        (self.directory / "result.json").write_text(json.dumps(redact(result), ensure_ascii=False, indent=2), encoding="utf-8")
