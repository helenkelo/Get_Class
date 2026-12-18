import time
from urllib.parse import urlsplit
from .base import DOMAdapter
from ..contracts import PageState
from ..safety import REPEAT_TESTS, SafetyError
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

    def start_session(self, restored, timeout, control):
        self.browser.open("https://i.jielong.com/login?redirectTo")
        if restored:
            # The login URL displays a QR even with saved cookies. Check the
            # actual protected form before accepting this session.
            return
        print("请在当前接龙标签页扫码，登录后将在同一标签页打开原链接", flush=True)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            parts = urlsplit(self.browser.url)
            if parts.hostname in ("i.jielong.com", "jielong.com") and parts.path == "/":
                return
            control.wait(.2)
        raise SafetyError("接龙扫码登录超时")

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

    def entry_labels(self):
        if REPEAT_TESTS.get("jielong") and self.profile.get("direct_authorization_url") == REPEAT_TESTS["jielong"]:
            return ["我要接龙", "继续填写"]
        return ["我要接龙"]

    def session_ready(self):
        if self.page_alert_state() is not None:
            return False
        return bool(self.browser.js("""
        return [...document.querySelectorAll('button,[role=button],a')].some(e =>
            e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
            && arguments[0].includes((e.innerText || '').replace(/\\s/g, ''))
        );
        """, self.entry_labels()) or self._form_visible())

    def enter_if_needed(self):
        if self._form_visible():
            return False
        matches = self.browser.tab.run_js(r"""
            return [...document.querySelectorAll('button,[role=button],a')].filter(e =>
                e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
                && arguments[0].labels.includes((e.innerText || '').replace(/\s/g, ''))
            );
        """, {"labels": self.entry_labels()})
        if not matches:
            return False
        if len(matches) != 1:
            raise SafetyError("Jielong fill entry is not unique")
        if getattr(self, "_entry_clicked", False):
            raise SafetyError("本次任务已点击接龙填写入口，保留现场供人工检查")
        self._entry_clicked = True
        if not matches[0].click(by_js=False, timeout=2):
            raise SafetyError("Jielong fill entry could not be opened")
        deadline = time.monotonic() + 6.5
        while time.monotonic() < deadline:
            if self._form_visible():
                return True
            if self.page_alert_state() is not None:
                return False
            time.sleep(.05)
        raise SafetyError("Jielong fill page did not appear after opening the normal entry")

    def _submit_dialog(self):
        dialog = self.element_if_unique(self.browser.tab, _DIALOG)
        if not dialog:
            raise SafetyError("Expected one visible Jielong form dialog before submit")
        return dialog

    def _consent_control(self, dialog):
        consent = dialog.run_js(r"""
            const matches = [...this.querySelectorAll('input[type=checkbox],[role=checkbox]')].filter(e => {
                if (e.getAttribute('role') === 'checkbox' && e.querySelector('input[type=checkbox]')) return false;
                const label = e.closest('label');
                const area = label?.parentElement || e.parentElement;
                const text = (area?.innerText || '').replace(/\s/g, '');
                const nativeInputs = area?.querySelectorAll('input[type=checkbox]').length;
                const ariaControls = area?.querySelectorAll('[role=checkbox]').length;
                return !!(label || e.hasAttribute('role')) &&
                    (label || e).getClientRects().length &&
                    nativeInputs <= 1 && ariaControls <= 1 &&
                    text.includes('填答者协议') && text.includes('隐私协议');
            });
            return matches.length === 1 ? matches[0] : null;
        """)
        if not consent:
            raise SafetyError("未找到唯一的接龙填答者协议及隐私协议复选框")
        return consent

    @staticmethod
    def _consent_checked(consent):
        return consent.run_js(
            "return this.matches('input[type=checkbox]') ? this.checked : this.getAttribute('aria-checked')==='true';"
        )

    def prepare_submit(self):
        self.close_dropdowns()
        consent = self._consent_control(self._submit_dialog())
        if not self._consent_checked(consent):
            if not consent.run_js("if (!this.isConnected || this.closest('[inert],[aria-disabled=true]') || this.disabled) return false; this.click(); return true;"):
                raise SafetyError("接龙协议复选框不可用")
            deadline = time.monotonic() + 2
            while not self._consent_checked(consent) and time.monotonic() < deadline:
                time.sleep(.05)
            if not self._consent_checked(consent):
                raise SafetyError("接龙协议勾选未通过回读")

    def submit(self):
        tab = self.browser.tab
        dialog = self._submit_dialog()
        if not self._consent_checked(self._consent_control(dialog)):
            raise SafetyError("接龙协议勾选状态已变化")
        button = self.element_if_unique(dialog, self.profile["submit_selector"])
        if not button or "".join(button.text.split()) != "提交":
            raise SafetyError("Jielong submit button is missing or ambiguous")
        deadline = time.monotonic() + 2
        while not button.states.is_enabled and time.monotonic() < deadline:
            time.sleep(.1)
        if not button.states.is_enabled:
            raise SafetyError("Jielong submit button is disabled after required fields")
        if not self.click_submit(button, by_js=False, timeout=2):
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
        current = urlsplit(self.browser.url)
        if current.scheme != "https" or current.hostname not in {"jielong.com", "i.jielong.com"}:
            return "unknown"
        if current.path.rstrip("/") == "/submit-success":
            self.receipt_marker = "接龙提交成功页"
            return "success"
        if self.browser.js("""
            return [...document.querySelectorAll('[role=alert],[role=status],.ant-message-notice-content,.ant-result-title')]
                .some(e => e.getClientRects().length && (e.innerText || '').replace(/\\s/g,'').includes('提交成功'));
        """):
            self.receipt_marker = "接龙页面提交成功提示"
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
