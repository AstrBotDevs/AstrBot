from __future__ import annotations

import asyncio
import traceback
from datetime import UTC, datetime

from astrbot.core import logger
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle


class CronServiceError(Exception):
    pass


# Upper bound of delivery sessions per job, so one schedule cannot fan out
# into an unbounded number of agent runs.
_MAX_DELIVERY_SESSIONS = 20


class CronService:
    def __init__(self, core_lifecycle: AstrBotCoreLifecycle) -> None:
        self.core_lifecycle = core_lifecycle
        self._background_tasks: set[asyncio.Task] = set()

    def _get_cron_manager(self):
        cron_mgr = self.core_lifecycle.cron_manager
        if cron_mgr is None:
            raise CronServiceError("Cron manager not initialized")
        return cron_mgr

    @staticmethod
    def serialize_job(job) -> dict:
        data = job.model_dump() if hasattr(job, "model_dump") else job.__dict__
        for key in [
            "created_at",
            "updated_at",
            "last_run_at",
            "next_run_time",
            "interval_anchor_at",
        ]:
            value = data.get(key)
            if isinstance(value, datetime):
                if value.tzinfo is None:
                    value = value.replace(tzinfo=UTC)
                data[key] = value.isoformat()

        payload = data.get("payload") or {}
        data["note"] = payload.get("note") or data.get("description") or ""
        data["run_at"] = payload.get("run_at")
        data["run_once"] = data.get("run_once", False)
        sessions = CronService._normalize_delivery_sessions(payload.get("sessions"))
        if not sessions and payload.get("session"):
            sessions = [str(payload.get("session"))]
        data["sessions"] = sessions
        data.pop("status", None)
        return data

    async def list_jobs(self, job_type: str | None = None) -> list[dict]:
        try:
            cron_mgr = self._get_cron_manager()
            jobs = await cron_mgr.list_jobs(job_type)
            return [self.serialize_job(job) for job in jobs]
        except CronServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise CronServiceError(f"Failed to list jobs: {exc!s}") from exc

    async def create_job(self, payload: object) -> dict:
        try:
            cron_mgr = self._get_cron_manager()
            if not isinstance(payload, dict):
                raise CronServiceError("Invalid payload")

            name = payload.get("name") or "active_agent_task"
            cron_expression = str(payload.get("cron_expression") or "").strip() or None
            interval_seconds = payload.get("interval_seconds")
            note = payload.get("note") or payload.get("description") or name
            delivery_sessions = self._normalize_delivery_sessions(
                payload.get("sessions"), reject_oversized=True
            )
            if not delivery_sessions:
                session = str(payload.get("session") or "").strip()
                if session:
                    delivery_sessions = [session]
            session = delivery_sessions[0] if delivery_sessions else ""
            persona_id = payload.get("persona_id")
            provider_id = payload.get("provider_id")
            timezone_name = str(payload.get("timezone") or "").strip()
            if not timezone_name:
                timezone_name = str(
                    self.core_lifecycle.astrbot_config_mgr.get_conf(
                        session or None
                    ).get("timezone")
                    or ""
                ).strip()
            enabled = bool(payload.get("enabled", True))
            run_once = bool(payload.get("run_once", False))
            run_at = payload.get("run_at")

            if interval_seconds is not None and (run_once or cron_expression or run_at):
                raise CronServiceError(
                    "interval cannot be combined with cron or run_at"
                )
            if run_once and not run_at:
                raise CronServiceError("run_at is required when run_once=true")
            if (not run_once) and not cron_expression and interval_seconds is None:
                raise CronServiceError(
                    "cron_expression or interval_seconds is required when run_once=false"
                )
            if run_once and cron_expression:
                cron_expression = None

            run_at_dt = self._parse_optional_run_at(run_at)
            job_payload = {
                "session": delivery_sessions[0] if delivery_sessions else "",
                "sessions": delivery_sessions,
                "note": note,
                "persona_id": persona_id,
                "provider_id": provider_id,
                "run_at": run_at,
                "origin": "api",
            }

            job = await cron_mgr.add_active_job(
                name=name,
                cron_expression=cron_expression,
                payload=job_payload,
                description=note,
                timezone=timezone_name or None,
                enabled=enabled,
                run_once=run_once,
                run_at=run_at_dt,
                interval_seconds=interval_seconds,
            )
            return self.serialize_job(job)
        except CronServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise CronServiceError(f"Failed to create job: {exc!s}") from exc

    async def update_job(self, job_id: str, payload: object) -> dict:
        try:
            cron_mgr = self._get_cron_manager()
            if not isinstance(payload, dict):
                raise CronServiceError("Invalid payload")

            job = await cron_mgr.db.get_cron_job(job_id)
            if not job:
                raise CronServiceError("Job not found")

            updates = {}
            if "name" in payload:
                name = str(payload.get("name") or "").strip()
                if not name:
                    raise CronServiceError("name cannot be empty")
                updates["name"] = name

            if "enabled" in payload:
                updates["enabled"] = bool(payload.get("enabled"))

            if "timezone" in payload:
                timezone_name = payload.get("timezone")
                updates["timezone"] = str(timezone_name).strip() or None

            if job.job_type == "active_agent":
                self._merge_active_agent_updates(payload, updates)
            else:
                self._merge_generic_updates(payload, updates)

            updated_job = await cron_mgr.update_job(job_id, **updates)
            if not updated_job:
                raise CronServiceError("Job not found")
            return self.serialize_job(updated_job)
        except CronServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise CronServiceError(f"Failed to update job: {exc!s}") from exc

    async def delete_job(self, job_id: str) -> None:
        try:
            cron_mgr = self._get_cron_manager()
            await cron_mgr.delete_job(job_id)
        except CronServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise CronServiceError(f"Failed to delete job: {exc!s}") from exc

    async def run_job_now(self, job_id: str) -> None:
        try:
            cron_mgr = self._get_cron_manager()
            job = await cron_mgr.db.get_cron_job(job_id)
            if not job:
                raise CronServiceError("Job not found")
            task = asyncio.create_task(cron_mgr.run_job_now(job_id))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except CronServiceError:
            raise
        except Exception as exc:
            logger.error(traceback.format_exc())
            raise CronServiceError(f"Failed to run job: {exc!s}") from exc

    @staticmethod
    def _parse_optional_run_at(run_at: object) -> datetime | None:
        if not run_at:
            return None
        try:
            return datetime.fromisoformat(str(run_at))
        except Exception as exc:
            raise CronServiceError("run_at must be ISO datetime") from exc

    @staticmethod
    def _normalize_run_at_iso(run_at: object) -> str | None:
        if not run_at:
            return None
        try:
            return datetime.fromisoformat(str(run_at)).isoformat()
        except Exception as exc:
            raise CronServiceError("run_at must be ISO datetime") from exc

    def _merge_active_agent_updates(self, payload: dict, updates: dict) -> None:
        # The initial read identifies the job type only. The manager merges
        # these fields with the latest payload while holding its update lock.
        patch = (
            dict(payload["payload"]) if isinstance(payload.get("payload"), dict) else {}
        )
        if (
            "sessions" in payload
            or "session" in payload
            or "sessions" in patch
            or "session" in patch
        ):
            if "sessions" in payload:
                raw_sessions = payload.get("sessions")
            elif "session" in payload:
                session = str(payload.get("session") or "").strip()
                raw_sessions = [session] if session else []
            elif "sessions" in patch:
                raw_sessions = patch.get("sessions")
            else:
                session = str(patch.get("session") or "").strip()
                raw_sessions = [session] if session else []

            sessions = self._normalize_delivery_sessions(
                raw_sessions, reject_oversized=True
            )
            patch["sessions"] = sessions
            patch["session"] = sessions[0] if sessions else None

        if "note" in payload or "description" in payload:
            key = "note" if "note" in payload else "description"
            note = str(payload.get(key) or "").strip()
            if not note:
                raise CronServiceError(f"{key} cannot be empty")
            patch["note"] = note
            updates["description"] = note

        if "run_at" in payload or "run_at" in patch:
            patch["run_at"] = self._normalize_run_at_iso(
                payload.get("run_at", patch.get("run_at"))
            )
        if patch:
            updates["payload_patch"] = patch
        if "run_once" in payload:
            updates["run_once"] = bool(payload["run_once"])
        if "cron_expression" in payload:
            updates["cron_expression"] = (
                str(payload["cron_expression"] or "").strip() or None
            )
        if "interval_seconds" in payload:
            updates["interval_seconds"] = payload["interval_seconds"]

    @staticmethod
    def _normalize_delivery_sessions(
        raw: object, *, reject_oversized: bool = False
    ) -> list[str]:
        """Normalize the delivery sessions requested by an API caller.

        Args:
            raw: Raw sessions value from the request, expected to be a list.
            reject_oversized: Whether to reject instead of truncating excess targets.

        Returns:
            Stripped, de-duplicated session strings, capped at
            ``_MAX_DELIVERY_SESSIONS`` entries. Empty for invalid input.

        Raises:
            CronServiceError: If ``reject_oversized`` is true and more than
                ``_MAX_DELIVERY_SESSIONS`` unique targets are supplied.
        """
        sessions: list[str] = []
        if not isinstance(raw, list):
            return sessions
        for item in raw:
            text = str(item or "").strip()
            if not text or text in sessions:
                continue
            if len(sessions) >= _MAX_DELIVERY_SESSIONS:
                if reject_oversized:
                    raise CronServiceError(
                        f"At most {_MAX_DELIVERY_SESSIONS} delivery sessions are allowed."
                    )
                break
            sessions.append(text)
        return sessions

    @staticmethod
    def _merge_generic_updates(payload: dict, updates: dict) -> None:
        if payload.get("interval_seconds") is not None:
            raise CronServiceError("interval_seconds is not supported for basic jobs")

        if "cron_expression" in payload:
            cron_expression = str(payload.get("cron_expression") or "").strip()
            if not cron_expression:
                raise CronServiceError("cron_expression cannot be empty")
            updates["cron_expression"] = cron_expression

        if "description" in payload:
            description = str(payload.get("description") or "").strip()
            updates["description"] = description or None
