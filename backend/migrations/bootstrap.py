"""Schema for a fresh Compose volume, plus additive upgrade for existing volumes."""
from sqlalchemy import inspect, text

from src.models.account import Account
from src.models.audit import Event
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run

SCHEMA = (Account, Dataset, Run, Review, Event)

# 旧卷升级：只补新列，不重建表，已有数据保留原内容。
ADDITIONS = (
    ("datasets", "kind", "VARCHAR(20) NOT NULL DEFAULT 'proof'"),
    ("datasets", "scope", "JSON NULL"),
    ("runs", "kind", "VARCHAR(20) NOT NULL DEFAULT 'proof'"),
    ("reviews", "evidence_checksum", "VARCHAR(64) NULL"),
    ("reviews", "snapshot", "TEXT NULL"),
    ("reviews", "snapshot_name", "VARCHAR(120) NULL"),
)

INDEXES = (
    ("datasets", "ix_datasets_kind", "kind"),
    ("runs", "ix_runs_kind", "kind"),
)


def migrate(engine):
    tables = [model.__table__ for model in SCHEMA]
    Account.metadata.create_all(engine, tables=tables)
    existing = inspect(engine)
    names = set(existing.get_table_names())
    with engine.begin() as connection:
        for table, column, ddl in ADDITIONS:
            if table not in names:
                continue
            columns = {item["name"] for item in existing.get_columns(table)}
            if column not in columns:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        for table, name, column in INDEXES:
            if table not in names:
                continue
            indexes = {item["name"] for item in existing.get_indexes(table)}
            if name not in indexes:
                connection.execute(text(f"CREATE INDEX {name} ON {table} ({column})"))
