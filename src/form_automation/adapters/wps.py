from pathlib import Path
import time
import secrets
from urllib.parse import urlsplit

from .base import DOMAdapter
from ..contracts import Choice, Field, Form, PageState
from ..safety import SafetyError, SUBMIT, dynamic_landing_allowed, landing_allowed
from ..special_fields import draw_test_line, synthetic_test_image


_FIELDS_SCRIPT = Path(__file__).with_name("wps_fields.js").read_text(encoding="utf-8")
_WRITE_ROUTE = "https://f.wps.cn/ksform/w/write/EXAMPLEWPSSUBMIT?solitaire=1#routePromt"
_CASCADE = ".ant-popover:not(.ant-popover-hidden) .ksapc-multiSelect-select-item"
_DROPDOWN = ".ant-select-dropdown:not(.ant-select-dropdown-hidden) .ksapc-select-dropdown-item"
_MODAL = ".ant-modal-wrap .ant-modal-content"


class WPSAdapter(DOMAdapter):
    defaults = {
        "field_selector": "[data-question-id]", "label_selector": "[data-question-title]",
        "submit_selector": "button.src-components-write-footer-index__submitBtn",
        "login_hosts": ["account.wps.cn"], "login_text": ["请登录后再参与接龙", "登录后即可填写"],
        "security_text": ["操作过于频繁", "请完成安全验证", "访问受限"],
        "closed_text": ["接龙已结束", "表单已结束", "当前表单已被删除"],
        "not_started_text": ["接龙未开始", "尚未开始", "表单未开始", "当前暂未开始收集接龙"],
    }

    def _direct_write_route(self):
        source = self.profile.get("direct_authorization_url")
        if not source:
            return None
        parts = urlsplit(source)
        segments = [part for part in parts.path.split("/") if part]
        form_id = None
        if (parts.hostname or "").lower() == "f.wps.cn":
            if len(segments) >= 2 and segments[0] == "g":
                form_id = segments[1]
            elif len(segments) >= 4 and segments[:2] == ["ksform", "w"] and segments[2] in ("seq", "write"):
                form_id = segments[3]
        if not form_id or not form_id.isalnum():
            return None
        return f"https://f.wps.cn/ksform/w/write/{form_id}?solitaire=1#routePromt"

    def _write_route(self):
        return self._direct_write_route() or _WRITE_ROUTE

    def _same_write_route(self, actual, expected=None):
        left, right = urlsplit(actual), urlsplit(expected or self._write_route())
        return (
            (left.hostname or "").lower() == (right.hostname or "").lower()
            and left.path.rstrip("/") == right.path.rstrip("/")
        )

    def reopen_at_due(self, url):
        self.browser.fresh_tab()
        self._initial_draft_checked = False
        self.open(url)

    def open(self, url):
        destination = (
            self._direct_write_route()
            or (_WRITE_ROUTE if self.profile.get("direct_test_write") and url == SUBMIT["wps"] else url)
        )
        self.browser.open(destination)

    @property
    def manual_reason(self):
        return self.browser.js("""
        const dialogs = [...document.querySelectorAll(arguments[0])].filter(e =>
            e.getClientRects().length && getComputedStyle(e).visibility === 'visible');
        const blockers = dialogs.filter(e =>
            (e.querySelector('.ant-modal-title')?.innerText.trim() || '') !== '绘制手写签名');
        if (!blockers.length) return null;
        return blockers.some(e => e.innerText.includes('是否接着上次继续填写'))
            ? 'WPS 检测到旧草稿，保留原样，确认草稿处理方式后才能继续'
            : 'WPS 有待人工处理的弹窗，已停止自动填写和提交';
        """, _MODAL)

    def _dismiss_old_draft(self):
        mode = self.profile.get("draft_mode")
        if not mode and self.profile.get("discard_old_draft"):
            mode = "discard"
        if mode not in ("discard", "continue") or not self._same_write_route(self.browser.url):
            return False
        if not self.browser.js("""
        return [...document.querySelectorAll(arguments[0])].some(e => {
            const visible = e.getClientRects().length && getComputedStyle(e).visibility === 'visible';
            return visible && (e.innerText || '').replace(/\\s+/g, '').includes('是否接着上次继续填写');
        });
        """, _MODAL):
            return False
        matches = []
        for dialog in self.browser.tab.eles(f"css:{_MODAL}", timeout=.15):
            if not dialog.states.is_displayed:
                continue
            prompt = "".join(dialog.text.split())
            if "是否接着上次继续填写" in prompt:
                matches.append(dialog)
        if len(matches) != 1:
            return False
        cancel = [e for e in matches[0].eles("css:button", timeout=.2)
                  if e.states.is_displayed and e.states.is_enabled and "".join(e.text.split()) == "取消"]
        confirm = [e for e in matches[0].eles("css:button.ant-btn-primary", timeout=.2)
                   if e.states.is_displayed and e.states.is_enabled and "".join(e.text.split()) == "确认"]
        if len(cancel) != 1 or len(confirm) != 1:
            raise SafetyError("WPS old-draft dialog was not uniquely recognized")
        target = cancel[0] if mode == "discard" else confirm[0]
        if not target.click(by_js=False, timeout=2):
            raise SafetyError("WPS old-draft dialog could not be dismissed")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            still_open = [e for e in self.browser.tab.eles(f"css:{_MODAL}", timeout=.1)
                          if e.states.is_displayed and "是否接着上次继续填写" in "".join(e.text.split())]
            if not still_open:
                return True
            time.sleep(.1)
        raise SafetyError("WPS old-draft dialog did not close")

    def _wait_for_initial_draft(self, timeout=4):
        if getattr(self, "_initial_draft_checked", False) or not self._same_write_route(self.browser.url):
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._dismiss_old_draft():
                time.sleep(.15)
                self._initial_draft_checked = True
                return
            draft_loaded = self.browser.js("""
            return performance.getEntriesByType('resource').some(entry => {
                try {
                    const path = new URL(entry.name).pathname;
                    return entry.responseEnd > 0 && /\\/(draft|auto_draft)$/.test(path);
                } catch (_) {
                    return false;
                }
            });
            """)
            # Continue checking for late drafts in state(), fill() and submit().
            if draft_loaded or self.manual_reason or self.visible(".ksapc-questions-write-container"):
                settle_end = time.monotonic() + .16
                while time.monotonic() < settle_end:
                    if self._dismiss_old_draft():
                        time.sleep(.15)
                        self._initial_draft_checked = True
                        return
                    time.sleep(.05)
                self._initial_draft_checked = True
                return
            time.sleep(.05)
        self._initial_draft_checked = True

    def state(self):
        self._wait_for_initial_draft()
        self._dismiss_old_draft()
        state = super().state()
        # Field parsing itself can cause WPS to render its delayed draft prompt.
        self._dismiss_old_draft()
        if state in (PageState.BLOCKED, PageState.LOGIN, PageState.CLOSED):
            return state
        return PageState.MANUAL if self.manual_reason else state

    def _check_modal(self):
        if self._dismiss_old_draft():
            return
        if reason := self.manual_reason:
            raise SafetyError(reason)

    def fields(self):
        parsed = self.browser.js(_FIELDS_SCRIPT)
        return Form([Field(**{**f, "choices": [Choice(**c) for c in f["choices"]]}) for f in parsed["fields"]], parsed["complete"], parsed["issues"])

    def _picker(self, field):
        if field.kind != "single" or field.choices:
            return None
        return self.browser.js("""
        const e=document.querySelector(arguments[0]);
        return e?.matches('.ksapc-multiSelect-result')?'cascade':e?.matches('.ksapc-select-write-pull input[role=combobox]')?'dropdown':null;
        """, field.selector)

    def _options(self, field, kind):
        self._check_modal()
        suffix = _CASCADE if kind == "cascade" else _DROPDOWN
        # Do not read options belonging to another question.
        selector = self.browser.js("""
        const e=document.querySelector(arguments[0]);
        const root=e?.closest('.ksapc-questions-write-container');
        if(!root) return null;
        const parts=[];
        for(let n=root;n&&n!==document.body;n=n.parentElement){
            const same=[...n.parentElement.children].filter(s=>s.tagName===n.tagName);
            parts.unshift(n.tagName.toLowerCase()+':nth-of-type('+(same.indexOf(n)+1)+')');
        }
        return 'body > '+parts.join(' > ')+' '+arguments[1];
        """, field.selector, suffix)
        if not selector:
            return []
        self.browser.js("document.querySelector(arguments[0])?.scrollIntoView({block:'center',behavior:'instant'});", field.selector)
        if not self.visible(selector):
            self._check_modal()
            control = self.browser.tab.ele(f"css:{field.selector}", timeout=1)
            if not control or not control.click(by_js=False, timeout=2):
                return []
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            self._check_modal()
            options = [(e.text.strip(), e) for e in self.browser.tab.eles(f"css:{selector}", timeout=.1) if e.states.is_displayed and e.text.strip()]
            if options:
                return options
            time.sleep(.07)
        return []

    def prepare_fields(self):
        self._check_modal()
        form = self.fields()
        for field in form.fields:
            if field.required is not False and field.editable and (kind := self._picker(field)):
                field.choices = [Choice(label, "") for label, _ in self._options(field, kind)]
                self._check_modal()
                if field.choices:
                    self.browser.pointer_click('.ksapc-question-title')
                    deadline = time.monotonic() + 1
                    while self.visible(_CASCADE if kind == "cascade" else _DROPDOWN):
                        if time.monotonic() >= deadline:
                            raise SafetyError("WPS 选项菜单未收起")
                        time.sleep(.04)
        return form

    def _selected(self, field):
        return self.browser.js("""
        const e=document.querySelector(arguments[0]);
        return (e?.matches('.ksapc-multiSelect-result') ? e : e?.closest('.ant-select')?.querySelector('.ant-select-selection-item'))?.innerText.trim() || '';
        """, field.selector)

    def fill(self, decision):
        self._check_modal()
        field = decision.field
        if not field.choices:
            return super().fill(decision)
        if all(c.selector for c in field.choices):
            desired = list(map(str, decision.value))
            if field.kind == "single" and sum(choice.label in desired for choice in field.choices) != 1:
                raise ValueError("WPS radio answer is missing or ambiguous")
            expected = [choice.label in desired for choice in field.choices]
            initial = self.browser.js("""
            const root=document.querySelector(arguments[0])?.closest('.ksapc-questions-write-container');
            if(!root) return {error:'WPS question container missing'};
            const desired=arguments[1], kind=arguments[2];
            const inputs=[...root.querySelectorAll('input[type=radio],input[type=checkbox]')]
                .filter(e=>e.getClientRects().length && !e.disabled);
            if(!desired.every(value=>inputs.filter(e=>(e.labels?.[0]?.innerText.trim()||'')===value).length===1))
                return {error:'WPS choice candidates changed'};
            if(kind==='single' && inputs.filter(e=>(e.labels?.[0]?.innerText.trim()||'') && desired.includes(e.labels[0].innerText.trim())).length!==1) {
                return {error:'WPS radio candidates changed'};
            }
            for(const input of inputs) {
                const label=input.labels?.[0];
                const text=label?.innerText.trim()||'';
                const should=desired.includes(text);
                if(kind==='single' ? should && !input.checked : input.checked!==should) {
                    if(!label) return {error:'WPS choice label missing'};
                    label.click();
                }
            }
            return {selected:inputs.map(e=>!!e.checked)};
            """, field.selector, desired, field.kind)
            if not initial or initial.get("error"):
                raise ValueError((initial or {}).get("error", "WPS choice interaction failed"))
            deadline = time.monotonic() + .3
            stable = 0
            while time.monotonic() < deadline:
                current = self.browser.js("""
                const root=document.querySelector(arguments[0])?.closest('.ksapc-questions-write-container');
                if(!root) return null;
                return [...root.querySelectorAll('input[type=radio],input[type=checkbox]')]
                    .filter(e=>e.getClientRects().length && !e.disabled).map(e=>!!e.checked);
                """, field.selector)
                actual = current or []
                stable = stable + 1 if actual == expected else 0
                if stable >= 2:
                    return
                time.sleep(.03)
            raise ValueError("WPS choice did not remain selected after interaction")
        kind = (
            "cascade" if self.browser.js("return document.querySelector(arguments[0])?.matches('.ksapc-multiSelect-result');", field.selector) else "dropdown")
        if kind == "cascade":
            return self._fill_cascade(decision)
        if [self._selected(field)] == decision.value:
            return
        options = [e for label, e in self._options(field, kind) if [label] == decision.value]
        if len(options) != 1:
            raise ValueError("WPS drop-down option missing or ambiguous")
        options[0].click()

    def _fill_cascade(self, decision):
        field = decision.field
        options = self._options(field, "cascade")
        path = []
        for depth in range(10):
            self._check_modal()
            if not self._same_write_route(self.browser.url) or not options:
                raise SafetyError("WPS 级联选项为空或填写页发生变化")
            label = decision.value[0] if not depth else secrets.choice(options)[0]
            targets = [e for name, e in options if name == label]
            if len(targets) != 1:
                raise SafetyError("WPS 级联候选不唯一")
            target = targets[0]
            branch = target.run_js("return !!this.querySelector('svg')")
            path.append(label)
            if not target.click(by_js=False, timeout=2):
                raise SafetyError("WPS 级联选项未能点击")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if self._selected(field) == "/".join(path):
                    break
                time.sleep(.04)
            else:
                raise SafetyError("WPS 级联路径回读不符")
            if not branch:
                decision.value = ["/".join(path)]
                if depth:
                    decision.strategy = "random_cascade"
                return
            # WPS replaces the visible list after selecting a parent.
            time.sleep(.2)
            options = self._options(field, "cascade")
        raise SafetyError("WPS 级联菜单未到末级")

    def _submit_button(self):
        selector = self.profile["submit_selector"]
        buttons = [e for e in self.browser.tab.eles(f"css:{selector}", timeout=.3)
                   if e.states.is_displayed]
        if len(buttons) != 1:
            raise SafetyError("WPS 未找到唯一可见的提交按钮")
        button = buttons[0]
        if "".join(button.text.split()) not in ("提交", "提交结果"):
            raise SafetyError("WPS 提交按钮文案无法识别")
        if not button.states.is_enabled or button.attr("aria-disabled") == "true":
            raise SafetyError("WPS 提交按钮尚不可用")
        return button

    def prepare_submit(self):
        self._check_modal()
        self._prepared_url = self.browser.url
        if self._same_write_route(self._prepared_url) and (
            self._direct_write_route() or self.profile.get("direct_test_write")
        ):
            self._submit_button()

    def _submit_confirmation(self):
        dialogs = [e for e in self.browser.tab.eles(f"css:{_MODAL}", timeout=.1) if e.states.is_displayed]
        if not dialogs:
            return None
        if len(dialogs) != 1 or DOMAdapter.state(self) in (PageState.BLOCKED, PageState.LOGIN, PageState.CLOSED):
            raise SafetyError("WPS submission is interrupted by a page requiring manual attention")
        dialog = dialogs[0]
        prompt = "".join(dialog.text.split())
        buttons = [e for e in dialog.eles("css:button.ant-btn-primary", timeout=.2)
                   if e.states.is_displayed and e.states.is_enabled]
        cancel = [e for e in dialog.eles("css:button.ant-btn-default", timeout=.2)
                  if e.states.is_displayed and e.states.is_enabled and "".join(e.text.split()) == "取消"]
        if ("确定提交" not in prompt or "是否接着上次继续填写" in prompt
                or len(cancel) != 1 or len(buttons) != 1 or "".join(buttons[0].text.split()) != "确认"):
            raise SafetyError("WPS displayed an unrecognized submission dialog")
        return buttons[0]

    def submit(self):
        if not hasattr(self, "_prepared_url"):
            self.prepare_submit()
        self._check_modal()
        if self.browser.url != self._prepared_url:
            raise SafetyError("WPS 提交前页面地址发生变化")
        if not self._same_write_route(self.browser.url) or not (
            self._direct_write_route() or self.profile.get("direct_test_write")
        ):
            return super().submit()
        button = self._submit_button()
        if not self.click_submit(button, by_js=True, timeout=2):
            raise SafetyError("WPS 提交按钮点击未能确认")
        def route_allowed(actual):
            source = self.profile.get("direct_authorization_url")
            return dynamic_landing_allowed(source, actual) if source else landing_allowed(SUBMIT["wps"], actual)

        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self.outcome() != "unknown":
                return
            if confirmation := self._submit_confirmation():
                if not self._same_write_route(self.browser.url) or not confirmation.click(by_js=False, timeout=2):
                    raise SafetyError("WPS final confirmation could not be clicked")
                return
            if not route_allowed(self.browser.url):
                raise SafetyError("WPS left the authorized form route after submit")
            time.sleep(.1)

    def verify(self, decisions):
        ordinary, issues = [], []
        for decision in decisions:
            choices = decision.field.choices
            if decision.matched and choices and all(c.selector for c in choices):
                selected = self.browser.js("""
                const root=document.querySelector(arguments[0])?.closest('.ksapc-questions-write-container');
                if(!root) return null;
                return [...root.querySelectorAll('input[type=radio],input[type=checkbox]')]
                    .filter(e=>e.getClientRects().length && !e.disabled && e.checked)
                    .map(e=>e.labels?.[0]?.innerText.trim()||'').filter(Boolean);
                """, decision.field.selector)
                if sorted(selected or []) != sorted(map(str, decision.value)):
                    issues.append(decision.field.label)
            elif decision.matched and choices and all(not c.selector for c in choices):
                if [self._selected(decision.field)] != decision.value:
                    issues.append(decision.field.label)
            else:
                ordinary.append(decision)
        return issues + super().verify(ordinary)

    def repair_verify(self, decisions):
        repaired = []
        for decision in decisions:
            choices = decision.field.choices
            if (decision.matched and decision.field.kind in ("single", "multi")
                    and choices and all(choice.selector for choice in choices)):
                self.fill(decision)
                repaired.append(decision.field.label)
        return repaired

    def outcome(self):
        parts = urlsplit(self.browser.url)
        if (
            (parts.hostname or "").lower() == "f.wps.cn"
            and "/ksform/w/write-success/" in parts.path
            and self.browser.js("""
            const text=document.body?.innerText||'';
            return text.includes('提交成功') && text.includes('已提交');
            """)
        ):
            self.receipt_marker = "WPS 提交成功页与已提交提示"
            return "success"
        return super().outcome()

    def fill_test_special(self, field, check, *, test_authorized):
        if not test_authorized or not self.profile.get("synthetic_special_fields"):
            return False
        if field.kind == "file":
            inputs = self.browser.tab.eles(f"css:{field.selector} .ksapc-qimage-write input[type=file]")
            if len(inputs) != 1 or not self.visible(f"{field.selector} .ksapc-qimage-uploader"):
                return False
            image = self.browser.root / "synthetic-test-image.png"
            image.write_bytes(synthetic_test_image())
            check()
            inputs[0].input(str(image))
            return True
        if field.kind != "signature":
            return False
        if self.profile.get('test_handwriting') is True:
            return self._write_test_signature(field, check, test_authorized=test_authorized)
        trigger = f"{field.selector} .ksapc-signature-uploader-label"
        if not self.visible(trigger):
            return False
        check()
        self.browser.pointer_click(trigger)
        self.browser.tab.wait.ele_displayed('css:.ant-modal canvas', timeout=5)
        dialogs = [e for e in self.browser.tab.eles(f'css:{_MODAL}') if e.states.is_displayed]
        if len(dialogs) != 1 or not dialogs[0].ele('css:.ant-modal-title', timeout=.2) or dialogs[0].ele('css:.ant-modal-title').text.strip() != '绘制手写签名':
            return False
        dialog = dialogs[0]
        canvases = [e for e in dialog.eles('css:canvas') if e.states.is_displayed]
        if len(canvases) != 1:
            return False
        canvas = canvases[0]

        def check_signature_dialog():
            current = [e for e in self.browser.tab.eles(f'css:{_MODAL}', timeout=.2) if e.states.is_displayed]
            if not self._same_write_route(self.browser.url) or current != [dialog] or DOMAdapter.state(self) != PageState.OPEN:
                raise SafetyError('WPS signature dialog or page state changed')

        check_signature_dialog()
        draw_test_line(self.browser.tab.actions, canvas, *canvas.rect.size, test_authorized=True)
        check_signature_dialog()
        buttons = [e for e in dialog.eles('css:button')
                   if e.states.is_displayed and e.states.is_enabled and e.text.strip() == '确定并上传']
        if len(buttons) != 1:
            return False
        buttons[0].click()
        self.browser.tab.wait.ele_hidden(f'css:{_MODAL}', timeout=5)
        return True

    def verify_test_handwriting(self, check, *, test_authorized):
        self.guard_signature('wps', test_authorized=test_authorized)
        self._check_modal()
        return self._write_test_signature(self.signature_test_field(), check, test_authorized=test_authorized,
                                          preview_only=True)

    def _write_test_signature(self, field, check, *, test_authorized, preview_only=False):
        start_url = self.browser.url

        def guard():
            check()
            self.guard_signature('wps', test_authorized=test_authorized)
            if not self._same_write_route(self.browser.url, start_url):
                raise SafetyError('WPS signature page changed')

        def dialogs():
            return [e for e in self.browser.tab.eles(f'css:{_MODAL}', timeout=.15) if e.states.is_displayed]

        def signature_dialog(dialog):
            title = dialog.ele('css:.ant-modal-title', timeout=.2)
            return bool(title and title.text.strip() == '绘制手写签名')

        guard()
        self._check_modal()
        trigger = self.element_if_unique(self.browser.tab, f'{field.selector} .ksapc-signature-uploader-label')
        if (field.populated or self.visible(f'{field.selector} .ksapc-signature-uploader-image')
                or not trigger or not trigger.click(by_js=True, timeout=2)):
            raise SafetyError('Expected a unique empty WPS signature field')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            guard()
            current = dialogs()
            if current:
                if len(current) != 1 or not signature_dialog(current[0]):
                    raise SafetyError('WPS opened an unexpected dialog')
                dialog = current[0]
                if canvas := self.element_if_unique(dialog, 'canvas'):
                    time.sleep(.35)
                    if canvas.run_js('return this.isConnected;') is not True:
                        raise SafetyError('WPS signature canvas was replaced while opening')
                    break
            time.sleep(.15)
        else:
            raise SafetyError('WPS signature editor did not open')

        def guard_editor():
            self._check_modal()
            guard()
            current = dialogs()
            if (len(current) != 1 or not signature_dialog(current[0])
                    or self.element_if_unique(current[0], 'canvas') is None
                    or canvas.run_js('return this.isConnected;') is not True):
                raise SafetyError('WPS signature editor changed')

        if self.profile.get("test_signature_mode", "glyphs") == "line":
            draw_test_line(self.browser.tab.actions, canvas, *canvas.rect.size, test_authorized=True)
        else:
            self.browser.draw_form_test_handwriting(
                'wps', canvas, self.browser.tab.actions, guard_editor,
                test_authorized=test_authorized,
                text=self.profile.get('test_signature_text', '山水'),
                cursive=self.profile.get('test_handwriting_cursive', True),
                require_authorized_landing=not bool(self.profile.get('direct_authorization_url')),
            )
        guard_editor()
        buttons = [e for e in dialog.eles('css:button', timeout=.2)
                   if e.states.is_displayed and e.states.is_enabled and e.text.strip() == '确定并上传']
        if len(buttons) != 1 or not buttons[0].click(by_js=False, timeout=2):
            raise SafetyError('WPS signature save button was not verified')

        def saved():
            current = dialogs()
            if current == [dialog]:
                return False
            if current:
                raise SafetyError('WPS displayed an unexpected dialog after signature save')
            if preview_only:
                return bool(self.browser.js('''
                    const image = document.querySelector(arguments[0]);
                    return !!(image?.getClientRects().length && image.complete && image.naturalWidth > 0
                        && (image.currentSrc.startsWith('blob:') || image.currentSrc.startsWith('https://')));
                ''', f'{field.selector} .ksapc-signature-uploader-image-thumbnail img'))
            return any(f.kind == 'signature' and f.key == field.key and f.populated for f in self.fields().fields)

        return self.verify_signature_saved(guard, saved)
