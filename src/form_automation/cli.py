import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit
from .configuration import load, ConfigError, identifier, inspect_template
from .contracts import ResultState
from .safety import classification, direct_authorized, receipt_key, register_inspect, SafetyError


def parser():
    p = argparse.ArgumentParser(prog="form-automation", description="Configuration-driven form templates, scheduled submission and account sessions")
    p.add_argument("--version", action="version", version="0.1.0")
    sub = p.add_subparsers(dest="command", required=True)
    review = sub.add_parser("review", help="本机解密查看随机与非精确答案")
    review.add_argument("run_id")
    sub.add_parser("doctor", help="Read-only local environment inspection")
    template = sub.add_parser("template", help="Login, extract fields and write one configuration per URL")
    template.add_argument("--url", action="append", required=True, help="Form URL; repeat for up to two URLs")
    template.add_argument("--at", action="append", required=True,
                          help="Start time as YYYY-MM-DD HH:MM (24-hour) or 'now'; one per URL")
    template.add_argument("--base-config", action="append", required=True, help="Prefill configuration; one per URL")
    template.add_argument("--out", action="append", required=True, help="Generated configuration path; one per URL")
    template.add_argument("--replace-output", action="store_true", help="Replace existing generated configuration files")
    schedule = sub.add_parser("schedule", help="Run one or more configurations, or URLs with prefill information")
    schedule.add_argument("--url", nargs="+", default=[], help="Target URLs when not using generated configurations")
    schedule.add_argument("--inspect-only", action="store_true", help="Read the page without filling or submitting")
    schedule.add_argument("--config", nargs="+", default=[], help="One or more configuration files or base prefill files")
    schedule.add_argument("--at", nargs="+", default=[],
                          help="Start times as YYYY-MM-DD HH:MM[:SS] (24-hour) or 'now'; one value can apply to all")
    schedule.add_argument("--allow-repeat-once", action="store_true",
                          help="允许单个已授权表单尝试提交一次，可重新指定时间，历史回执不明也可运行")
    account = sub.add_parser("account", help="Login or logout an account for a platform")
    account.add_argument("action", choices=("login", "logout"))
    account.add_argument("--platform", required=True, choices=("tencent", "wps", "jielong"))
    account.add_argument("--account", required=True)
    account.add_argument("--url", help="Optional explicit page used to verify login")
    register = sub.add_parser("register-inspect", help="Register one exact read-only test URL")
    register.add_argument("--platform", required=True, help="Separate platform alias for this inspect-only URL")
    register.add_argument("--url", required=True, help="Exact HTTPS test URL without query or fragment")
    register.add_argument("--landing", action="append", default=[], help="Exact approved HTTPS landing URL; repeatable")
    register.add_argument("--replace", action="store_true", help="Replace a different URL already registered to the alias")
    register.add_argument("--config-out", help="Write the generated inspect configuration to this JSON path")
    register.add_argument("--account", help="Generated configuration account alias")
    register.add_argument("--session", choices=("ephemeral", "dpapi_cookies"), default="ephemeral")
    register.add_argument("--adapter", help="module:Class adapter; inferred for known platform hosts")
    register.add_argument("--replace-config", action="store_true", help="Replace an existing generated configuration file")
    signature = sub.add_parser('signature-test', help='Write and verify a synthetic signature only; never submit a form')
    signature.add_argument('--config', required=True)
    signature.add_argument('--task', required=True)
    signature.add_argument('--attach-port', type=int, help='Reuse an open DrissionPage browser on localhost')
    for name in ("validate", "run", "status", "cancel", "reconcile"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--config", required=True, help="Trusted local JSON configuration")
        if name == "run":
            cmd.add_argument("--task", action="append", help="Only these task ids")
            cmd.add_argument("--account", help="Override account alias for selected tasks")
            cmd.add_argument("--inspect", action="store_true", help="Force read-only mode for every selected task")
        if name in ("status", "cancel"):
            cmd.add_argument("--run", help="Run id", required=name == "cancel")
        if name == "cancel":
            cmd.add_argument("--task", help="One task; omit to cancel all tasks in the run")
        if name == "reconcile":
            target = cmd.add_mutually_exclusive_group(required=True)
            target.add_argument("--task")
            target.add_argument("--url", help="Exact URL used with schedule --url and the same base configuration")
            cmd.add_argument("--outcome", choices=("success", "not_submitted"), required=True)
            cmd.add_argument("--verified-manually", action="store_true", required=True,
                             help="Confirm that you checked the actual platform record")
    return p


def doctor():
    from importlib.metadata import version, PackageNotFoundError
    print(json.dumps({"python": sys.executable, "version": sys.version.split()[0], "os": os.name,
                      "venv": sys.prefix != sys.base_prefix, "cwd": str(Path.cwd())}, ensure_ascii=False))
    for name in ("DrissionPage", "tzdata", "form-automation"):
        try:
            print(f"{name}: {version(name)}")
        except PackageNotFoundError:
            print(f"{name}: unavailable")
    return 0


def inspect_adapter(url):
    host = (urlsplit(url).hostname or "").lower()
    if host in ("www.wjx.top", "www.wjx.cn", "v.wjx.cn"):
        return "form_automation.adapters.wjx:WjxAdapter"
    if host == "docs.qq.com":
        return "form_automation.adapters.tencent:TencentAdapter"
    if host == "f.wps.cn":
        return "form_automation.adapters.wps:WPSAdapter"
    if host == "jielong.com" or host.endswith(".jielong.com"):
        return "form_automation.adapters.jielong:JielongAdapter"
    return None


def write_inspect_config(path, config, replace=False):
    path = Path(path).resolve()
    if path.exists() and not replace:
        raise ConfigError("Configuration output already exists; pass --replace-config to replace it")
    if not path.parent.is_dir():
        raise ConfigError("Configuration output directory does not exist")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    return path


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "doctor":
        return doctor()
    try:
        if args.command == "template":
            from .operations import extract_template
            lengths = {len(args.url), len(args.at), len(args.base_config), len(args.out)}
            if len(lengths) != 1 or not 1 <= len(args.url) <= 2:
                raise ConfigError("template requires one value for each --url/--at/--base-config/--out and supports one or two URLs")
            failed = 0
            for index, (url, at, base, out) in enumerate(zip(args.url, args.at, args.base_config, args.out), 1):
                print(f"处理链接 {index}/{len(args.url)}", flush=True)
                print(f"链接：{url}", flush=True)
                try:
                    output = Path(out).resolve()
                    if output.exists() and not args.replace_output:
                        raise ConfigError("Configuration output exists; pass --replace-output to replace it")
                    result = extract_template(base, url, at, output)
                    print(f"配置文件：{result['config_path']}", flush=True)
                    print("预览填写结果：", flush=True)
                    if not result["preview"]:
                        print("  无", flush=True)
                    for item in result["preview"]:
                        value = item["value"] if not isinstance(item["value"], list) else "、".join(map(str, item["value"]))
                        print(f"  {item['field']} → {value}（{'必填' if item['required'] else '选填'}，题名{item['field_match']}，答案 {item['strategy']}）", flush=True)
                    print("未匹配必填项：", flush=True)
                    if not result["needs_input"]:
                        print("  无", flush=True)
                    for item in result["needs_input"]:
                        print(f"  {item['field']}，题型：{item['kind']}，原因：{item['match']}", flush=True)
                    print("未匹配选填项：", flush=True)
                    if not result["unmatched_optional"]:
                        print("  无", flush=True)
                    for item in result["unmatched_optional"]:
                        print(f"  {item['field']}，题型：{item['kind']}，原因：{item['match']}", flush=True)
                    print(f"耗时：{result['elapsed']:.3f} 秒", flush=True)
                except (ConfigError, SafetyError, OSError, ValueError, ImportError) as exc:
                    failed += 1
                    print(f"处理失败：{exc}", flush=True)
                if index < len(args.url):
                    print("\n----------------------------------------\n", flush=True)
            return 0 if failed == 0 else 2
        if args.command == "review":
            from .sessions import _dpapi
            identifier(args.run_id, "run_id")
            directory = load("config/prefill.json").path("artifacts_dir") / args.run_id
            files = list(directory.glob("*/review.dpapi"))
            if not files:
                print("没有复盘记录")
            for path in files:
                print(path.parent.name, _dpapi(path.read_bytes(), False).decode())
            return 0
        if args.command == "schedule":
            from .operations import format_schedule_output, schedule_configs
            run_id, combined, results = schedule_configs(
                args.config, args.url, args.config if args.url else [], args.at,
                allow_repeat_once=args.allow_repeat_once,
                inspect_only=args.inspect_only,
            )
            format_schedule_output(run_id, combined, results)
            return 0 if all(result.status in (ResultState.SUCCESS, ResultState.FILLED, ResultState.INSPECTED) for result in results) else 2
        if args.command == "account":
            from .operations import account_login, account_logout
            if args.action == "login":
                result = account_login(args.platform, args.account, args.url)
                print(f"登录成功\n平台：{result['platform']}\n账号：{result['account']}\n检查页：{result['url']}\n耗时：{result['elapsed']:.3f} 秒", flush=True)
            else:
                result = account_logout(args.platform, args.account)
                removed = "已清除" if result["session_removed"] else "原本没有加密登录态"
                print(f"退出完成\n平台：{result['platform']}\n账号：{result['account']}\n登录态：{removed}", flush=True)
            return 0
        if args.command == "register-inspect":
            config_path = Path(args.config_out).resolve() if args.config_out else None
            if config_path and config_path.exists() and not args.replace_config:
                raise ConfigError("Configuration output already exists; pass --replace-config to replace it")
            adapter = args.adapter or inspect_adapter(args.url)
            if not adapter:
                raise ConfigError("Cannot infer adapter for this host; pass --adapter module:Class")
            result = register_inspect(args.platform, args.url, args.landing, args.replace)
            account = args.account or f"inspect-{args.platform[:55]}"
            if config_path:
                project_root = Path(__file__).resolve().parents[2]
                runtime = os.path.relpath(project_root / ".runtime", config_path.parent)
                artifacts = os.path.relpath(project_root / "artifacts", config_path.parent)
            else:
                runtime, artifacts = "../.runtime", "../artifacts"
            config = inspect_template(args.platform, result["url"], account, adapter, runtime, artifacts, args.session)
            if config_path:
                result["config_path"] = str(write_inspect_config(config_path, config, args.replace_config))
            result["config"] = config
            print(json.dumps(result, ensure_ascii=False))
            return 0
        settings = load(args.config)
        for task in settings.tasks:
            if not direct_authorized(task):
                classification(task["platform"], task["url"])
        if args.command == "validate":
            print(json.dumps({"valid": True, "tasks": len(settings.tasks), "note": "Configuration only; authorization statements and page selectors are not independently verified"}, ensure_ascii=False))
            return 0
        if args.command == 'signature-test':
            from .signature_test import run_signature_test
            result = run_signature_test(settings, args.task, args.attach_port)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result['signature_saved'] else 2
        from .state import StateStore
        if args.command == "run":
            if args.task:
                unknown = set(args.task) - {t["id"] for t in settings.tasks}
                if unknown:
                    raise ConfigError("Unknown task id")
                settings.data["tasks"] = [t for t in settings.tasks if t["id"] in args.task]
            if args.account:
                if args.account not in settings.data["accounts"]:
                    raise ConfigError("Unknown account alias")
                for task in settings.tasks:
                    task["account"] = args.account
            if args.inspect:
                for task in settings.tasks:
                    task["mode"] = "inspect"
            from .configuration import validate
            validate(settings.data)
            from .runner import run
            _, results = run(settings)
            return 0 if all(r.status in (ResultState.INSPECTED, ResultState.FILLED, ResultState.SUCCESS) for r in results) else 2
        store = StateStore(settings.path("runtime_dir"))
        if args.command == "status":
            print(json.dumps(store.list(args.run), ensure_ascii=False, indent=2))
        elif args.command == "cancel":
            identifier(args.run, "run id")
            identifier(args.task or "all", "task id")
            directory = settings.path("runtime_dir") / "cancel" / args.run
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{args.task or 'all'}.cancel").touch()
            print("Cancellation requested")
        elif args.command == "reconcile":
            if args.url:
                from .operations import build_url_schedule
                tasks = build_url_schedule([args.url], [args.config], ["now"]).tasks
            else:
                tasks = [t for t in settings.tasks if t["id"] == args.task]
            if not tasks:
                raise ConfigError("Unknown task id")
            from .sessions import AccountLease, AccountBusy
            try:
                with AccountLease(settings.path("runtime_dir"), tasks[0]["account"]):
                    store.reconcile(receipt_key(tasks[0]), args.outcome)
            except AccountBusy as exc:
                raise SafetyError("Wait for the account's current task to finish before reconciliation") from exc
            print("Submission record reconciled after your manual verification")
        return 0
    except (ConfigError, SafetyError) as exc:
        print(f"Configuration/safety error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, ImportError) as exc:
        print(f"Cannot complete operation ({type(exc).__name__}); check configuration and environment", file=sys.stderr)
        return 2
