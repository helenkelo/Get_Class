"""Spawn each task separately so an exited worker cannot break other tasks."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
import multiprocessing
from multiprocessing.connection import wait
import time
import uuid
from .contracts import TaskResult, ResultState
from .flow import execute_task
from .scheduling import ready_time
from .state import StateStore
from .safety import receipt_key
from .timing import milestone_lines


def _worker(connection, settings, task, run_id, started, browser_factory, quiet):
    try:
        result = execute_task(settings, task, run_id, started, browser_factory, quiet)
        connection.send(asdict(result))
    except BaseException as exc:
        connection.send(asdict(TaskResult(task["id"], ResultState.FAILED, f"Worker failed ({type(exc).__name__})")))
    finally:
        connection.close()


def _terminate_owned_worker(process):
    # A timed-out worker may own a form waiting for human confirmation.
    # Only stop Python. Never terminate the user's browser or its children.
    if process.is_alive():
        process.terminate()
    process.join(timeout=3)


def run(settings, browser_factory=None, quiet=False) -> tuple[str, list[TaskResult]]:
    run_id = uuid.uuid4().hex
    started = datetime.now(timezone.utc)
    runtime, artifacts = settings.path("runtime_dir"), settings.path("artifacts_dir")
    store = StateStore(runtime)
    if not quiet:
        print(json.dumps({"run": run_id, "message": "Use status/cancel with this run id"}), flush=True)
    pending = list(settings.tasks)
    ready = {task["id"]: ready_time(task["schedule"], started) for task in pending}
    for task in pending: store.set(run_id, task["id"], "queued")
    active, accounts, results = {}, set(), []
    context = multiprocessing.get_context("spawn")
    try:
        while pending or active:
            try:
                cancel_dir = runtime / "cancel" / run_id
                for task in list(pending):
                    cancelled = (cancel_dir / "all.cancel").exists() or (cancel_dir / f"{task['id']}.cancel").exists()
                    if cancelled:
                        pending.remove(task)
                        result = TaskResult(task["id"], ResultState.CANCELLED, "Cancelled before dispatch")
                        store.set(run_id, task["id"], result.status)
                        results.append(result)
                    elif len(active) < settings.data["max_workers"] and task["account"] not in accounts and datetime.now(timezone.utc) >= ready[task["id"]]:
                        receiver, sender = context.Pipe(duplex=False)
                        process = context.Process(target=_worker, args=(sender, settings, task, run_id, started.isoformat(), browser_factory, quiet))
                        try:
                            process.start()
                        except Exception as exc:
                            receiver.close(); sender.close(); pending.remove(task)
                            result = TaskResult(task["id"], ResultState.FAILED, f"Could not start worker ({type(exc).__name__})")
                            results.append(result); store.set(run_id, task["id"], result.status)
                            continue
                        sender.close()
                        pending.remove(task); accounts.add(task["account"])
                        active[task["id"]] = (process, receiver, task, time.monotonic())
                for task_id, (process, receiver, task, began) in list(active.items()):
                    result = None
                    try:
                        has_result = receiver.poll()
                    except OSError:
                        has_result = False
                    if has_result:
                        try: result = TaskResult(**receiver.recv())
                        except (EOFError, OSError):
                            result = TaskResult(task_id, ResultState.FAILED, "Worker exited without a result; inspect durable submission record")
                    elif not process.is_alive():
                        result = TaskResult(task_id, ResultState.FAILED, "Worker exited unexpectedly; other tasks continue")
                    elif time.monotonic()-began > task["timeout_seconds"] + settings.data["browser"]["load_timeout_seconds"] + 15:
                        _terminate_owned_worker(process)
                        result = TaskResult(task_id, ResultState.TIMEOUT, "Unresponsive worker stopped; verify any persisted submission intent manually")
                    if result:
                        if result.status in (ResultState.FAILED, ResultState.TIMEOUT) and store.submission_status(receipt_key(task)) in ("pending", "unknown"):
                            result.status = ResultState.UNKNOWN
                            result.reason = "Worker ended with pending/unknown submission; verify the platform record manually"
                        process.join(timeout=1)
                        if process.is_alive(): _terminate_owned_worker(process)
                        receiver.close(); process.close()
                        del active[task_id]; accounts.remove(task["account"])
                        results.append(result); store.set(run_id, task_id, result.status, asdict(result))
                # Wake on a result or the next eligible start. Keep the cancellation
                # and worker timeout checks at most 100 ms apart while idle.
                delay = .1
                if pending and len(active) < settings.data["max_workers"]:
                    now = datetime.now(timezone.utc)
                    for task in pending:
                        if task["account"] not in accounts:
                            delay = min(delay, (ready[task["id"]] - now).total_seconds())
                if delay > 0 and active:
                    wait([receiver for _, receiver, _, _ in active.values()], timeout=delay)
                elif delay > 0 and pending:
                    time.sleep(delay)
            except KeyboardInterrupt:
                directory = runtime / "cancel" / run_id
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "all.cancel").touch()
                print("Cancellation requested; waiting for safe task checkpoints.", flush=True)
    finally:
        for process, receiver, task, began in active.values():
            _terminate_owned_worker(process)
            receiver.close()
            process.close()
    output = artifacts / run_id
    output.mkdir(parents=True, exist_ok=True)
    summary = {"run": run_id, "results": [asdict(r) for r in results]}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not quiet:
        print(json.dumps({**summary, "summary": str(output / 'summary.json')}, ensure_ascii=False), flush=True)
        names = {"success":"成功", "inspected":"只读检查完成", "filled":"填写完成", "needs_input":"需要人工处理", "blocked":"已停止", "failed":"失败", "submission_unknown":"不确定", "cancelled":"已取消", "timeout":"超时"}
        for result in results:
            times = " | ".join(milestone_lines(result.timing))
            print(f"{result.task_id} | {names.get(result.status, result.status)} | {times}", flush=True)
    return run_id, results
