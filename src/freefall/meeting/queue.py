"""Append-only persistent action queue with a 2-worker execution pool."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from .config import MeetingConfig
from .dispatch import dispatch_coding, dispatch_jira, write_email_draft, write_jira_draft
from .events import EventBus
from .safety import SafetyChecker

log = logging.getLogger(__name__)

ActionKind = Literal["coding", "jira", "email", "note"]
ActionState = Literal["proposed", "approved", "running", "done", "failed", "rejected", "draft_ready"]


@dataclass
class ActionItem:
    id: int
    kind: ActionKind
    title: str
    details: str
    state: ActionState = "proposed"
    owner: str | None = None
    to: list[str] | None = None
    from_command: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0
    draft_path: str | None = None
    log_path: str | None = None
    worktree_path: str | None = None
    branch: str | None = None
    output: str | None = None
    error: str | None = None
    safety_verdict: str | None = None
    safety_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ActionQueue:
    """Thread-safe action queue persisted as append-only `actions.jsonl`."""

    def __init__(
        self,
        session_dir: str | Path,
        *,
        config: MeetingConfig | None = None,
        event_bus: EventBus | None = None,
        safety_checker: SafetyChecker | None = None,
        runner: Callable[[ActionItem], Any] | None = None,
        on_action_created: Callable[[ActionItem], None] | None = None,
        coding_cli_binary: str | None = None,
        max_workers: int = 2,
    ):
        self.session_dir = Path(session_dir).expanduser()
        self.session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.session_dir, 0o700)
        self.journal_path = self.session_dir / "actions.jsonl"

        self.config = config or MeetingConfig()
        self.event_bus = event_bus
        self.safety_checker = (
            safety_checker
            if safety_checker is not None
            else SafetyChecker(
                llm_base_url=self.config.llm_base_url,
                reviewer_model=self.config.reviewer_model,
                llm_key=self.config.resolve_llm_key(),
                coding_repo=self.config.coding_repo,
                event_bus=event_bus,
                reasoning_effort=self.config.reasoning_effort,
            )
        )
        self._custom_runner = runner
        self._on_action_created = on_action_created
        self._coding_cli_binary = coding_cli_binary

        self._lock = threading.RLock()
        self._idle_cond = threading.Condition(self._lock)
        self._in_flight = 0
        self._next_id = 0
        self._actions: dict[int, ActionItem] = {}
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="meeting-worker")

        self._reload()

    def _append_journal(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        fd = os.open(self.journal_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
        os.chmod(self.journal_path, 0o600)

    def _reload(self) -> None:
        if not self.journal_path.is_file():
            return
        with self._lock:
            for raw in self.journal_path.read_text(encoding="utf-8").splitlines():
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                op = rec.get("op")
                if op == "create":
                    data = rec.get("action")
                    if isinstance(data, dict) and isinstance(data.get("id"), int):
                        item = ActionItem(**data)
                        self._actions[item.id] = item
                        self._next_id = max(self._next_id, item.id)
                elif op == "update":
                    aid = rec.get("id")
                    fields = rec.get("fields")
                    if isinstance(aid, int) and aid in self._actions and isinstance(fields, dict):
                        item = self._actions[aid]
                        for k, v in fields.items():
                            if hasattr(item, k):
                                setattr(item, k, v)
                elif op == "safety":
                    aid = rec.get("id")
                    if isinstance(aid, int) and aid in self._actions:
                        item = self._actions[aid]
                        item.safety_verdict = rec.get("verdict")
                        item.safety_reason = rec.get("reason")

    def _emit_action(self, item: ActionItem) -> None:
        if self.event_bus is not None:
            self.event_bus.publish("action", item.to_dict())

    def _emit_activity(self, state: str, detail: str = "") -> None:
        if self.event_bus is not None:
            self.event_bus.publish("activity", {"state": state, "detail": detail})

    def _update_locked(self, item: ActionItem, **changes: Any) -> None:
        changes["updated_at"] = time.time()
        for k, v in changes.items():
            setattr(item, k, v)
        self._append_journal({"op": "update", "id": item.id, "fields": changes})
        self._emit_action(item)

    def propose(
        self,
        kind: ActionKind,
        title: str,
        details: str = "",
        *,
        owner: str | None = None,
        to: list[str] | None = None,
        from_command: bool = False,
    ) -> ActionItem:
        now = time.time()
        with self._lock:
            self._next_id += 1
            item = ActionItem(
                id=self._next_id,
                kind=kind,
                title=title.strip(),
                details=(details or "").strip(),
                state="proposed",
                owner=owner,
                to=list(to) if to else None,
                from_command=from_command,
                created_at=now,
                updated_at=now,
            )
            self._actions[item.id] = item
            self._append_journal({"op": "create", "action": item.to_dict()})

        # Run safety evaluation outside the queue lock (reviewer may do local HTTP).
        decision = self.safety_checker.evaluate(
            action_id=item.id,
            kind=item.kind,
            title=item.title,
            details=item.details,
        )

        auto_approve = False
        with self._lock:
            self._append_journal(
                {
                    "op": "safety",
                    "id": item.id,
                    "ts": time.time(),
                    **decision.to_dict(),
                }
            )
            item.safety_verdict = decision.verdict
            item.safety_reason = decision.reason

            if decision.verdict == "refuse":
                self._update_locked(
                    item,
                    state="rejected",
                    error=decision.reason,
                    safety_verdict=decision.verdict,
                    safety_reason=decision.reason,
                )
            elif item.kind == "note":
                self._update_locked(
                    item,
                    state="done",
                    safety_verdict=decision.verdict,
                    safety_reason=decision.reason,
                )
            elif item.kind == "jira" and self._custom_runner is None:
                draft = write_jira_draft(
                    self.session_dir,
                    item.id,
                    item.title,
                    item.details,
                    project=self.config.jira_project,
                    owner=item.owner,
                )
                self._update_locked(
                    item,
                    state="draft_ready",
                    draft_path=str(draft),
                    safety_verdict=decision.verdict,
                    safety_reason=decision.reason,
                )
            elif item.kind == "email" and self._custom_runner is None:
                draft = write_email_draft(
                    self.session_dir,
                    item.id,
                    item.title,
                    item.details,
                    to=item.to,
                )
                self._update_locked(
                    item,
                    state="draft_ready",
                    draft_path=str(draft),
                    safety_verdict=decision.verdict,
                    safety_reason=decision.reason,
                )
            else:
                self._update_locked(
                    item,
                    safety_verdict=decision.verdict,
                    safety_reason=decision.reason,
                )
                if item.kind == "coding" and self.config.auto_start_coding and decision.verdict == "allow":
                    auto_approve = True

        if self._on_action_created is not None:
            try:
                self._on_action_created(item)
            except Exception as exc:
                log.warning("on_action_created hook failed: %s", exc)

        if auto_approve:
            self.approve(item.id, by_user=False)

        return item

    def approve(self, action_id: int, *, by_user: bool = True) -> ActionItem:
        with self._lock:
            item = self._actions.get(action_id)
            if item is None:
                raise KeyError(f"unknown action #{action_id}")
            if item.safety_verdict == "refuse":
                raise PermissionError(item.safety_reason or "refused by safety")
            if item.state not in ("proposed", "draft_ready"):
                raise ValueError(f"action #{action_id} cannot be approved from state {item.state!r}")
            if not by_user and item.safety_verdict == "escalate":
                return item

            # Email drafts are opened locally by the laptop client after approval.
            if item.kind == "email" and self._custom_runner is None:
                self._update_locked(item, state="approved")
                return item

            # Jira without a configured command stays draft_ready and runs nothing.
            if item.kind == "jira" and self._custom_runner is None and not self.config.jira_command:
                return item

            self._update_locked(item, state="approved")
            self._in_flight += 1

        self._pool.submit(self._execute_worker, action_id)
        return item

    def _execute_worker(self, action_id: int) -> None:
        try:
            with self._lock:
                item = self._actions[action_id]
                self._update_locked(item, state="running")
            self._emit_activity("running", f"running action #{action_id}: {item.title}")

            if self._custom_runner is not None:
                self._custom_runner(item)
                with self._lock:
                    self._update_locked(item, state="done")
            elif item.kind == "coding":
                res = dispatch_coding(
                    self.session_dir,
                    item.id,
                    item.title,
                    item.details,
                    coding_cli=self.config.coding_cli,
                    coding_repo=self.config.coding_repo,
                    cli_binary=self._coding_cli_binary,
                )
                with self._lock:
                    self._update_locked(
                        item,
                        state="done",
                        branch=res["branch"],
                        worktree_path=res["worktree"],
                        log_path=res["log"],
                    )
            elif item.kind == "jira":
                res = dispatch_jira(
                    self.session_dir,
                    item.id,
                    item.title,
                    item.details,
                    jira_command=self.config.jira_command,
                    project=self.config.jira_project,
                )
                with self._lock:
                    self._update_locked(
                        item,
                        state="done" if res.get("status") == "done" else "draft_ready",
                        log_path=res.get("log"),
                        output=res.get("output") or None,
                    )
            else:
                with self._lock:
                    self._update_locked(item, state="done")
        except Exception as exc:
            log.warning("action #%s failed: %s", action_id, exc)
            with self._lock:
                item = self._actions[action_id]
                self._update_locked(item, state="failed", error=str(exc))
        finally:
            self._emit_activity("idle", "")
            with self._idle_cond:
                self._in_flight = max(0, self._in_flight - 1)
                if self._in_flight == 0:
                    self._idle_cond.notify_all()

    def reject(self, action_id: int, *, reason: str | None = None) -> ActionItem:
        with self._lock:
            item = self._actions.get(action_id)
            if item is None:
                raise KeyError(f"unknown action #{action_id}")
            if item.state not in ("proposed", "draft_ready"):
                raise ValueError(f"action #{action_id} cannot be rejected from state {item.state!r}")
            changes: dict[str, Any] = {"state": "rejected"}
            if reason:
                changes["error"] = reason
            self._update_locked(item, **changes)
            return item

    def edit(
        self,
        action_id: int,
        *,
        title: str | None = None,
        details: str | None = None,
        to: list[str] | None = None,
    ) -> ActionItem:
        """Edit a waiting action's title, details, or recipients, re-running the safety check."""
        with self._lock:
            item = self._actions.get(action_id)
            if item is None:
                raise KeyError(f"unknown action #{action_id}")
            if item.state not in ("proposed", "draft_ready"):
                raise ValueError(f"action #{action_id} cannot be edited from state {item.state!r}")
            new_title = item.title if title is None else title.strip()
            if not new_title:
                raise ValueError("action title cannot be empty")
            new_details = item.details if details is None else details.strip()
            new_to = item.to if to is None else ([addr.strip() for addr in to if addr.strip()] or None)
            kind = item.kind
            owner = item.owner

        decision = self.safety_checker.evaluate(
            action_id=action_id,
            kind=kind,
            title=new_title,
            details=new_details,
        )

        with self._lock:
            item = self._actions[action_id]
            if item.state not in ("proposed", "draft_ready"):
                raise ValueError(f"action #{action_id} cannot be edited from state {item.state!r}")
            self._append_journal(
                {
                    "op": "safety",
                    "id": item.id,
                    "ts": time.time(),
                    **decision.to_dict(),
                }
            )
            changes: dict[str, Any] = {
                "title": new_title,
                "details": new_details,
                "to": new_to,
                "safety_verdict": decision.verdict,
                "safety_reason": decision.reason,
            }
            if decision.verdict == "refuse":
                changes["state"] = "rejected"
                changes["error"] = decision.reason
            else:
                changes["error"] = None
                if kind == "jira" and self._custom_runner is None:
                    draft = write_jira_draft(
                        self.session_dir,
                        item.id,
                        new_title,
                        new_details,
                        project=self.config.jira_project,
                        owner=owner,
                    )
                    changes["draft_path"] = str(draft)
                elif kind == "email" and self._custom_runner is None:
                    draft = write_email_draft(
                        self.session_dir,
                        item.id,
                        new_title,
                        new_details,
                        to=new_to,
                    )
                    changes["draft_path"] = str(draft)
            self._update_locked(item, **changes)
            return item

    def mark_done(self, action_id: int) -> ActionItem:
        with self._lock:
            item = self._actions.get(action_id)
            if item is None:
                raise KeyError(f"unknown action #{action_id}")
            if item.state not in ("approved", "running", "draft_ready"):
                raise ValueError(f"action #{action_id} cannot be marked done from state {item.state!r}")
            self._update_locked(item, state="done")
            return item

    def get(self, action_id: int) -> ActionItem | None:
        with self._lock:
            return self._actions.get(action_id)

    def list_actions(self, *, newest_first: bool = True) -> list[ActionItem]:
        with self._lock:
            items = list(self._actions.values())
        items.sort(key=lambda a: a.id, reverse=newest_first)
        return items

    def newest_waiting(self) -> ActionItem | None:
        with self._lock:
            waiting = [a for a in self._actions.values() if a.state in ("proposed", "draft_ready")]
        if not waiting:
            return None
        return max(waiting, key=lambda a: a.id)

    def active_workers(self) -> int:
        with self._lock:
            return self._in_flight

    def is_idle(self) -> bool:
        with self._lock:
            return self._in_flight == 0

    def wait_idle(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._idle_cond:
            while self._in_flight > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle_cond.wait(timeout=remaining)
            return True

    def shutdown(self, *, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait)
