"""Lightweight in-process task queue with progress and cancellation."""
import threading

from db import new_task, update_task


class TaskManager:
    def __init__(self):
        self._events = {}
        self._lock = threading.Lock()

    def create(self, kind, total=0):
        task_id = new_task(kind, total)
        with self._lock:
            self._events[task_id] = threading.Event()
        return task_id

    def run(self, kind, worker, total=0):
        """worker(report, cancelled) where report(**kwargs) updates progress."""
        task_id = self.create(kind, total)

        def report(**kwargs):
            update_task(task_id, **kwargs)

        def cancelled():
            with self._lock:
                event = self._events.get(task_id)
            return bool(event and event.is_set())

        def wrapper():
            try:
                result = worker(report, cancelled)
                if cancelled():
                    update_task(task_id, status="cancelled", message="已取消")
                else:
                    update_task(
                        task_id,
                        status="done",
                        done=total or (result or {}).get("done"),
                        message=(result or {}).get("message", "完成"),
                        errors=(result or {}).get("errors", []),
                        result=(result or {}).get("results") or (result or {}).get("result"),
                    )
            except Exception as exc:
                update_task(task_id, status="failed", message=str(exc), errors=[str(exc)])

        threading.Thread(target=wrapper, daemon=True, name=f"task-{task_id}").start()
        return task_id

    def cancel(self, task_id):
        with self._lock:
            event = self._events.get(task_id)
        if event:
            event.set()
            return True
        return False


manager = TaskManager()
