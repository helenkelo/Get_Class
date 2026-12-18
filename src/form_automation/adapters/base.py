from pathlib import Path
import time
from urllib.parse import urlsplit
from ..contracts import Choice, Decision, Field, Form, PageState
from ..safety import SafetyError, SUBMIT, dynamic_landing_allowed, landing_allowed


_PARSE_SCRIPT = Path(__file__).with_name("parse.js").read_text(encoding="utf-8")


class DOMAdapter:
    defaults: dict = {}

    def __init__(self, browser, profile: dict):
        self.browser = browser
        self.profile = {**self.defaults, **profile}

    def open(self, url: str):
        self.browser.open(url)

    def login(self) -> PageState:
        selector = self.profile.get("login_selector")
        if selector and self.visible(selector):
            self.browser.click(selector)
        return self.state()

    def visible(self, selector: str) -> bool:
        return bool(self.browser.js("return [...document.querySelectorAll(arguments[0])].some(e=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=='hidden');", selector))

    def state(self) -> PageState:
        if state := self.page_alert_state():
            return state
        form = self.fields()
        return PageState.OPEN if form.complete and form.fields else PageState.UNKNOWN

    def page_alert_state(self) -> PageState | None:
        security_selector = self.profile.get("security_selector", "iframe[src*='captcha'],[data-captcha],.tcaptcha-popup")
        # Check one live document and transfer only the matching state.
        signal = self.browser.js("""
        const [selector, groups] = arguments;
        const text = document.body?.innerText || '';
        if (selector && [...document.querySelectorAll(selector)].some(e =>
            e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'))
            return 'security';
        return groups.find(([name, terms]) => terms.some(term => text.includes(term)))?.[0] || 'clear';
        """, security_selector, [[name, self.profile.get(name + "_text", [])]
                                for name in ("security", "login", "manual", "closed", "not_started")])
        if signal == "security":
            return PageState.BLOCKED
        hosts = self.profile.get("login_hosts", [])
        if signal == "login" or (hosts and urlsplit(self.browser.url).hostname in hosts):
            return PageState.LOGIN
        if signal == "manual":
            return PageState.MANUAL
        if signal == "closed":
            return PageState.CLOSED
        if signal == "not_started":
            return PageState.NOT_STARTED_VISIBLE if self.fields().fields else PageState.NOT_STARTED_HIDDEN
        if signal != "clear":
            raise SafetyError("Page alert check did not return a valid state")
        if self.profile.get("availability") == "not_started_hidden":
            return PageState.NOT_STARTED_HIDDEN
        if self.profile.get("availability") == "not_started_visible":
            return PageState.NOT_STARTED_VISIBLE
        return None

    def guard_signature(self, platform, *, test_authorized):
        if test_authorized is not True:
            raise SafetyError('Handwriting requires an authorized test form and an approved landing')
        direct_url = self.profile.get("direct_authorization_url")
        if direct_url:
            if not dynamic_landing_allowed(direct_url, self.browser.url):
                raise SafetyError('Handwriting stopped: actual URL left the direct task platform domain')
        elif not landing_allowed(SUBMIT[platform], self.browser.url):
            raise SafetyError('Handwriting requires an authorized test form and an approved landing')
        if (state := self.page_alert_state()) is not None:
            raise SafetyError(f'Handwriting stopped: {state}')

    def element_if_unique(self, root, selector):
        matches = [e for e in root.eles(f'css:{selector}', timeout=.15) if e.states.is_displayed]
        return matches[0] if len(matches) == 1 else None

    def verify_signature_saved(self, check, saved, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            check()
            if saved():
                return True
            time.sleep(.05)
        raise SafetyError('Signature save was not confirmed by a visible preview; do not retry automatically')

    def signature_test_field(self):
        fields = [f for f in self.fields().fields if f.kind == 'signature']
        if len(fields) != 1 or fields[0].populated:
            raise SafetyError('Expected one empty signature field; existing content is left unchanged')
        return fields[0]

    def fields(self) -> Form:
        parsed = self.browser.js(_PARSE_SCRIPT, self.profile)
        fields = [Field(**{**v, "choices": [Choice(**c) for c in v.get("choices", [])]}) for v in parsed["fields"]]
        for f in fields:
            completion = self.profile.get("manual_completion_selectors", {}).get(f.label)
            if completion:
                f.populated = self.visible(completion)
        return Form(fields, parsed["complete"], parsed.get("issues", []))

    def prepare_fields(self) -> Form:
        form = self.fields()
        for f in form.fields:
            if f.required is not False and f.kind in ("single", "multi") and not f.choices and f.editable:
                if not self.browser.js("return document.querySelector(arguments[0])?.getAttribute('role')==='combobox';", f.selector):
                    continue
                programmatic = self._open_dropdown_without_scroll(f.selector)
                choices = self._dropdown_choices()
                if not choices and programmatic:
                    self.browser.click(f.selector)
                    choices = self._dropdown_choices()
                f.choices = [Choice(**c) for c in choices]
                self.close_dropdowns()
        return form

    def _open_dropdown_without_scroll(self, selector: str) -> bool:
        return bool(self.browser.js("""
        const input=document.querySelector(arguments[0]);
        const select=input?.closest('.ant-select');
        const target=select?.querySelector('.ant-select-selector')||select;
        if(!target)return false;
        for(const type of ['pointerdown','mousedown','pointerup','mouseup','click']){
          target.dispatchEvent(type.startsWith('pointer')
            ? new PointerEvent(type, {
                bubbles:true, cancelable:true, pointerId:1, pointerType:'mouse',
                isPrimary:true, button:0
              })
            : new MouseEvent(type, {
                bubbles:true, cancelable:true, view:window, button:0
              }));
        }
        return true;
        """, selector))

    def close_dropdowns(self):
        if not self._dropdown_visible():
            return
        for _ in range(2):
            self.browser.js("""
            const e=document.activeElement;
            e?.blur();
            const target=document.querySelector(arguments[0]);
            for (const type of ['mousedown','mouseup','click']) {
              target?.dispatchEvent(new MouseEvent(type, {
                bubbles:true, cancelable:true, view:window
              }));
            }
            """, self.profile.get(
                "dropdown_close_selector",
                ".ant-modal-title, [role=dialog] [role=heading], [role=dialog]",
            ))
            if self._wait_dropdown_closed(.35):
                return
        raise SafetyError("Choice dropdown did not close; it may cover the consent control")

    def _dropdown_visible(self) -> bool:
        selector = self.profile.get("dropdown_selector")
        if selector:
            visible = self.browser.js("""
            return [...document.querySelectorAll(arguments[0])].some(e => {
              const r=e.getBoundingClientRect(), s=getComputedStyle(e);
              return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none';
            });
            """, selector)
        else:
            visible = self.browser.js("""
            return [...document.querySelectorAll(arguments[0])].some(e => {
              const r=e.getBoundingClientRect(), s=getComputedStyle(e);
              return e.getAttribute('aria-disabled')!=='true'
                && r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none';
            });
            """, self.profile.get("option_selector", "[role=option]"))
        return bool(visible)

    def _wait_dropdown_closed(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._dropdown_visible():
                return True
            time.sleep(.05)
        return not self._dropdown_visible()

    def _combobox_text(self, selector: str) -> str:
        return (self.browser.js("""
        const root=document.querySelector(arguments[0]);
        if(!root)return '';
        let scope=root;
        for(let node=root;node&&node!==document.body;node=node.parentElement){
          if(node.matches?.('.ant-select') || node.querySelector?.('.ant-select-selection-item')){
            scope=node;
            break;
          }
        }
        const selected=[...scope.querySelectorAll(
          '[aria-selected=true],[aria-checked=true],.ant-select-selection-item,.ant-select-selection-overflow-item'
        )].map(e=>(e.innerText||e.textContent||'').trim()).filter(Boolean);
        return (selected.join(' ') || scope.innerText || root.getAttribute('aria-label') || '')
          .replace(/\\s+/g,' ').trim();
        """, selector) or "").strip()

    def _wait_combobox_values(self, selector: str, expected: list[str], timeout: float = .8) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self._combobox_text(selector)
            if all(str(value) in current for value in expected):
                return True
            time.sleep(.05)
        return all(str(value) in self._combobox_text(selector) for value in expected)

    def _dropdown_choices(self) -> list[dict]:
        selector = self.profile.get("option_selector", "[role=option]")
        deadline = time.monotonic() + .6
        while time.monotonic() < deadline:
            choices = self.browser.js("""
            const selector=arguments[0];
            const visible=e=>{
              if(!e||e.getAttribute('aria-disabled')==='true')return false;
              const r=e.getBoundingClientRect(),s=getComputedStyle(e);
              return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none';
            };
            const seen=new Set();
            return [...document.querySelectorAll(selector)].filter(visible).map(e=>{
              const label=(e.innerText||e.textContent||'').trim();
              if(!label||seen.has(label))return null;seen.add(label);
              let n=e,parts=[];while(n&&n!==document.body){const s=[...n.parentElement.children].filter(x=>x.tagName===n.tagName);
              parts.unshift(n.tagName.toLowerCase()+':nth-of-type('+(s.indexOf(n)+1)+')');n=n.parentElement;}
              return {label,selector:'body > '+parts.join(' > '),value:e.getAttribute('data-value')||''};
            }).filter(Boolean);
            """, selector) or []
            if choices:
                return choices
            time.sleep(.05)
        return []

    def fill(self, decision: Decision):
        f, answer = decision.field, decision.value
        if f.kind == "text":
            self.browser.input(f.selector, answer)
        elif f.kind in ("single", "multi"):
            is_select = self.browser.js("return document.querySelector(arguments[0])?.tagName==='SELECT';", f.selector)
            if is_select:
                self.browser.select(f.selector, answer)
            elif self.browser.js("return document.querySelector(arguments[0])?.getAttribute('role')==='combobox';", f.selector):
                expected = [str(value) for value in answer]
                current = self._combobox_text(f.selector)
                if f.kind == "single" and all(value in current for value in expected):
                    return
                self.browser.click(f.selector)
                choices = [
                    {"label": choice.label, "selector": choice.selector, "value": choice.value}
                    for choice in f.choices
                ] or self._dropdown_choices()
                if any(sum(c["label"] == label for c in choices) != 1 for label in answer):
                    raise ValueError("Dropdown candidates changed or are ambiguous")
                if f.kind == "single":
                    choice = next(choice for choice in choices if choice["label"] in answer)
                    selected = self.browser.js(
                        "const e=document.querySelector(arguments[0]);return e?.getAttribute('aria-selected')==='true'||e?.getAttribute('aria-checked')==='true';",
                        choice["selector"],
                    )
                    if not selected:
                        self.browser.click(choice["selector"])
                else:
                    for choice in choices:
                        selected = self.browser.js(
                            "const e=document.querySelector(arguments[0]);return e?.getAttribute('aria-selected')==='true'||e?.getAttribute('aria-checked')==='true';",
                            choice["selector"],
                        )
                        if selected != (choice["label"] in answer):
                            self.browser.click(choice["selector"])
                self.close_dropdowns()
                if not self._wait_combobox_values(f.selector, expected):
                    raise ValueError("Dropdown selection did not read back after closing")
            else:
                if not f.choices:
                    raise ValueError("Custom dropdown candidates are not visible")
                for choice in f.choices:
                    if f.kind == "multi" or choice.label in answer:
                        self.browser.choose(choice.selector, choice.label in answer)
        else:
            raise ValueError("Unsupported field requires manual input")

    def verify(self, decisions: list[Decision]) -> list[str]:
        matched = [d for d in decisions if d.matched]
        checks = [
            dict(selector=d.field.selector, kind=d.field.kind, expected=d.value,
                 choices=[dict(label=c.label, selector=c.selector) for c in d.field.choices])
            for d in matched if d.strategy != "manual"
        ]
        # One result per ordinary field, in order. Custom controls still need
        # their own readback. Never accept a missing or truncated response.
        results = self.browser.js("""
        return arguments[0].map(({selector, kind, expected, choices}) => {
            const e = document.querySelector(selector);
            if (!e) return false;
            if (e.getAttribute('role') === 'combobox') return 'combobox';
            if (kind === 'text') return e.value === expected && (!e.checkValidity || e.checkValidity());
            if (e.tagName === 'SELECT')
                return JSON.stringify([...e.selectedOptions].map(o => o.label.trim()).sort())
                    === JSON.stringify([...expected].sort());
            return choices.length > 0 && choices.every(c => {
                const n = document.querySelector(c.selector);
                return !!n && n.checked === expected.includes(c.label);
            });
        });
        """, checks) if checks else []
        if not isinstance(results, list) or len(results) != len(checks):
            raise SafetyError("Incomplete field verification response")
        statuses = iter(results)
        issues = []
        for d in matched:
            f = d.field
            if d.strategy == "manual":
                fresh = next((item for item in self.fields().fields if item.key == f.key), None)
                if not fresh or not fresh.populated:
                    issues.append(f.label)
                elif f.kind in ("text", "single", "multi", "file"):
                    valid = self.browser.js("const e=document.querySelector(arguments[0]);return !!e&&(!e.checkValidity||e.checkValidity());", f.selector)
                    if not valid:
                        issues.append(f.label)
                continue
            status = next(statuses)
            if status == "combobox":
                current = self._combobox_text(f.selector)
                if not all(str(value) in current for value in d.value):
                    issues.append(f.label)
            elif status is not True:
                issues.append(f.label)
        return issues

    def click_submit(self, button, **kwargs):
        return self.dispatch_submit(button.click, **kwargs)

    def dispatch_submit(self, click, **kwargs):
        if getattr(self, "_submit_attempted", False):
            raise SafetyError("已尝试提交，禁止再次点击")
        self._submit_attempted = True
        if getattr(self, "timing", None):
            return self.timing.primary_click(click, **kwargs)
        return click(**kwargs)

    def submit(self):
        selector = self.profile.get("submit_selector")
        if not selector:
            raise ValueError("No verified submit_selector configured for this page")
        count = self.browser.js("return [...document.querySelectorAll(arguments[0])].filter(e=>e.getClientRects().length&&!e.disabled).length;", selector)
        if count != 1:
            raise ValueError("Submit button is not uniquely visible and enabled")
        button = self.element_if_unique(self.browser.tab, selector)
        if not button or not self.click_submit(button, timeout=2):
            raise SafetyError("提交按钮点击未能确认")

    def outcome(self) -> str:
        def matches(rule):
            if not rule or not self.visible(rule["selector"]): return False
            return not rule.get("text") or bool(self.browser.js("return [...document.querySelectorAll(arguments[0])].some(e=>e.getClientRects().length&&e.innerText.includes(arguments[1]));", rule["selector"], rule["text"]))
        success = matches(self.profile.get("success"))
        rejection = matches(self.profile.get("rejection"))
        if success == rejection: return "unknown"
        return "success" if success else "rejected"

    def screenshot(self, path: str) -> str:
        return self.browser.evidence(path)
