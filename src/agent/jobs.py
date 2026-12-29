"""Background job manager for Portfolio Copilot so turns survive screen-off / disconnects."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from src.agent.llm import run_agent_turn
from src.agent.tools import AgentToolExecutor
from src.portfolio.core import PortfolioDB


@dataclass
class AgentJob:
    job_id: str
    session_id: int
    user_message: str
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    status: str = "running"  # running | done | stopped | error
    events: list[dict[str, Any]] = field(default_factory=list)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    _notify: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task | None = None

    async def publish(self, ev: dict[str, Any]) -> None:
        async with self._notify:
            self.events.append(ev)
            self._notify.notify_all()

    async def finish(self, status: str) -> None:
        async with self._notify:
            self.status = status
            self.finished_at = time.time()
            self._notify.notify_all()

    async def subscribe(self, after: int = 0) -> AsyncIterator[tuple[int, dict[str, Any]]]:
        """Yield (event_index, event_dict) from `after` until the job completes."""
        idx = max(0, int(after))
        while True:
            async with self._notify:
                while idx >= len(self.events) and self.status == "running":
                    try:
                        await asyncio.wait_for(self._notify.wait(), timeout=15.0)
                    except asyncio.TimeoutError:
                        # Yield heartbeat comment handled by caller if needed, or loop
                        if self.status != "running":
                            break
                batch = list(self.events[idx:])
                done = self.status != "running"
            for ev in batch:
                yield idx, ev
                idx += 1
            if done and idx >= len(self.events):
                break


class AgentJobManager:
    """Tracks detached background Copilot jobs per chat session."""

    def __init__(self) -> None:
        self._by_session: dict[int, AgentJob] = {}
        self._by_id: dict[str, AgentJob] = {}

    def _prune(self) -> None:
        now = time.time()
        stale_ids = [
            jid for jid, j in self._by_id.items()
            if j.status != "running" and j.finished_at is not None and (now - j.finished_at) > 600
        ]
        for jid in stale_ids:
            j = self._by_id.pop(jid, None)
            if j and self._by_session.get(j.session_id) is j:
                self._by_session.pop(j.session_id, None)

    def get_active_job(self, session_id: int) -> AgentJob | None:
        self._prune()
        j = self._by_session.get(int(session_id))
        return j if (j is not None and j.status == "running") else None

    def get_latest_job(self, session_id: int) -> AgentJob | None:
        self._prune()
        return self._by_session.get(int(session_id))

    def start_job(
        self,
        session_id: int,
        user_message: str,
        db: PortfolioDB,
        executor: AgentToolExecutor,
    ) -> AgentJob:
        self._prune()
        existing = self.get_active_job(session_id)
        if existing is not None:
            return existing

        job = AgentJob(
            job_id=uuid.uuid4().hex[:12],
            session_id=int(session_id),
            user_message=user_message,
        )
        self._by_session[int(session_id)] = job
        self._by_id[job.job_id] = job

        async def _runner() -> None:
            final_status = "done"
            try:
                await job.publish({"type": "session", "session_id": int(session_id), "job_id": job.job_id})
                async for ev in run_agent_turn(
                    int(session_id),
                    user_message,
                    db,
                    executor,
                    cancel_event=job.cancel_event,
                ):
                    if ev.get("type") == "error":
                        final_status = "error"
                    await job.publish(ev)
                if job.cancel_event.is_set():
                    final_status = "stopped"
                    await job.publish({"type": "stopped", "message": "Stopped by user."})
            except asyncio.CancelledError:
                final_status = "stopped"
                await job.publish({"type": "stopped", "message": "Stopped by user."})
            except Exception as exc:
                final_status = "error"
                await job.publish({"type": "error", "message": str(exc)})
            finally:
                await job.finish(final_status)

        job.task = asyncio.create_task(_runner())
        return job

    def stop_job(self, session_id: int) -> bool:
        job = self.get_active_job(session_id)
        if job is None:
            return False
        job.cancel_event.set()
        return True
