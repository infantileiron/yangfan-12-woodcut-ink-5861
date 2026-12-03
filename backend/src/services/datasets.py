from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business.pressure import MIN_QUALIFIED, is_pressure_header, parse_pressure_csv
from src.business.profile import PROFILE
from src.config.settings import Session
from src.models.dataset import Dataset
from src.schemas.resources import dataset_view
from src.services.audit import record
from src.utils.csv_data import csv_header, digest, parse_csv


def require(db, dataset_id):
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(404, "数据版本不存在。")
    return dataset


def list_datasets():
    with Session() as db:
        return [dataset_view(row) for row in db.scalars(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()))]


def save_in(db, name, rows, author, kind="proof", scope=None, audit=True):
    scope = sorted(set(scope or []))
    checksum = digest(rows)
    existing = db.scalar(select(Dataset).where(Dataset.checksum == checksum))
    if existing is not None:
        return existing, False
    item = Dataset(name=name, checksum=checksum, rows=rows, kind=kind, scope=scope, author=author)
    try:
        with db.begin_nested():
            db.add(item)
            db.flush()
    except IntegrityError:
        existing = db.scalar(select(Dataset).where(Dataset.checksum == checksum).with_for_update())
        if existing is None:
            raise
        return existing, False
    if audit:
        record(db, author, "dataset_imported", item.id)
    return item, True


def _scope(rows):
    return {row["paper"] for row in rows}


def _fits(previous, rows):
    """补录只接受对已有样本的更正，或落在已有印版上的新样张。"""
    known_ids = {row["sample_id"] for row in previous.rows}
    known_plates = {(row["paper"], row["plate"]) for row in previous.rows if row.get("plate")}
    for row in rows:
        if row["sample_id"] in known_ids:
            continue
        if (row["paper"], row["plate"]) not in known_plates:
            return False
    return True


def _merge_late(db, rows):
    """晚到的补录 CSV 往往只带少量记录；合并到最近一份同口径版本上。

    只合并不带同纸合格样的补录文件；完整重导按新版本处理，避免已剔除的样张复活。
    """
    previous = latest_for_scope(db, "pressure", _scope(rows), exclude=None)
    if previous is None or not _fits(previous, rows):
        return rows, None
    merged = {row["sample_id"]: row for row in previous.rows}
    for row in rows:
        merged[row["sample_id"]] = row
    return list(merged.values()), previous


def ingest(name, contents, author, kind=None):
    try:
        detected = (kind or "").lower() or ("pressure" if is_pressure_header(csv_header(contents)) else "proof")
        if detected not in {"proof", "pressure"}:
            raise ValueError("数据类别应为 proof 或 pressure。")
        if detected == "pressure":
            rows = parse_pressure_csv(contents, PROFILE["columns"])
        else:
            rows = parse_csv(contents, PROFILE["columns"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with Session.begin() as db:
        based_on = None
        if detected == "pressure" and len([row for row in rows if row["role"] == "合格样"]) < MIN_QUALIFIED:
            # 只有不带同纸合格样的补录文件才视为晚到记录，合并到最近版本。
            rows, based_on = _merge_late(db, rows)
        item, created = save_in(db, name, rows, author, kind=detected, scope=_scope(rows))
        response = {**dataset_view(item), "kind": detected, "created": created}
        if based_on is not None and based_on.id != item.id and created:
            response["merged_from"] = based_on.id
        return response


def latest_for_scope(db, kind, scope, exclude=None):
    """同类别、纸面有交集的最新数据版本。"""
    scope = set(scope or [])
    candidates = db.scalars(
        select(Dataset).where(Dataset.kind == kind)
        .order_by(Dataset.created_at.desc(), Dataset.id.desc())
    )
    for item in candidates:
        if exclude is not None and item.id == exclude:
            continue
        if not scope or not item.scope or scope & set(item.scope):
            return item
    return None


def superseding(db, run, dataset):
    """比计算单所用版本更新的同口径证据存在时返回它，用于提示重算。"""
    latest = latest_for_scope(
        db, run.kind, dataset.scope or [row.get("paper") for row in dataset.rows], exclude=dataset.id
    )
    if latest is None:
        return None
    if latest.created_at >= dataset.created_at:
        return latest
    return None
