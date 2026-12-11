import sqlite3

from sqlalchemy import MetaData
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateTable

from app.domain.submission import SubmissionStatus
from app.infrastructure.database.attempt_models import AttemptModel
from app.infrastructure.database.submission_model import SubmissionModel


def upgrade_submission_status(connection: sqlite3.Connection) -> bool:
    """Update an existing submissions table to accept the timed_out status."""
    foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    connection.execute("PRAGMA foreign_keys=OFF")
    try:
        # Keep dependent level_progress rows and their submission links on rebuild.
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            schema = connection.execute(
                "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'submissions'"
            ).fetchone()
            if schema is None or f"'{SubmissionStatus.TIMED_OUT.value}'" in schema[0]:
                return False

            dependent_sql = connection.execute(
                "SELECT sql FROM sqlite_schema "
                "WHERE tbl_name = 'submissions' AND type IN ('index', 'trigger') "
                "AND sql IS NOT NULL"
            ).fetchall()

            metadata = MetaData()
            AttemptModel.__table__.to_metadata(metadata)
            updated_table = SubmissionModel.__table__.to_metadata(
                metadata, name="submissions_with_timeout"
            )
            connection.execute(str(CreateTable(updated_table).compile(dialect=dialect())))
            columns = ", ".join(column.name for column in updated_table.columns)
            connection.execute(
                f"INSERT INTO submissions_with_timeout ({columns}) "
                f"SELECT {columns} FROM submissions"
            )
            connection.execute("DROP TABLE submissions")
            connection.execute("ALTER TABLE submissions_with_timeout RENAME TO submissions")
            for (statement,) in dependent_sql:
                connection.execute(statement)

            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Submission status upgrade found a broken foreign key.")
        return True
    finally:
        if foreign_keys:
            connection.execute("PRAGMA foreign_keys=ON")
