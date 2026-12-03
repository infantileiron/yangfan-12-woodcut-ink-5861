from fastapi import Response

from src.business.pressure import pressure_columns
from src.business.profile import PROFILE
from src.config.settings import Session
from src.schemas.resources import dataset_view, review_view, run_view
from src.services import datasets, reviews, runs
from src.utils.csv_data import render_csv


def dataset_details(dataset_id):
    with Session() as db:
        return dataset_view(datasets.require(db, dataset_id), include_rows=True)


def dataset_csv(dataset_id):
    with Session() as db:
        dataset = datasets.require(db, dataset_id)
        keys = pressure_columns() if dataset.kind == "pressure" else [field["key"] for field in PROFILE["columns"]]
        contents = render_csv(dataset.rows, keys)
        return Response(contents, media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{dataset_id}-input.csv"',
        })


def run_details(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        result = run_view(run, include_result=True)
        review = reviews.lookup(db, run_id)
        result["review"] = review_view(review) if review else None
        dataset = datasets.require(db, run.dataset_id)
        newer = datasets.superseding(db, run, dataset)
        result["evidence"] = {
            "dataset_id": dataset.id,
            "checksum": dataset.checksum,
            "created_at": dataset_view(dataset)["created_at"],
            "superseded_by": newer.id if newer else None,
        }
        return result
