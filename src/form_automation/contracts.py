from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class NavigationInProgress(RuntimeError):
    """The browser document changed during an operation; do not replay mutations."""


class PageState(StrEnum):
    LOGIN = "login_required"
    BLOCKED = "security_blocked"
    NOT_STARTED_VISIBLE = "not_started_visible"
    NOT_STARTED_HIDDEN = "not_started_hidden"
    OPEN = "open"
    CLOSED = "closed"
    MANUAL = "manual_required"
    UNKNOWN = "unknown"


class ResultState(StrEnum):
    INSPECTED = "inspected"
    FILLED = "filled"
    SUCCESS = "success"
    NEEDS_INPUT = "needs_input"
    BLOCKED = "blocked"
    FAILED = "failed"
    UNKNOWN = "submission_unknown"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


@dataclass
class Choice:
    label: str
    selector: str
    value: str = ""


@dataclass
class Field:
    key: str
    label: str
    kind: str
    required: bool | None
    selector: str
    choices: list[Choice] = field(default_factory=list)
    editable: bool = True
    populated: bool = False


@dataclass
class Form:
    fields: list[Field]
    complete: bool
    issues: list[str] = field(default_factory=list)


@dataclass
class Decision:
    field: Field
    value: Any = None
    strategy: str = "missing"
    reason: str = "No configured answer"

    @property
    def matched(self) -> bool:
        return self.strategy != "missing"


@dataclass
class TaskResult:
    task_id: str
    status: str
    reason: str
    page_state: str = ""
    fields: int = 0
    evidence: list[str] = field(default_factory=list)
    timing: dict = field(default_factory=dict)
    inspection: list[dict] = field(default_factory=list)
    manual_handoff: bool = False


class BrowserPort(Protocol):
    @property
    def url(self) -> str: ...
    def open(self, url: str) -> None: ...
    def refresh(self) -> None: ...
    def js(self, script: str, *args: Any) -> Any: ...
    def input(self, selector: str, value: str) -> None: ...
    def choose(self, selector: str, checked: bool) -> None: ...
    def select(self, selector: str, values: list[str]) -> None: ...
    def click(self, selector: str) -> None: ...
    def evidence(self, path: str) -> str: ...


class PlatformAdapter(Protocol):
    def login(self) -> PageState: ...
    def open(self, url: str) -> None: ...
    def state(self) -> PageState: ...
    def fields(self) -> Form: ...
    def fill(self, decision: Decision) -> None: ...
    def verify(self, decisions: list[Decision]) -> list[str]: ...
    def submit(self) -> None: ...
    def outcome(self) -> str: ...
    def screenshot(self, path: str) -> str: ...
