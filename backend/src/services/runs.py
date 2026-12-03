import logging

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select

from src.business.profile import PROFILE
from src.config.settings import Session, redis
from src.constants.workflow import Stage
from src.models.dataset import Dataset
from src.models.run import Run
from src.schemas.resources import run_view
from src.services import datasets
from src.services.audit import record

WAKE_KEY = "workbench:wake"
logger = logging.getLogger(__name__)


def require(db, run_id):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "计算单不存在。")
    return run


def list_runs():
    with Session() as db:
        return [run_view(run) for run in db.scalars(select(Run).order_by(Run.created_at.desc(), Run.id.desc()))]


def _control(kind):
    if kind == "pressure":
        return PROFILE["pressure_parameter"]
    return PROFILE["parameter"]


def _wake(run_id):
    try:
        with redis.pipeline() as commands:
            commands.lpush(WAKE_KEY, run_id)
            commands.ltrim(WAKE_KEY, 0, 99)
            commands.execute()
    except RedisError:
        logger.warning("Redis wake signal failed for %s. Worker will poll the database.", run_id)


def submit(body, actor):
    control = _control(body.kind)
    if not control["min"] <= body.parameter <= control["max"]:
        raise HTTPException(422, f"「{control['label']}」超出允许范围。")
    with Session.begin() as db:
        dataset = datasets.require(db, body.dataset_id)
        if dataset.kind != body.kind:
            raise HTTPException(422, "数据版本类别与计算单不一致。")
        # 锁住数据版本行，串行化同一份证据的并发提交，重试不会多出建议。
        db.execute(select(Dataset.id).where(Dataset.id == body.dataset_id).with_for_update())
        existing = same_evidence(db, body.dataset_id, body.kind, body.parameter)
        if existing is not None:
            if existing.status == Stage.FAILED.value:
                existing.status = Stage.QUEUED.value
                existing.result = None
                existing.artifact = None
                existing.error = None
                existing.lease = None
                existing.attempts = 0
                existing.started_at = None
                existing.finished_at = None
                record(db, actor, "run_requeued", existing.id)
                response = {**run_view(existing), "reused": True, "retried": True}
                run_id = existing.id
            else:
                response = {**run_view(existing), "reused": True, "retried": False}
                run_id = None
        else:
            run = Run(dataset_id=body.dataset_id, kind=body.kind, label=body.label, parameter=body.parameter, actor=actor)
            db.add(run)
            db.flush()
            record(db, actor, "run_queued", run.id)
            response = {**run_view(run), "reused": False, "retried": False}
            run_id = run.id
    if run_id:
        _wake(run_id)
    return response


def same_evidence(db, dataset_id, kind, parameter):
    """同份证据、同一参数只保留一张计算单，重试不重复出建议。"""
    return db.scalar(
        select(Run).where(Run.dataset_id == dataset_id, Run.kind == kind, Run.parameter == parameter)
        .order_by(Run.created_at.desc(), Run.id.desc()).limit(1)
    )


def latest_evidence(db, run):
    """签发时用于确认计算单所用的是最新证据；有更新的同口径版本则返回它。"""
    dataset = db.get(Dataset, run.dataset_id)
    if dataset is None:
        return None
    latest = datasets.latest_for_scope(
        db, run.kind, dataset.scope or [row.get("paper") for row in dataset.rows], exclude=dataset.id
    )
    if latest is not None and latest.created_at >= dataset.created_at:
        return latest
    return None
