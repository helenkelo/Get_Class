"""One isolated task. Platform implementation is injected through the registry."""
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import time
from .contracts import PageState, ResultState, TaskResult, NavigationInProgress
from .matching import decide, missing, select_rule, should_fill
from .registry import create_adapter
from .reporting import Reporter
from .safety import (
    SafetyError,
    authorize,
    classification,
    direct_authorized,
    dynamic_landing_allowed,
    landing_allowed,
    receipt_key,
)
from .sessions import AccountLease, AccountBusy, CookieVault
from .state import StateStore
from .scheduling import due_time
from .timing import TimingRecorder


class Cancelled(RuntimeError):
    pass


class TaskTimedOut(RuntimeError):
    pass


class Control:
    def __init__(self, root: Path, run_id: str, task: dict):
        self.cancel_paths = (root / "cancel" / run_id / f"{task['id']}.cancel", root / "cancel" / run_id / "all.cancel")
        self.deadline = time.monotonic() + task["timeout_seconds"]

    def check(self):
        if any(p.exists() for p in self.cancel_paths):
            raise Cancelled()
        if time.monotonic() >= self.deadline:
            raise TaskTimedOut()

    def wait(self, seconds: float):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check()
            time.sleep(min(.2, max(0, end-time.monotonic())))
        self.check()


def _observe_state(adapter):
    # This is a read. A redirect invalidating its document is temporary.
    try:
        return adapter.state()
    except NavigationInProgress:
        return PageState.UNKNOWN


def _submission_block_reason(store: StateStore, task: dict) -> str | None:
    prior = store.submission_status(receipt_key(task))
    if not prior:
        return None
    if prior == "success" and not task["allow_repeat"]:
        return "Prior submission already succeeded; enable allow_repeat only with explicit authorization"
    if prior not in ("success", "rejected") and not task.get("repeat_authorized_after_unknown", False):
        return "Prior submission exists or outcome is uncertain; manual reconciliation required"
    return None


