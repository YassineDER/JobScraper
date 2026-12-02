"""Classement souple : compatible > inconnu > incompatible."""

import re
import unicodedata
from datetime import timezone
from typing import Iterable, List

from jobscraper.models.job import (
    JobOffer,
    JobStatus,
    PreferenceMatch,
    SearchCriteria,
    SortBy,
)


def normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9+#.]+", text))


def preference_match(value, expected) -> PreferenceMatch:
    if not expected or value is None:
        return PreferenceMatch.UNKNOWN
    return (
        PreferenceMatch.COMPATIBLE
        if value in expected
        else PreferenceMatch.INCOMPATIBLE
    )


def score_job(job: JobOffer, criteria: SearchCriteria) -> JobOffer:
    """Évalue les informations disponibles sans retirer aucune offre."""
    job.experience_match = preference_match(
        job.experience_level, criteria.experience_levels
    )
    weighted = []
    values = {
        PreferenceMatch.COMPATIBLE: 1.0,
        PreferenceMatch.UNKNOWN: 0.5,
        PreferenceMatch.INCOMPATIBLE: 0.0,
    }
    if criteria.experience_levels:
        weighted.append((4, values[job.experience_match]))
    if criteria.contract_types:
        weighted.append(
            (2, values[preference_match(job.contract_type, criteria.contract_types)])
        )
    if criteria.workplace_types:
        weighted.append(
            (2, values[preference_match(job.workplace_type, criteria.workplace_types)])
        )
    if criteria.salary_min is not None:
        weighted.append(
            (
                2,
                (
                    0.5
                    if job.salary_min is None
                    else float(job.salary_min >= criteria.salary_min)
                ),
            )
        )
    title = f" {normalize(job.title)} "
    if criteria.title:
        weighted.append((3, float(f" {normalize(criteria.title)} " in title)))
    if criteria.keywords:
        weighted.append(
            (
                2,
                float(
                    any(
                        f" {normalize(term)} " in title
                        for term in criteria.keywords
                        if term.strip()
                    )
                ),
            )
        )
    company = normalize(job.company)
    known_company = company not in {
        "",
        "unknown",
        "non specifie",
        "entreprise confidentielle",
    }
    if criteria.companies:
        weighted.append(
            (
                2,
                (
                    float(company in {normalize(c) for c in criteria.companies})
                    if known_company
                    else 0.5
                ),
            )
        )
    if criteria.exclude_companies:
        weighted.append(
            (
                2,
                (
                    float(
                        company
                        not in {normalize(c) for c in criteria.exclude_companies}
                    )
                    if known_company
                    else 0.5
                ),
            )
        )
    weighted.append(
        (
            1,
            {
                JobStatus.VERIFIED: 1.0,
                JobStatus.PARTIAL: 0.6,
                JobStatus.RETRY_PENDING: 0.3,
                JobStatus.UNAVAILABLE: 0.0,
            }[job.status],
        )
    )
    job.relevance_score = round(
        100
        * sum(weight * value for weight, value in weighted)
        / sum(weight for weight, _ in weighted),
        2,
    )
    return job


def rank_jobs(jobs: Iterable[JobOffer], criteria: SearchCriteria) -> List[JobOffer]:
    scored = [score_job(job, criteria) for job in jobs]

    def posted(job: JobOffer) -> float:
        value = job.posted_at
        if value is None:
            return float("-inf")
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()

    return sorted(
        scored,
        key=(
            (lambda job: (posted(job), job.relevance_score))
            if criteria.sort_by == SortBy.DATE
            else (lambda job: (job.relevance_score, posted(job)))
        ),
        reverse=True,
    )
