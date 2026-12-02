"""Persistance des découvertes avant tout appel d'enrichissement."""

import sqlite3
from pathlib import Path
from typing import List, Optional

from jobscraper.models.job import JobOffer


class JobStore:
    """Conserve la fiche de liste et le dernier état enrichi séparément."""

    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute("""CREATE TABLE IF NOT EXISTS jobs (
                source TEXT NOT NULL,
                id TEXT NOT NULL,
                listing_json TEXT NOT NULL,
                job_json TEXT NOT NULL,
                PRIMARY KEY (source, id)
            )""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS discoveries (
                source TEXT NOT NULL,
                id TEXT NOT NULL,
                query TEXT NOT NULL,
                PRIMARY KEY (source, id, query)
            )""")
        self.connection.commit()

    def discover(self, job: JobOffer, query: str) -> None:
        """Valide la découverte sur disque avant que le réseau soit rappelé."""
        payload = job.model_dump_json()
        with self.connection:
            self.connection.execute(
                """INSERT INTO jobs VALUES (?, ?, ?, ?)
                   ON CONFLICT(source, id) DO UPDATE SET
                       listing_json = excluded.listing_json""",
                (job.source, job.id, payload, payload),
            )
            self.connection.execute(
                "INSERT OR IGNORE INTO discoveries VALUES (?, ?, ?)",
                (job.source, job.id, query),
            )

    def save(self, job: JobOffer) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE jobs SET job_json = ? WHERE source = ? AND id = ?",
                (job.model_dump_json(), job.source, job.id),
            )

    def get(self, source: str, job_id: str) -> Optional[JobOffer]:
        row = self.connection.execute(
            "SELECT job_json FROM jobs WHERE source = ? AND id = ?",
            (source, job_id),
        ).fetchone()
        return JobOffer.model_validate_json(row[0]) if row else None

    def all(self) -> List[JobOffer]:
        return [
            JobOffer.model_validate_json(row[0])
            for row in self.connection.execute("SELECT job_json FROM jobs")
        ]

    def close(self) -> None:
        self.connection.close()
