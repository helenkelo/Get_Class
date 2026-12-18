"""Exercise one authorized blank signature field without submitting the form."""
import time

from .browser import DrissionBrowser
from .contracts import PageState, NavigationInProgress
from .registry import create_adapter
from .safety import SafetyError, authorize
from .sessions import AccountBusy, AccountLease, CookieVault


def _wait_for_open(adapter, timeout, settle_seconds=1.0, clock=time.monotonic, pause=time.sleep):
    """Require a stable open form so delayed draft/security dialogs are not missed."""
    deadline = clock() + timeout
    opened_at = None
    while True:
        try:
            state = adapter.state()
        except NavigationInProgress:
            state = PageState.UNKNOWN
        now = clock()
        if state == PageState.OPEN:
            if opened_at is None:
                opened_at = now
            elif now - opened_at >= settle_seconds:
                reason = getattr(adapter, "manual_reason", None)
                if reason:
                    raise SafetyError(reason)
                return
        else:
            opened_at = None
            if state != PageState.UNKNOWN:
                raise SafetyError(
                    getattr(adapter, "manual_reason", None)
                    or f"Signature form not ready: {state}"
                )
        if now >= deadline:
            raise SafetyError("Signature form did not remain ready")
        pause(min(.2, max(0, deadline - now)))


def run_signature_test(settings, task_id, attach_port=None):
    task = next((t for t in settings.tasks if t['id'] == task_id), None)
    if task is None:
        raise SafetyError('Unknown task id')
    if task['mode'] == 'inspect':
        raise SafetyError('A read-only task cannot be used for signature testing')
    if attach_port is not None and not 1024 <= attach_port <= 65535:
        raise SafetyError('Expected a local browser port between 1024 and 65535')
    runtime = settings.path('runtime_dir')
    account = settings.data['accounts'][task['account']]
    authorize(task, account, submit=True)
    platform = task['platform']
    try:
        with AccountLease(runtime, task['account']):
            return _run_test(settings, task, account, platform, runtime, attach_port)
    except AccountBusy as exc:
        raise SafetyError('The test account is busy; finish its current task first') from exc


def _run_test(settings, task, account, platform, runtime, attach_port):
    if platform == 'jielong' and attach_port is None:
        raise SafetyError('Open the authorized Jielong fill dialog in a logged-in DrissionPage browser and use --attach-port')
    browser = (DrissionBrowser.attach_signature_test(attach_port, task['url']) if attach_port is not None
               else DrissionBrowser(settings.data['browser'], runtime))
    try:
        adapter = create_adapter(settings.data['platforms'][platform], browser, task.get('profile', {}))
        verify = getattr(adapter, 'verify_test_handwriting', None)
        if not callable(verify):
            raise SafetyError('Signature testing is not supported by this adapter')
        if attach_port is None:
            if account.get('session') == 'dpapi_cookies':
                browser.restore_cookies(CookieVault(runtime, task['account'], platform).load())
            adapter.open(task['url'])
        _wait_for_open(adapter, settings.data['browser'].get('ready_timeout_seconds', 10))

        def check():
            authorize(task, account, browser.url, submit=True)

        check()
        started = time.monotonic()
        saved = verify(check, test_authorized=True)
        return {'platform': platform, 'signature_saved': saved is True, 'submitted': False,
                'signature_only': True, 'other_fields_filled': False,
                'signature_seconds': round(time.monotonic() - started, 3)}
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(f'Signature test stopped ({type(exc).__name__}); no form submitted') from exc
    finally:
        if attach_port is None:
            browser.handoff()