def execute_task(settings, task: dict, run_id: str, started: str, browser_factory=None, quiet=False) -> TaskResult:
    from .browser import DrissionBrowser
    runtime, artifacts = settings.path("runtime_dir"), settings.path("artifacts_dir")
    reporter = Reporter(artifacts, task, run_id, quiet=quiet)
    state_store = StateStore(runtime)
    control = Control(runtime, run_id, task)
    account = settings.data["accounts"][task["account"]]
    timing = TimingRecorder(wall=lambda: datetime.now(ZoneInfo(task["schedule"]["timezone"])).isoformat())
    browser = None
    lease = None
    submission_started = False
    result = TaskResult(task["id"], ResultState.FAILED, "Task did not complete")
    try:
        if not direct_authorized(task):
            classification(task["platform"], task["url"])
        if task["mode"] == "submit":
            authorize(task, account, submit=True)
        lease = AccountLease(runtime, task["account"])
        lease.__enter__()
        control.check()
        state_store.set(run_id, task["id"], "starting")
        reporter.event("starting")
        browser = browser_factory(runtime) if browser_factory else DrissionBrowser(settings.data["browser"], runtime)
        reporter.event("session_created", browser_instance=browser.session_id, worker_pid=__import__('os').getpid())
        adapter = create_adapter(settings.data["platforms"][task["platform"]], browser,
                                 {
                                     **task.get("profile", {}),
                                     "availability": task["availability"],
                                     "success": task.get("success"),
                                     "rejection": task.get("rejection"),
                                     "direct_authorization_url": task["url"] if direct_authorized(task) else None,
                                 })
        vault = CookieVault(runtime, task["account"], task["platform"])
        persisted = account.get("session") == "dpapi_cookies"
        if persisted:
            saved = vault.load()
            if saved:
                browser.restore_cookies(saved)
                reporter.event("session_restored")
        for attempt in range(task["retry"]["preparation_attempts"]):
            try:
                control.check()
                authorize(task, account)
                adapter.open(task["url"])
                break
            except (Cancelled, TaskTimedOut, SafetyError):
                raise
            except Exception:
                if attempt + 1 == task["retry"]["preparation_attempts"]:
                    raise
                delay = min(3600, task["retry"]["backoff_seconds"] * 2**attempt)
                reporter.event("preparation_retry", level="WARNING", attempt=attempt+1, delay_seconds=delay)
                control.wait(delay)
        prior_reason = _submission_block_reason(state_store, task) if task["mode"] == "submit" else None
        if prior_reason:
            reporter.event("submission_blocked", level="WARNING", reason=prior_reason)
            raise SafetyError(prior_reason)
        page_state = _observe_state(adapter)
        ready_end = time.monotonic() + settings.data["browser"].get("ready_timeout_seconds", 10)
        session_probe = getattr(adapter, "session_ready", None)
        enter = getattr(adapter, "enter_if_needed", None)
        if callable(session_probe) and callable(enter):
            while time.monotonic() < ready_end:
                if session_probe():
                    authorize(task, account, browser.url)
                    enter()
                    page_state = _observe_state(adapter)
                    break
                if page_state in (PageState.LOGIN, PageState.BLOCKED, PageState.MANUAL):
                    break
                control.wait(.25)
                page_state = _observe_state(adapter)
        else:
            while page_state == PageState.UNKNOWN and time.monotonic() < ready_end:
                control.wait(.25)
                page_state = _observe_state(adapter)
        login_end = time.monotonic() + task["login_timeout_seconds"]
        if page_state == PageState.LOGIN:
            reporter.event("manual_login", level="WARNING", action="Scan/login in this task browser; no credentials are requested by the tool")
            state_store.set(run_id, task["id"], "waiting_login")
            if task["login_timeout_seconds"] > 0:
                try:
                    page_state = adapter.login()
                except NavigationInProgress:
                    page_state = PageState.UNKNOWN
        # Login redirects can briefly show another document. Wait for the
        # exact approved form route before inspection or any field action.
        landing_ok = (
            (lambda actual: dynamic_landing_allowed(task["url"], actual))
            if direct_authorized(task)
            else (lambda actual: landing_allowed(task["url"], actual))
        )

        def observe_login(state):
            if state in (PageState.BLOCKED, PageState.MANUAL) or landing_ok(browser.url):
                return state
            if state not in (PageState.LOGIN, PageState.UNKNOWN) and getattr(adapter, "login_returned", lambda _: False)(task["url"]):
                adapter.open(task["url"])
                return PageState.UNKNOWN
            return state if state in (PageState.LOGIN, PageState.UNKNOWN) else PageState.UNKNOWN

        page_state = observe_login(page_state)
        while page_state in (PageState.LOGIN, PageState.UNKNOWN) and time.monotonic() < login_end:
            control.wait(.25)
            page_state = observe_login(_observe_state(adapter))
        if page_state == PageState.UNKNOWN and not landing_ok(browser.url):
            raise SafetyError("Actual URL is outside the exact approved landing URLs")
        if page_state in (PageState.LOGIN, PageState.UNKNOWN):
            result = TaskResult(task["id"], ResultState.NEEDS_INPUT, "Manual login is required before inspection or filling", page_state)
        elif page_state in (PageState.BLOCKED, PageState.MANUAL):
            reason = (getattr(adapter, "manual_reason", None) if page_state == PageState.MANUAL else None)
            result = TaskResult(task["id"], ResultState.BLOCKED, reason or "Security challenge or mini-program/manual-only fields; automatic operation stopped", page_state)
        else:
            if persisted:
                authorize(task, account, browser.url)
                cookies = browser.cookies()
                if cookies:
                    vault.save(cookies)
                    reporter.event("session_saved")
            if task["mode"] == "inspect":
                can_parse = landing_ok(browser.url)
                parse_end = time.monotonic() + settings.data["browser"].get("ready_timeout_seconds", 10)
                form = adapter.fields() if can_parse else None
                while can_parse and not form.fields and time.monotonic() < parse_end:
                    control.wait(.25)
                    if not landing_ok(browser.url):
                        break
                    form = adapter.fields()
                reporter.event("inspection", page_state=page_state, fields=[{"name": f.label, "kind": f.kind, "required": f.required, "editable": f.editable, "choices": len(f.choices)} for f in form.fields] if form else [])
                result = TaskResult(task["id"], ResultState.INSPECTED, "Read-only inspection after login; no input or submission", page_state, len(form.fields) if form else 0)
            elif adapter.outcome() == "success":
                result = TaskResult(
                    task["id"],
                    ResultState.SUCCESS,
                    "The approved test form already shows a confirmed submission",
                    page_state,
                )
            else:
                result, submission_started = _form_flow(adapter, browser, task, account, started, reporter, state_store, control, run_id, timing)
        if settings.data["screenshots"] and task["automation_authorized"] and account["authorized"]:
            try:
                path = adapter.screenshot(str(reporter.directory / "redacted.png"))
                result.evidence.append(path)
            except Exception as exc:
                reporter.event("screenshot_failed", level="WARNING", error_type=type(exc).__name__)
    except Cancelled:
        result = TaskResult(task["id"], ResultState.UNKNOWN if submission_started else ResultState.CANCELLED, "Cancelled" if not submission_started else "Cancelled after submit began; outcome unknown")
    except TaskTimedOut:
        result = TaskResult(task["id"], ResultState.UNKNOWN if submission_started else ResultState.TIMEOUT, "Task timeout")
    except (SafetyError, AccountBusy) as exc:
        result = TaskResult(task["id"], ResultState.BLOCKED, str(exc))
    except Exception as exc:
        # Raw exception strings can contain credentials/URLs/HTML. Only record the type.
        result = TaskResult(task["id"], ResultState.UNKNOWN if submission_started else ResultState.FAILED, f"Operation failed ({type(exc).__name__}); inspect task evidence")
    finally:
        unsubmitted_submit_task = task["mode"] == "submit" and not submission_started
        hold_manual = (
            browser is not None
            and direct_authorized(task)
            and (
                unsubmitted_submit_task
                or result.status in (
                    ResultState.NEEDS_INPUT, ResultState.BLOCKED, ResultState.FAILED,
                    ResultState.TIMEOUT, ResultState.UNKNOWN, ResultState.FILLED,
                )
            )
        )
        if hold_manual:
            hold = runtime / "hold" / run_id / f"{task['id']}.hold"
            hold.parent.mkdir(parents=True, exist_ok=True)
            hold.write_text(f"{result.status}\n{result.reason}\n", encoding="utf-8")
            timing.mark("manual_hold_started")
            try:
                while hold.exists():
                    time.sleep(.2)
            finally:
                timing.mark("manual_hold_finished")
                if hold.exists():
                    hold.unlink()
        if browser:
            try:
                browser.close()
            except Exception as exc:
                reporter.event("cleanup_failed", level="WARNING", error_type=type(exc).__name__)
        if lease and lease.handle:
            lease.__exit__(None, None, None)
        timing.mark("task_finished")
        result.timing = timing.report()
        state_store.set(run_id, task["id"], result.status, asdict(result))
        reporter.result(asdict(result))
        reporter.event("completed", status=result.status, reason=result.reason)
    return result


