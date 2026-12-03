from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.models.dataset import Dataset
from src.models.review import Review
from src.schemas.resources import review_view
from src.services import runs
from src.services.audit import record
from src.utils.csv_data import render_csv

PRESSURE_HANDOFF_KEYS = [
    "paper", "action", "baseline", "recommended", "sample_ids",
    "reference_sample_ids", "reasons", "reviewer", "review_note",
]


def lookup(db, run_id):
    return db.scalar(select(Review).where(Review.run_id == run_id))


def list_reviews():
    with Session() as db:
        return [review_view(review) for review in db.scalars(select(Review).order_by(Review.created_at.desc()))]


def _pressure_rows(run, review):
    rows = []
    for item in run.result["recommendations"]:
        rows.append({
            "paper": item["paper"],
            "action": item["action"],
            "baseline": item["baseline"] or "",
            "recommended": item["recommended"] or "",
            "sample_ids": " ".join(item["sample_ids"]),
            "reference_sample_ids": " ".join(item["reference_sample_ids"]),
            "reasons": " ".join(item["reasons"]),
            "reviewer": review.reviewer,
            "review_note": review.note,
        })
    return rows


def sign(run_id, body, reviewer):
    with Session.begin() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "计算成功后才能签审。")
        if lookup(db, run_id) is not None:
            raise HTTPException(409, "此计算单已有交接决定。")
        valid = {row["sample_id"] for row in run.result["rows"]}
        samples = list(dict.fromkeys(body.samples))
        if set(samples) - valid:
            raise HTTPException(422, "签审样本不属于这次计算。")
        if body.decision == Decision.APPROVE and not samples:
            if run.kind == "pressure":
                # 调压单按纸面签发，默认附上全部参与判定的样张编号。
                samples = sorted({
                    sample_id
                    for item in run.result["recommendations"]
                    for sample_id in item["sample_ids"]
                    if sample_id in valid
                })
                if not samples:
                    raise HTTPException(422, "签发至少需要一个参与判定的样张。")
            else:
                raise HTTPException(422, "签发至少需要勾选一条结果。")
        if run.kind == "pressure":
            newer = runs.latest_evidence(db, run)
            if newer is not None:
                raise HTTPException(
                    409,
                    f"已有更新的测量记录（数据版本 {newer.id}）。签发只认最新证据，请用最新版本重新计算。",
                )
            dataset = db.get(Dataset, run.dataset_id)
            review = Review(run_id=run_id, decision=body.decision.value, samples=samples, note=body.note,
                            reviewer=reviewer, evidence_checksum=dataset.checksum if dataset else None)
            db.add(review)
            db.flush()
            review.snapshot = render_csv(
                _pressure_rows(run, review), PRESSURE_HANDOFF_KEYS, protect=True
            )
            review.snapshot_name = f"{run_id}-handoff.csv"
        else:
            review = Review(run_id=run_id, decision=body.decision.value, samples=samples, note=body.note, reviewer=reviewer)
            db.add(review)
        record(db, reviewer, f"review_{body.decision.value}", run_id)
        try:
            db.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "此计算单已有交接决定。") from exc
        return review_view(review)
