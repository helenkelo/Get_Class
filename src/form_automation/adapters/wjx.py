"""Wenjuanxing mobile web forms, using visible controls and native readback."""
import os
import re
from urllib.parse import urlsplit

from .base import DOMAdapter
from ..contracts import Choice, Field, Form, NavigationInProgress, PageState
from ..safety import SafetyError


class WjxAdapter(DOMAdapter):
    refresh_at_due = True
    defaults = {
        "submit_selector": "#ctlNext",
        "not_started_text": ["请到时再进入此页面"],
        "login_text": ["请先登录", "请先登陆", "微信登录后"],
        "closed_text": ["此问卷已结束", "已停止收集"],
        "security_text": ["请完成安全验证", "请完成下方验证"],
    }

    def open(self, url):
        self.original = url
        super().open(url)

    def state(self):
        if state := self.page_alert_state():
            return state
        if self.browser.url != self.original:
            raise SafetyError("问卷地址发生变化")
        if self.visible(".field[topic]"):
            return PageState.OPEN
        return PageState.UNKNOWN

    def fields(self):
        rows = self.browser.js("""
        return [...document.querySelectorAll('.field[topic]')].filter(e=>e.getClientRects().length).map(e=>{
            const title=e.querySelector('.topichtml')?.cloneNode(true);
            title?.querySelectorAll('.qtypetip').forEach(t=>t.remove());
            const key='q'+e.getAttribute('topic'), type=e.getAttribute('type');
            const kind=({'1':'text','2':'text','3':'single','4':'multi'})[type];
            const input=document.getElementById(key);
            const options=[...e.querySelectorAll('.ui-radio,.ui-checkbox')].filter(o=>o.getClientRects().length);
            const choices=options.map(o=>{
                const i=o.querySelector('input[type=radio],input[type=checkbox]');
                if(!i || i.disabled || i.hasAttribute('rel'))return null;
                return {label:o.querySelector('.label')?.innerText.trim(),selector:'#'+i.id};
            }).filter(Boolean);
            return {key,kind,label:title?.textContent.trim(),required:e.getAttribute('req')==='1'||!!e.querySelector('.req'),
                selector:kind==='text'?'#'+key:'#'+e.id,choices,
                editable:kind==='text'?!!input&&!input.disabled&&!input.readOnly:!!choices.length,
                populated:kind==='text'?!!input?.value:!!e.querySelector('input:checked')};
        });
        """)
        fields, issues = [], []
        for row in rows:
            options = row.pop("choices")
            if (not row.get("kind") or not row.get("label") or not row["editable"]
                    or not re.fullmatch(r"q\d+", row["key"])
                    or any(not c.get("label") for c in options)
                    or len({c["label"] for c in options}) != len(options)):
                issues.append(row["key"])
                continue
            fields.append(Field(**row, choices=[Choice(**c) for c in options]))
        return Form(fields, bool(fields) and not issues, issues)

    def preflight(self, decisions):
        mobiles = set(self.browser.js("""
            return [...document.querySelectorAll('[verify="手机"]')].map(e=>e.id);
        """))
        for decision in decisions:
            field = decision.field
            if field.required and not decision.matched:
                raise SafetyError(f"{field.key} 缺少唯一可用答案")
            if field.kind == "text" and decision.matched:
                mobile = field.selector.lstrip("#") in mobiles
                if mobile and not re.fullmatch(r"1[3-9]\d{9}", decision.value):
                    raise SafetyError(f"{field.key} 需要 11 位手机号")

    def fill(self, decision):
        if decision.field.kind == "text":
            return super().fill(decision)
        for choice in decision.field.choices:
            wanted = choice.label in decision.value
            if not wanted and decision.field.kind == "single":
                continue
            checked = self.browser.js("return document.querySelector(arguments[0]).checked;", choice.selector)
            if checked != wanted:
                self.browser.click(f'.label[for="{choice.selector[1:]}"]')

    def verify(self, decisions):
        issues = super().verify(decisions)
        issues.extend(self.browser.js("""
            return [...document.querySelectorAll('.field[topic]')].filter(e=>
                e.getClientRects().length && (e.querySelector('input[rel]:checked') ||
                [...e.querySelectorAll('.errorMessage')].some(n=>n.getClientRects().length&&n.innerText.trim()))
            ).map(e=>e.id);
        """))
        return issues

    def prepare_submit(self):
        if self.visible("#sensitiveInfoWrap") and not self.browser.js("return document.querySelector('#checkxiexi')?.checked;"):
            if (self.browser.url != self.original or (
                    self.profile.get("direct_authorization_url") != self.original
                    and os.environ.get("WJX_CONSENT_URL") != self.original)):
                raise SafetyError("该问卷需要单独确认填答者协议与隐私条款")
            self.browser.click('label[for="checkxiexi"]')
            if not self.browser.js("return document.querySelector('#checkxiexi')?.checked;"):
                raise SafetyError("协议勾选未能回读")
        if self.browser.url != self.original or not self.visible("#ctlNext"):
            raise SafetyError("问卷或提交按钮发生变化")

    def outcome(self):
        try:
            page = urlsplit(self.browser.url)
            if page.hostname not in ("www.wjx.top", "www.wjx.cn", "v.wjx.cn") or page.scheme != "https":
                return "unknown"
            if self.visible("#ctlNext"):
                return "unknown"
            text = self.browser.js("return document.body?.innerText || '';")
            for marker in ("您的答卷已经提交", "您的答卷已提交", "答卷提交成功", "提交答卷成功", "提交成功", "已成功提交"):
                if marker in text and ("/complete" in page.path.lower() or self.visible("#divdsc, #divComplete")):
                    self.receipt_marker = marker
                    return "success"
        except NavigationInProgress:
            pass
        return "unknown"
