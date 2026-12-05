"""Wall timestamps for humans; monotonic durations for accurate elapsed time."""
from datetime import datetime, timezone
import time


class TimingRecorder:
    def __init__(self, clock=time.perf_counter, wall=None):
        self.clock = clock
        self.wall = wall or (lambda: datetime.now(timezone.utc).isoformat())
        self.points = {}
        self.attempts = []
        self.mark("task_started")

    def mark(self, phase: str):
        point = (self.clock(), self.wall())
        if phase == "submit_started":
            self.attempts.append({"started": point[0]})
        if phase in ("submit_clicked", "submit_finished"):
            self.points[phase] = point
            if self.attempts:
                self.attempts[-1]["clicked" if phase == "submit_clicked" else "finished"] = point[0]
        else:
            self.points.setdefault(phase, point)

    def seconds(self, start: str, end: str):
        if start not in self.points or end not in self.points:
            return None
        return round(max(0, self.points[end][0]-self.points[start][0]), 6)

    def attempt_seconds(self, start, end):
        completed = [a[end]-a[start] for a in self.attempts if start in a and end in a]
        return round(sum(completed), 6) if completed else None

    def report(self) -> dict:
        task_seconds = self.seconds("task_started", "task_finished")
        manual_hold_seconds = self.seconds("manual_hold_started", "manual_hold_finished")
        if task_seconds is not None and manual_hold_seconds is not None:
            task_seconds = round(max(0, task_seconds - manual_hold_seconds), 6)
        return {
            "fill_started_at": self.points.get("fill_started", (None, None))[1],
            "submit_started_at": self.points.get("submit_started", (None, None))[1],
            "submit_finished_at": self.points.get("submit_finished", (None, None))[1],
            "fill_to_submit_seconds": self.seconds("fill_started", "submit_finished"),
            "submit_action_seconds": self.attempt_seconds("started", "clicked"),
            "result_wait_seconds": self.attempt_seconds("clicked", "finished"),
            "submit_attempts": len(self.attempts),
            "manual_hold_seconds": manual_hold_seconds,
            "task_seconds": task_seconds,
        }