def _form_flow(adapter, browser, task, account, started, reporter, store, control, run_id, timing, attempt=1):
    run_started = datetime.fromisoformat(started)
    due = due_time(task["schedule"], run_started)
    refresh_count = 0
    next_refresh = time.monotonic() + task["refresh"].get("interval_seconds", 10)
    prefilling_done = False
    while datetime.now(timezone.utc) < due:
        control.check()
        authorize(task, account, browser.url)
        page_state = adapter.state()
        if page_state in (PageState.BLOCKED, PageState.MANUAL, PageState.LOGIN, PageState.CLOSED):
            return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Page requires manual attention before scheduled time", page_state), False
        if task["availability"] == "not_started_visible" and not prefilling_done:
            form = adapter.fields()
            for decision in [decide(f, task.get("fields", [])) for f in form.fields]:
                if decision.matched:
                    timing.mark("fill_started")
                    adapter.fill(decision)
            reporter.event("prefilled", fields=len(form.fields))
            prefilling_done = True
        if task["refresh"]["enabled"] and time.monotonic() >= next_refresh and refresh_count < task["refresh"]["max_refreshes"]:
            authorize(task, account, browser.url)
            browser.refresh()
            refresh_count += 1
            next_refresh = time.monotonic() + task["refresh"]["interval_seconds"]
            prefilling_done = False
            reporter.event("refreshed", count=refresh_count, phase="before_due")
        store.set(run_id, task["id"], "waiting_schedule")
        control.wait(min(.5, max(0, (due-datetime.now(timezone.utc)).total_seconds())))
    reporter.event("schedule_due", due_at=due.isoformat(), overdue_at_run_start=due < run_started)
    control.check()
    authorize(task, account, browser.url)
    # User-configured availability controls scheduling; real login/safety/read-only checks remain mandatory.
    if hasattr(adapter, "profile"):
        adapter.profile["availability"] = "open"
    page_state = adapter.state()
    while page_state in (PageState.NOT_STARTED_VISIBLE, PageState.NOT_STARTED_HIDDEN) and task["refresh"]["enabled"] and refresh_count < task["refresh"]["max_refreshes"]:
        control.wait(task["refresh"]["interval_seconds"])
        authorize(task, account, browser.url)
        browser.refresh()
        refresh_count += 1
        page_state = adapter.state()
        reporter.event("refreshed", count=refresh_count, phase="after_due")
    if page_state != PageState.OPEN:
        return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Page is not an editable open form", page_state), False
    authorize(task, account, browser.url)
    form = adapter.prepare_fields() if hasattr(adapter, "prepare_fields") else adapter.fields()
    if not form.complete or not form.fields:
        return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Form schema incomplete; configure/repair platform field selectors", page_state, len(form.fields)), False
    decisions = [decide(f, task.get("fields", [])) for f in form.fields]
    def check_field_scope():
        control.check()
        authorize(task, account, browser.url)

    def check_before_field():
        check_field_scope()
        deadline = time.monotonic() + 1
        state = adapter.state()
        while state != PageState.OPEN and time.monotonic() < deadline:
            control.wait(.1)
            state = adapter.state()
        if state != PageState.OPEN:
            raise SafetyError("Page state changed before filling")

    synthetic = []
    special = getattr(adapter, "fill_test_special", None)
    direct_signature = (direct_authorized(task)
                        and getattr(adapter, "profile", {}).get("direct_test_signature") is True)
    test_authorized = task["test_data"] and (
        not direct_authorized(task)
        and classification(task["platform"], task["url"]) == "submit_test"
        or direct_signature
    )
    for decision in decisions:
        check_before_field()
        if decision.matched and decision.strategy != "manual":
            timing.mark("fill_started")
            reporter.event("field_fill_started", field=decision.field.label, kind=decision.field.kind)
            try:
                adapter.fill(decision)
            except Exception as exc:
                reporter.event(
                    "field_fill_failed", level="WARNING",
                    field=decision.field.label, kind=decision.field.kind,
                    error_type=type(exc).__name__,
                )
                raise
        elif (special and test_authorized
              and getattr(adapter, "profile", {}).get("synthetic_special_fields")
              and decision.field.kind in ("file", "signature")
              and (not direct_authorized(task) or decision.field.kind == "signature")):
            rule = select_rule(decision.field, task.get("fields", []))
            if not rule or rule["kind"] != decision.field.kind or not should_fill(decision.field, rule):
                continue
            timing.mark("fill_started")
            handwriting = decision.field.kind == 'signature' and adapter.profile.get('test_handwriting') is True
            # Signature editors are expected overlays; the adapter guards the specific editor after opening it.
            guard = check_field_scope if handwriting else check_before_field
            reporter.event("special_fill_started", field=decision.field.label, kind=decision.field.kind)
            try:
                completed = special(decision.field, guard, test_authorized=True)
                if completed and handwriting:
                    decision.strategy = "manual"
                    decision.reason = "Synthetic test signature verified by the adapter"
                    reporter.event("synthetic_special_completed", kind=decision.field.kind)
                elif completed:
                    synthetic.append(decision)
                elif handwriting:
                    raise SafetyError('Configured test handwriting was not completed')
            except Exception as exc:
                reporter.event(
                    "special_fill_failed", level="WARNING",
                    field=decision.field.label, kind=decision.field.kind,
                    error_type=type(exc).__name__,
                )
                raise
    upload_end = time.monotonic() + 20
    while synthetic and time.monotonic() < upload_end:
        check_before_field()
        completed = {field.key: field for field in adapter.fields().fields if field.populated}
        for decision in synthetic[:]:
            if decision.field.key in completed:
                decision.field = completed[decision.field.key]
                decision.strategy = "manual"
                decision.reason = "Synthetic test upload verified on the form"
                reporter.event("synthetic_special_completed", kind=decision.field.kind)
                synthetic.remove(decision)
        if synthetic:
            control.wait(.25)
    if getattr(adapter, 'profile', {}).get('test_handwriting') is True and any(d.field.kind == 'signature' for d in synthetic):
        raise SafetyError('Configured test handwriting failed final readback')
    problems = missing(form.fields, decisions, task.get("fields", []))
    for problem in problems:
        reporter.event("missing_required", level="WARNING", **problem)
    manual_end = time.monotonic() + task.get("manual_timeout_seconds", 0)
    if problems and task.get("manual_timeout_seconds", 0):
        timing.mark("fill_started")
        reporter.event("manual_fill", level="WARNING", action="Complete missing fields in this task browser; automatic checks resume within the configured window")
        store.set(run_id, task["id"], "waiting_input")
    while problems and time.monotonic() < manual_end:
        control.wait(.5)
        if adapter.state() != PageState.OPEN:
            raise SafetyError("Page state changed during manual completion")
        authorize(task, account, browser.url)
        fresh = adapter.fields()
        if not fresh.complete or [(f.key,f.label,f.kind,f.required) for f in fresh.fields] != [(f.key,f.label,f.kind,f.required) for f in form.fields]:
            return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Form schema changed during handoff", page_state, len(fresh.fields)), False
        for decision, field in zip(decisions, fresh.fields):
            if not decision.matched and field.populated:
                decision.field = field
                decision.strategy = "manual"
                decision.reason = "User completed the visible field"
        problems = missing(fresh.fields, decisions, task.get("fields", []))
    if problems:
        return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Required or unknown fields need user input; no submission", page_state, len(form.fields)), False
    def verify_stable(timeout=1.2):
        deadline = time.monotonic() + timeout
        while True:
            issues = adapter.verify(decisions)
            if not issues or time.monotonic() >= deadline:
                return issues
            control.wait(.2)

    def verify_with_repair(timeout=1.2):
        issues = verify_stable(timeout)
        if issues and callable(getattr(adapter, "repair_verify", None)):
            retry = [decision for decision in decisions if decision.field.label in issues]
            if adapter.repair_verify(retry):
                issues = verify_stable(timeout=.5)
        return issues

    if task["mode"] == "fill":
        issues = verify_with_repair()
        if issues:
            reporter.event("verification_failed", level="WARNING", fields=issues)
            return TaskResult(
                task["id"],
                ResultState.NEEDS_INPUT,
                "Filled values failed readback or native validation: " + ", ".join(issues),
                page_state,
                len(form.fields),
            ), False
        return TaskResult(task["id"], ResultState.FILLED, "Filled and verified; submission disabled by task mode", page_state, len(form.fields)), False
    control.check()
    authorize(task, account, browser.url, submit=True)
    if adapter.state() != PageState.OPEN:
        raise SafetyError("Page changed before submission")
    fresh = adapter.fields()
    fingerprint = lambda f: (f.key, f.label, f.kind, f.required)
    if not fresh.complete or list(map(fingerprint, fresh.fields)) != list(map(fingerprint, form.fields)):
        return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Form schema changed before submission", page_state, len(fresh.fields)), False
    issues = verify_with_repair()
    if issues:
        reporter.event("verification_failed", level="WARNING", phase="before_submit", fields=issues)
        return TaskResult(
            task["id"],
            ResultState.NEEDS_INPUT,
            "Final answer readback changed before submission: " + ", ".join(issues),
            page_state,
            len(form.fields),
        ), False
    if not getattr(adapter, "profile", {}).get("submit_selector"):
        return TaskResult(task["id"], ResultState.NEEDS_INPUT, "Verified submit_selector required in platform/task profile", page_state, len(form.fields)), False
    if adapter.outcome() != "unknown":
        raise SafetyError("A result signal was already visible before submit; repair result rule")
    key = receipt_key(task)
    store.claim_submission(
        key,
        task["allow_repeat"],
        repeat_after_unknown=task.get("repeat_authorized_after_unknown", False),
    )
    # Persisted BEFORE any click; interruptions and exceptions cannot silently replay it.
    try:
        reporter.event("submitting")
        timing.mark("submit_started")
        adapter.submit()
        timing.mark("submit_clicked")
        deadline = time.monotonic() + max((task.get("success") or {}).get("timeout_seconds", 1), (task.get("rejection") or {}).get("timeout_seconds", 1))
        outcome = adapter.outcome()
        while outcome == "unknown" and time.monotonic() < deadline:
            control.wait(.25)
            outcome = adapter.outcome()
        timing.mark("submit_finished")
        if outcome == "rejected" and (task.get("rejection") or {}).get("confirms_not_submitted") is not True:
            outcome = "unknown"
        store.submission_outcome(key, outcome)
        if outcome == "rejected":
            if attempt < task.get("submit_attempts", 1):
                reporter.event("confirmed_rejection_retry", level="WARNING", attempt=attempt)
                control.wait(min(3600, task["retry"]["backoff_seconds"] * 2**(attempt-1)))
                authorize(task, account, browser.url, submit=True)
                adapter.open(task["url"])
                return _form_flow(adapter, browser, task, account, started, reporter, store, control, run_id, timing, attempt+1)
            return TaskResult(task["id"], ResultState.FAILED, "Configured rejection signal confirms no submission was accepted", page_state, len(form.fields)), True
        status = ResultState.SUCCESS if outcome == "success" else ResultState.UNKNOWN
        return TaskResult(task["id"], status, "Confirmed by configured success signal" if outcome == "success" else "不确定：缺少成功证据或未出现成功信号，需人工核实，禁止自动重提", page_state, len(form.fields)), True
    except BaseException as exc:
        detail = str(exc) if isinstance(exc, SafetyError) else None
        reporter.event("submission_exception", level="WARNING", error_type=type(exc).__name__, detail=detail)
        timing.mark("submit_finished")
        store.submission_outcome(key, "unknown")
        # Return unknown even on cancellation/timeout; never let the outer retry path resubmit.
        reason = f"Submission interrupted ({type(exc).__name__}) after intent persisted; verify manually"
        if detail:
            reason = f"{detail}；提交结果不确定，需人工核实"
        return TaskResult(task["id"], ResultState.UNKNOWN,
                          reason,
                          page_state, len(form.fields)), True
