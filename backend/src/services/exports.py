from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Decision
from src.services import reviews, runs
from src.utils.csv_data import render_csv


def result_keys(kind="proof"):
    if kind == "pressure":
        return [column["key"] for column in PROFILE["pressure_result_columns"]]
    return [column["key"] for column in PROFILE["result_columns"]]


def download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        if not run.artifact:
            raise HTTPException(409, "计算完成后才能导出。")
        path = ARTIFACTS / run.artifact
        if not path.is_file():
            raise HTTPException(409, "找不到导出产物，请创建新的计算单。")
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=f"{run_id}-analysis.csv")


def signed_download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        review = reviews.lookup(db, run_id)
        if review is None or review.decision != Decision.APPROVE.value:
            raise HTTPException(409, "复核员签发后才能下载交接单。")
        if run.kind == "pressure":
            return _pressure_handoff(run, review, run_id)
        selected = set(review.samples)
        rows = [
            {**row, "reviewer": review.reviewer, "review_note": review.note}
            for row in run.result["rows"] if row["sample_id"] in selected
        ]
        contents = render_csv(rows, result_keys("proof") + ["reviewer", "review_note"], protect=True)
        return Response(
            "\ufeff" + contents,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
        )


def _pressure_handoff(run, review, run_id):
    """调压单签发后照原样留档：签发时的快照优先，样张编号随建议一起导出。"""
    if review.snapshot:
        contents = review.snapshot
    else:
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
        contents = render_csv(rows, reviews.PRESSURE_HANDOFF_KEYS, protect=True)
    return Response(
        "\ufeff" + contents,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
    )

