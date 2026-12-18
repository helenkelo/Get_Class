"""Task milestones in the configured time zone."""
from datetime import datetime, timezone


class TimingRecorder:
    def __init__(self, wall=None):
        self.wall = wall or (lambda: datetime.now(timezone.utc).isoformat())
        self.points = {}
        self.attempts = 0
        self.mark("task_started")

    def mark(self, phase: str):
        if phase == "submit_started":
            self.attempts += 1
        self.points.setdefault(phase, self.wall())

    def primary_click(self, click, **kwargs):
        # Record dispatch time, not the return from a possibly blocking navigation.
        if "primary_click" in self.points:
            raise RuntimeError("Duplicate submit click blocked")
        point = self.wall()
        if not click(**kwargs):
            return False
        self.points["primary_click"] = point
        return True

    def report(self) -> dict:
        return {
            "task_started_at": self.points.get("task_started"),
            "primary_click_at": self.points.get("primary_click"),
            "receipt_confirmed_at": self.points.get("receipt_confirmed"),
            "submit_attempts": self.attempts,
        }


def milestone_lines(timing: dict):
    for key, label, missing in (
        ("task_started_at", "任务开始", "未记录"),
        ("primary_click_at", "点击提交", "未点击"),
        ("receipt_confirmed_at", "回执确认", "未确认"),
    ):
        timestamp = timing.get(key)
        value = datetime.fromisoformat(timestamp).isoformat(sep=" ", timespec="milliseconds") if timestamp else missing
        yield f"{label}：{value}"
