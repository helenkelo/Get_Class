import time
from urllib.parse import urlsplit
from .base import DOMAdapter
from ..contracts import PageState
from ..safety import SafetyError
from ..special_fields import FORM_TEST_GLYPHS, draw_test_line


_LANDING = 'https://i.jielong.com/c/EXAMPLELANDINGSUBMIT'
_DIALOG = '.ant-modal-wrap .ant-modal-content'
_FIELD = '.ant-form-item-row'


class JielongAdapter(DOMAdapter):
    defaults = {
        "field_selector": ".ant-modal-wrap .ant-modal-content .ant-form-item-row",
        "label_selector": ".form-item-title",
        "native_fallback": False,
        "required_label_prefix": "*",
        "required_absence_means_optional": True,
        "option_selector": ".ant-select-dropdown .ant-select-item-option",
        "dropdown_selector": ".ant-select-dropdown",
        "dropdown_close_selector": ".ant-modal-title",
        "login_text": ["请先登录", "微信扫码登录"],
        "manual_text": ["小程序端才能录入", "请扫码在小程序端接龙"],
        "security_text": ["操作过于频繁", "请完成安全验证", "访问受限"],
        "closed_text": ["接龙已结束"], "not_started_text": ["接龙未开始"],
        "submit_selector": "button.btn-submit",
        "test_handwriting_fast": True,
    }

    def state(self):
        alert = self.page_alert_state()
        if alert is not None:
            return alert
        return PageState.OPEN if self._form_visible() else PageState.UNKNOWN

    def _form_visible(self):
        return bool(self.browser.js("""
            return [...document.querySelectorAll(arguments[0])].some(e =>
                e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
            );
        """, self.profile["field_selector"]))

    def session_ready(self):
        if self.page_alert_state() is not None:
            return False
        return bool(self.browser.js("""
        return [...document.querySelectorAll('button,[role=button],a')].some(e =>
            e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
            && (e.innerText || '').replace(/\\s/g, '') === '我要接龙'
        );
        """) or self._form_visible())

    def enter_if_needed(self):
        if self._form_visible():
            return False
        matches = [
            element for element in self.browser.tab.eles("css:button,[role=button],a", timeout=.2)
            if element.states.is_displayed
            and "".join((element.text or "").split()) == "我要接龙"
        ]
        if not matches:
            return False
        if len(matches) != 1:
            raise SafetyError("Jielong fill entry is not unique")
        if not matches[0].click(by_js=True, timeout=2):
            raise SafetyError("Jielong fill entry could not be opened")
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if self._form_visible():
                return True
            time.sleep(.1)
        # Some SPA handlers ignore synthetic clicks. Fall back once to a
        # native pointer click only after the non-scrolling attempt failed.
        if not matches[0].click(by_js=False, timeout=2):
            raise SafetyError("Jielong fill entry could not be opened")
        deadline = time.monotonic() + 6.5
        while time.monotonic() < deadline:
            if self._form_visible():
                return True
            time.sleep(.15)
        raise SafetyError("Jielong fill page did not appear after opening the normal entry")

    def submit(self):
        tab = self.browser.tab
        self.close_dropdowns()
        dialog = self.element_if_unique(tab, _DIALOG)
        if not dialog:
            raise SafetyError("Expected one visible Jielong form dialog before submit")
        consent = self.element_if_unique(dialog, "label.consent-checkbox")
        if not consent:
            for item in dialog.eles("css:label,.ant-checkbox-wrapper,[role=checkbox]", timeout=.3):
                if not item.states.is_displayed:
                    continue
                text = item.run_js(
                    "return ((this.innerText || '') + ' ' + (this.parentElement?.innerText || '')).replace(/\\s+/g,'');"
                ) or ""
                if "填答者协议" in text and "隐私协议" in text:
                    consent = item
                    break
        if not consent:
            raise SafetyError("Jielong consent checkbox was not found")
        if not consent.run_js("""
            const text = (this.parentElement?.innerText || this.innerText || '').replace(/\\s+/g, '');
            return text.includes('《填答者协议》') && text.includes('《隐私协议》');
        """):
            raise SafetyError("Jielong consent control could not be verified")
        checked = consent.run_js(
            "const i=this.querySelector('input[type=checkbox]'); return i ? i.checked : this.getAttribute('aria-checked')==='true';"
        )
        if not checked:
            if not consent.click(by_js=False, timeout=2):
                raise SafetyError("Jielong consent checkbox could not be clicked")
            deadline = time.monotonic() + 2
            while not checked and time.monotonic() < deadline:
                time.sleep(.1)
                checked = consent.run_js(
                    "const i=this.querySelector('input[type=checkbox]'); return i ? i.checked : this.getAttribute('aria-checked')==='true';"
                )
            if not checked:
                raise SafetyError("Jielong consent checkbox did not become checked")
        button = self.element_if_unique(dialog, self.profile["submit_selector"])
        if not button or "".join(button.text.split()) != "提交":
            raise SafetyError("Jielong submit button is missing or ambiguous")
        deadline = time.monotonic() + 2
        while not button.states.is_enabled and time.monotonic() < deadline:
            time.sleep(.1)
        if not button.states.is_enabled:
            raise SafetyError("Jielong submit button is disabled after required fields")
        if not button.click(by_js=False, timeout=2):
            raise SafetyError("Jielong submit button could not be clicked")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                if self.outcome() == "success":
                    return
            except Exception:
                # A redirect can invalidate the document briefly; the outer
                # flow performs the authoritative outcome check after submit.
                pass
            overlays = [
                item for item in tab.eles(f"css:{_DIALOG}", timeout=.1)
                if item.states.is_displayed and item != dialog
            ]
            if not overlays:
                time.sleep(.05)
                continue
            if len(overlays) != 1:
                raise SafetyError("Unexpected Jielong confirmation dialogs")
            box = overlays[0]
            text = box.run_js("return (this.innerText || '').replace(/\\s+/g, ' ').trim();") or ""
            if "提交" not in text:
                raise SafetyError(f"Unrecognized Jielong dialog after submit: {text[:200]}")
            buttons = [item for item in box.eles("css:button", timeout=.2) if item.states.is_displayed]
            confirm = next((item for item in buttons if "".join(item.text.split()) in ("确认", "确定", "确认提交", "确定提交")), None)
            cancel = next((item for item in buttons if "".join(item.text.split()) in ("取消", "再想想")), None)
            if not confirm or not cancel or not confirm.states.is_enabled:
                labels = [item.text.strip() for item in buttons]
                raise SafetyError(f"Jielong confirmation controls are not verified: {labels}")
            if not confirm.click(by_js=False, timeout=2):
                raise SafetyError("Jielong confirmation button could not be clicked")
            return

    def outcome(self):
        path = urlsplit(self.browser.url).path
        if path.rstrip("/").endswith("/submit-success"):
            return "success"
        if self.browser.js("""
            return [...document.querySelectorAll('[role=alert],[role=status],.ant-message-notice-content,.ant-result-title')]
                .some(e => e.getClientRects().length && (e.innerText || '').replace(/\\s/g,'').includes('提交成功'));
        """):
            return "success"
        return super().outcome()

    def _signature_field(self):
        tab = self.browser.tab
        dialog = self.element_if_unique(tab, _DIALOG)
        if not dialog:
            raise SafetyError('Open the Jielong test form with its normal fill button first')
        fields = [q for q in dialog.eles(f'css:{_FIELD}', timeout=.2) if q.states.is_displayed
                  and (title := q.ele('css:.form-item-title', timeout=.2))
                  and ''.join(title.text.split()) == '4.签名']
        if len(fields) != 1:
            raise SafetyError('Expected the registered Jielong signature question 4')
        return dialog, fields[0]

    def _signature_preview(self, field):
        return field.run_js('''
            const editor = this.querySelector('.esign-cpmp');
            const image = editor?.querySelector('.signature-end img.img');
            return !!(image?.getClientRects().length && image.complete && image.naturalWidth > 0
                && image.currentSrc.startsWith('https://') && !editor.querySelector('.signature-in canvas'));
        ''')

    def fields(self):
        form = super().fields()
        for field in form.fields:
            if field.kind != "signature":
                continue
            row = self.browser.tab.ele(f"css:{field.selector}", timeout=.2)
            field.populated = bool(row and self._signature_preview(row))
        return form

    def _write_test_signature(self, field, guard, *, mode, text, cursive):
        tab = self.browser.tab
        if self._signature_preview(field) or self.element_if_unique(field, '.signature-end'):
            raise SafetyError('Jielong already has a signature; existing content is left unchanged')

        guard()
        if not self.element_if_unique(field, '.esign-cpmp .signature-in canvas'):
            trigger = self.element_if_unique(field, '.esign-cpmp button.ant-btn-default')
            if (not trigger or ''.join(trigger.text.split()) != '点此签名' or not trigger.states.is_enabled
                    or not trigger.click(by_js=False, timeout=2)):
                raise SafetyError('Expected an empty Jielong signature field')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            guard()
            editor = self.element_if_unique(field, '.esign-cpmp')
            if editor and (canvas := self.element_if_unique(editor, '.signature-in canvas')):
                break
            time.sleep(.15)
        else:
            raise SafetyError('Jielong signature editor did not open')

        def guard_editor():
            guard()
            if (self.element_if_unique(field, '.esign-cpmp') != editor
                    or self.element_if_unique(editor, '.signature-in canvas') != canvas):
                raise SafetyError('Jielong signature editor changed')

        before = canvas.run_js("return this.toDataURL();")
        if mode == "line":
            draw_test_line(tab.actions, canvas, *canvas.rect.size, test_authorized=True)
        else:
            self.browser.draw_form_test_handwriting(
                'jielong', canvas, tab.actions, guard_editor, test_authorized=True,
                cursive=cursive, text=text, require_authorized_landing=False,
                fast=self.profile.get("test_handwriting_fast", True),
            )
        guard_editor()
        if canvas.run_js("return this.toDataURL();") in (None, "data:,", before):
            raise SafetyError('Jielong signature canvas did not change')
        save = self.element_if_unique(editor, 'button.ant-btn-primary')
        if not save or ''.join(save.text.split()) != '保存' or not save.states.is_enabled or not save.click(by_js=False, timeout=2):
            raise SafetyError('Jielong signature save button was not verified')
        return self.verify_signature_saved(guard, lambda: self._signature_preview(field), timeout=20)

    def fill_test_special(self, field, check, *, test_authorized):
        if (not test_authorized or field.kind != "signature"
                or not self.profile.get("synthetic_special_fields")
                or not self.profile.get("test_handwriting")):
            return False
        tab = self.browser.tab
        dialog = self.element_if_unique(tab, _DIALOG)
        row = tab.ele(f"css:{field.selector}", timeout=.5)
        if not dialog or not row or not row.states.is_displayed:
            raise SafetyError("Jielong signature field could not be located")

        def guard():
            check()
            if self.element_if_unique(tab, _DIALOG) != dialog or not row.states.is_displayed:
                raise SafetyError("Jielong form dialog changed")

        return self._write_test_signature(
            row, guard,
            mode=self.profile.get("test_signature_mode", "glyphs"),
            text=self.profile.get("test_signature_text", FORM_TEST_GLYPHS),
            cursive=self.profile.get("test_handwriting_cursive", True),
        )

    def verify_test_handwriting(self, check, *, test_authorized):
        def guard():
            check()
            self.guard_signature('jielong', test_authorized=test_authorized)
            if self.browser.url != _LANDING:
                raise SafetyError('Use the registered Jielong test page, not a different redirect')

        guard()
        tab = self.browser.tab
        dialog, field = self._signature_field()

        def guard_field():
            guard()
            if self.element_if_unique(tab, _DIALOG) != dialog or not field.states.is_displayed:
                raise SafetyError('Jielong form dialog changed')

        return self._write_test_signature(
            field, guard_field,
            mode="glyphs",
            text=FORM_TEST_GLYPHS,
            cursive=self.profile.get('test_handwriting_cursive', True),
        )
