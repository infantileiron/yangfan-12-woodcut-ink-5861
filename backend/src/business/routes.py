from fastapi import APIRouter, HTTPException

from src.config.settings import Session
from src.constants.workflow import Stage
from src.services import runs

from .handoff import drift_checklist

router = APIRouter()


@router.get("/domain/proof-batch-drift/{run_id}", summary="查询印墨漂移批次与复测清单")
def read_drift(run_id: str):
    with Session() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能查询印墨漂移批次。")
        if run.kind == "pressure":
            return pressure_summary(run)
        return {"run_id": run.id, "batches": drift_checklist(run.result)}


def pressure_summary(run):
    return {
        "run_id": run.id,
        "kind": run.kind,
        "summary": run.result["summary"],
        "recommendations": run.result["recommendations"],
        "papers": run.result["papers"],
        "metrics": run.result["metrics"],
        "notes": run.result["notes"],
    }
