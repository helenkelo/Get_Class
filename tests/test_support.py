import uuid
from form_automation.contracts import Choice, Field, Form, PageState


class TestBrowser:
    """Minimal browser port used only by automated tests."""

    def __init__(self, runtime):
        self.url = ""
        self.session_id = uuid.uuid4().hex
        self.values = {}
        self.submitted = False

    def open(self, url):
        self.url = url

    def refresh(self):
        pass

    def cookies(self):
        return []

    def restore_cookies(self, cookies):
        pass

    def close(self):
        pass


class TestAdapter:
    def __init__(self, browser, profile):
        self.browser, self.profile = browser, profile

    def open(self, url):
        self.browser.open(url)

    def login(self):
        return self.state()

    def state(self):
        return PageState.OPEN

    def fields(self):
        return Form([
            Field("name", "测试姓名", "text", True, "#name"),
            Field("college", "计算机学院", "single", True, "#college", [
                Choice("计算机学院", "#a"),
                Choice("软件学院", "#b"),
            ]),
        ], True)

    def fill(self, decision):
        self.browser.values[decision.field.key] = decision.value

    def verify(self, decisions):
        return [
            decision.field.label
            for decision in decisions
            if decision.matched and self.browser.values.get(decision.field.key) != decision.value
        ]

    def submit(self):
        self.browser.submitted = True

    def outcome(self):
        return "success" if self.browser.submitted else "unknown"

    def screenshot(self, path):
        raise NotImplementedError("Test browser has no screenshot")
