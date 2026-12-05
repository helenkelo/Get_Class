import time
from urllib.parse import parse_qs, urlsplit

from .base import DOMAdapter
from ..contracts import Choice
from ..safety import SafetyError
from ..special_fields import draw_test_line, synthetic_test_image


class TencentAdapter(DOMAdapter):
    defaults = {
        "login_selector": "#header-login-btn",
        "field_selector": ".question", "label_selector": ".question-title",
        "required_selector": ".required-span", "required_absence_means_optional": True,
        "login_text": ["登录后才能填写"],
        "security_text": ["操作过于频繁", "请完成安全验证", "访问受限"],
        "closed_text": ["收集已结束", "表单已停止收集"],
        "not_started_text": ["收集未开始", "收集暂未开始", "收集表未发布"],
        "submit_selector": "button[type=button]:not([class])",
    }

    def login_returned(self, original):
        actual, expected = urlsplit(self.browser.url), urlsplit(original)
        return (actual.scheme, actual.netloc, actual.path, actual.fragment) == (
            expected.scheme, expected.netloc, expected.path, "/fill"
        ) and bool(actual.query) and set(parse_qs(actual.query, keep_blank_values=True)) <= {"_t", "nlc"}

    def _selected(self, field):
        return self.browser.js("return document.querySelector(arguments[0])?.querySelector('.form-select-text')?.innerText.trim() || '';", field.selector)

    def _is_dropdown(self, field):
        return field.kind == "single" and self.browser.js("return !!document.querySelector(arguments[0])?.matches('.dui-select[role=combobox]');", field.selector)

    def _choices(self, field):
        if not self.browser.js("""
        const control=document.querySelector(arguments[0]);
        const option=document.getElementById(control?.getAttribute('aria-owns'))?.querySelector('[role=option]');
        return !!(option?.getClientRects().length&&getComputedStyle(option).visibility==='visible');
        """, field.selector):
            self.browser.js("document.activeElement?.blur();")
            self.browser.pointer_click(f"{field.selector} .dui-select-text-container")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = self.browser.js("""
            const id=document.querySelector(arguments[0])?.getAttribute('aria-owns');
            return [...(document.getElementById(id)?.querySelectorAll('[role=option][id]') ?? [])]
              .filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden'&&e.getAttribute('aria-disabled')!=='true')
              .map(e=>({label:e.innerText.trim(),selector:'#'+CSS.escape(e.id)})).filter(e=>e.label);
            """, field.selector)
            if result:
                return [Choice(**c) for c in result]
            time.sleep(.1)
        return []

    def _is_aria_radio(self, field):
        return field.kind == "single" and self.browser.js("""
        return document.querySelector(arguments[0])?.getAttribute('role')==='radio';
        """, field.selector)

    def _aria_radio_selected(self, field):
        return self.browser.js("""
        const item=document.querySelector(arguments[0]);
        const question=item?.closest('.question');
        return question?.querySelector('[role=radio][aria-checked=true]')?.innerText.trim() || '';
        """, field.selector)

    def prepare_fields(self):
        form = self.fields()
        for field in form.fields:
            if field.editable and self._is_dropdown(field):
                field.choices = self._choices(field)
                self.browser.click('.question-title')
        return form

    def fill(self, decision):
        if self._is_aria_radio(decision.field):
            matches = [c for c in decision.field.choices if c.label in decision.value]
            if len(matches) != 1:
                raise ValueError("Tencent radio candidate is missing or ambiguous")
            if not self.browser.js("""
            const option=document.querySelector(arguments[0]);
            if(!option)return false;
            option.click();
            return true;
            """, matches[0].selector):
                raise SafetyError("Tencent radio option could not be clicked")
            deadline = time.monotonic() + 1
            while self._aria_radio_selected(decision.field) != matches[0].label and time.monotonic() < deadline:
                time.sleep(.05)
            if self._aria_radio_selected(decision.field) != matches[0].label:
                raise SafetyError("Tencent radio selection did not read back")
            return
        if not self._is_dropdown(decision.field):
            return super().fill(decision)
        matches = [c for c in self._choices(decision.field) if [c.label] == decision.value]
        if len(matches) != 1:
            raise ValueError("Tencent dropdown candidate is missing or ambiguous")
        if not self.browser.js("""
        const option=document.querySelector(arguments[0]);
        if(!option)return false;
        option.click();
        return true;
        """, matches[0].selector):
            raise SafetyError("Tencent dropdown option could not be clicked")
        deadline = time.monotonic() + 1
        expected = decision.value[0]
        while self._selected(decision.field) != expected and time.monotonic() < deadline:
            time.sleep(.05)
        if self._selected(decision.field) != expected:
            raise SafetyError("Tencent dropdown selection did not read back")

    def verify(self, decisions):
        standard, issues = [], []
        for decision in decisions:
            field = decision.field
            if decision.matched and decision.strategy != "manual" and self._is_aria_radio(field):
                if self._aria_radio_selected(field) != decision.value[0]:
                    issues.append(field.label)
            elif decision.matched and decision.strategy != "manual" and self._is_dropdown(field):
                if [self._selected(field)] != decision.value:
                    issues.append(field.label)
            else:
                standard.append(decision)
        return issues + super().verify(standard)

    def _confirm_submit(self):
        candidates = self.browser.js("""
        return [...document.querySelectorAll('button')]
          .map((button, index) => ({button, index, text:(button.innerText || '').replace(/\\s/g, '')}))
          .filter(item => {
            const box = item.button.getBoundingClientRect();
            if (!box.width || !box.height || item.button.disabled) return false;
            if (!['确认','确定','确认提交','确定提交'].includes(item.text)) return false;
            let node = item.button;
            for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {
              if (/确认提交你的结果吗|确定提交你的结果吗/.test(node.innerText || '')) return true;
            }
            return false;
          })
          .map(item => item.index);
        """) or []
        if len(candidates) != 1:
            return False
        button = self.browser.tab.eles("css:button", timeout=.2)[candidates[0]]
        if not button.states.is_displayed or not button.states.is_enabled:
            raise SafetyError("Tencent submit confirmation changed before it could be clicked")
        if not button.click(by_js=False, timeout=2):
            raise SafetyError("Tencent submit confirmation could not be clicked")
        return True

    def submit(self):
        super().submit()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self._confirm_submit() or self.outcome() != "unknown":
                return
            time.sleep(.1)

    def outcome(self):
        fragment = urlsplit(self.browser.url).fragment
        body = self.browser.js("return document.body?.innerText || '';") or ""
        if fragment in ("/fill-detail", "/submit-result") and (
                "你已提交" in body or "已提交" in body):
            return "success"
        return super().outcome()

    def fields(self):
        form = super().fields()
        fields = []
        for field in form.fields:
            auxiliary_other = self.browser.js("""
            return !!document.querySelector(arguments[0])?.closest(
              '.form-choice-option-other, .form-choice-option.is-other'
            );
            """, field.selector)
            if not field.editable and field.kind == "text" and auxiliary_other:
                continue
            fields.append(field)
            if self._is_dropdown(field):
                field.populated = self._selected(field) not in ("", "请选择", "未选择")
            if field.kind in ("file", "signature"):
                field.populated = bool(self.browser.js("""
                const root=document.querySelector(arguments[0]);
                const image=root?.querySelector(arguments[1]);
                return !!image&&image.getClientRects().length>0&&image.complete&&image.naturalWidth>0;
                """, field.selector, '.form-file-image-item:not(.uploading) img.picture' if field.kind == 'file' else '.form-sign:not(.uploading) img'))
        form.fields = fields
        return form

    def fill_test_special(self, field, check, *, test_authorized):
        if not test_authorized or not self.profile.get("synthetic_special_fields"):
            return False
        if field.kind == "file" and field.label == "图片":
            trigger = self.browser.tab.eles(f"css:{field.selector} .form-file-image-default")
            if len(trigger) != 1 or not trigger[0].states.is_displayed:
                return False
            file = self.browser.root / "synthetic-test-image.png"
            file.write_bytes(synthetic_test_image())
            check()
            trigger[0].click.to_upload(file)
        elif field.kind == "signature" and field.label == "签名":
            if self.profile.get('test_handwriting') is True:
                return self._write_test_signature(field, check, test_authorized=test_authorized)
            trigger = f"{field.selector} .form-sign-empty"
            if not self.visible(trigger):
                return False
            check()
            self.browser.click(trigger)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                check()
                frames = [f for f in self.browser.tab.get_frames() if f.attr("id") == "user-html-frame"
                          and urlsplit(f.url).hostname == "cdn.addon.tencentsuite.com"]
                if len(frames) == 1:
                    frame = frames[0]
                    canvases = [e for e in frame.eles("css:canvas.signature", timeout=.2) if e.states.is_displayed]
                    if len(canvases) == 1:
                        canvas = canvases[0]
                        break
                time.sleep(.2)
            else:
                return False
            draw_test_line(frame.actions, canvas, *canvas.rect.size, test_authorized=True)
            check()
            button = frame.ele("css:button.button-insert")
            if not button or not button.states.is_enabled or button.text.strip() != "确定":
                return False
            button.click()
        else:
            return False
        return True

    def verify_test_handwriting(self, check, *, test_authorized):
        self.guard_signature('tencent', test_authorized=test_authorized)
        return self._write_test_signature(self.signature_test_field(), check, test_authorized=test_authorized)

    def _write_test_signature(self, field, check, *, test_authorized):
        def guard():
            check()
            self.guard_signature('tencent', test_authorized=test_authorized)

        def frames():
            return [f for f in self.browser.tab.get_frames('css:iframe#user-html-frame', timeout=.15)
                    if f.states.is_alive and f.states.is_displayed]

        guard()
        trigger = self.element_if_unique(self.browser.tab, f'{field.selector} .form-sign-empty')
        if field.populated or frames() or not trigger or not trigger.click(by_js=False, timeout=2):
            raise SafetyError('Expected a unique empty Tencent signature field')
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            guard()
            current = frames()
            if len(current) == 1:
                frame = current[0]
                if urlsplit(frame.url).hostname == 'cdn.addon.tencentsuite.com':
                    if canvas := self.element_if_unique(frame, 'canvas.signature'):
                        break
            time.sleep(.15)
        else:
            raise SafetyError('Tencent signature editor did not open')

        frame_url = frame.url

        def guard_editor():
            guard()
            current = frames()
            if (current != [frame] or frame.url != frame_url
                    or self.element_if_unique(frame, 'canvas.signature') != canvas):
                raise SafetyError('Tencent signature editor changed')

        if self.profile.get("test_signature_mode", "glyphs") == "line":
            draw_test_line(frame.actions, canvas, *canvas.rect.size, test_authorized=True)
        else:
            self.browser.draw_form_test_handwriting(
                'tencent', canvas, frame.actions, guard_editor,
                test_authorized=test_authorized,
                text=self.profile.get('test_signature_text', '山水'),
                cursive=self.profile.get('test_handwriting_cursive', True),
                require_authorized_landing=not bool(self.profile.get('direct_authorization_url')),
            )
        guard_editor()
        save = self.element_if_unique(frame, 'button.button-insert')
        if not save or save.text.strip() != '确定' or not save.states.is_enabled or not save.click(by_js=False, timeout=2):
            raise SafetyError('Tencent signature confirmation was not verified')
        return self.verify_signature_saved(guard, lambda: not frames() and any(
            f.kind == 'signature' and f.key == field.key and f.populated for f in self.fields().fields))


