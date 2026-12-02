"""Régressions du rappel, de la persistance et du classement hors réseau."""

import csv
import json
import sqlite3
from io import StringIO
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from jobscraper.cli import save_jobs_csv, save_jobs_json
from jobscraper.models.job import (
    ContractType,
    ExperienceLevel,
    JobOffer,
    JobStatus,
    PreferenceMatch,
    SearchCriteria,
)
from jobscraper.scrapers.adzuna import AdzunaScraper
from jobscraper.scrapers.base import BaseScraper
from jobscraper.scrapers.francetravail import FranceTravailScraper
from jobscraper.scrapers.hellowork import HelloWorkScraper
from jobscraper.scrapers.linkedin import LinkedInScraper
from jobscraper.scrapers.wttj import WTTJScraper
from jobscraper.storage import JobStore
from jobscraper.utils.geocoding import france_travail_location
from jobscraper.utils.relevance import rank_jobs
from tests.test_hellowork import detail_page, listing_page
from tests.test_wttj import _detail_payload, _hit


def offer(identifier, level=None, **kwargs):
    return JobOffer(
        id=identifier,
        source="test",
        url=f"https://example.org/jobs/{identifier}",
        title="Développeur Java",
        company="ACME",
        location="Paris",
        experience_level=level,
        **kwargs,
    )


class MemoryScraper(BaseScraper):
    name = "test"
    enrich_by_default = True

    def _search(self, criteria):
        yield from []

    def get_job_details(self, job_id):
        return self._known_jobs[job_id]


def test_independent_queries_deduplicate_persist_before_details_and_rank(tmp_path):
    scraper = MemoryScraper({"data_dir": tmp_path})
    queries = []
    detail_ids = []

    def discover(criteria):
        queries.append(criteria)
        yield offer("shared")
        yield offer(criteria.keywords[0])

    def enrich(identifier):
        detail_ids.append(identifier)
        # Une autre connexion voit les découvertes avant le premier enrichissement.
        catalog = JobStore(tmp_path / "jobs.sqlite3")
        assert len(catalog.all()) == 3
        catalog.close()
        if identifier == "software engineer":
            raise requests.Timeout("timeout")
        return offer(
            identifier,
            ExperienceLevel.JUNIOR if identifier == "développeur" else None,
            description="Description complète",
            status=JobStatus.VERIFIED,
        )

    scraper._search = discover
    scraper.get_job_details = enrich
    with scraper:
        jobs = list(
            scraper.search(
                SearchCriteria(
                    keywords=["développeur", "software engineer", "développeur"],
                    experience_levels=[ExperienceLevel.JUNIOR],
                    contract_types=[ContractType.CDI],
                    max_results=2,
                )
            )
        )
        assert [q.keywords for q in queries] == [["développeur"], ["software engineer"]]
        assert all(not q.experience_levels and not q.contract_types for q in queries)
        assert detail_ids.count("shared") == 1
        assert jobs[0].id == "développeur"
        assert jobs[0].experience_match == PreferenceMatch.COMPATIBLE
        stored = {job.id: job for job in scraper._store.all()}
        assert len(stored) == 3
        assert stored["software engineer"].status == JobStatus.RETRY_PENDING
        assert stored["shared"].matched_queries == ["développeur", "software engineer"]
    with sqlite3.connect(tmp_path / "jobs.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM discoveries").fetchone()[0] == 4
        raw = json.loads(
            db.execute(
                "SELECT listing_json FROM jobs WHERE id = 'développeur'"
            ).fetchone()[0]
        )
        assert raw["description"] is None


@pytest.mark.parametrize(
    "scraper_class",
    [
        LinkedInScraper,
        HelloWorkScraper,
        FranceTravailScraper,
        AdzunaScraper,
        WTTJScraper,
    ],
)
def test_all_sources_run_every_expression_and_merge(
    scraper_class, tmp_path, monkeypatch
):
    scraper = scraper_class({"data_dir": tmp_path, "delay": 0})
    calls = []

    def single(criteria):
        calls.append(criteria.keywords)
        yield offer("same")

    monkeypatch.setattr(scraper, "_search", single)
    monkeypatch.setattr(
        scraper, "get_job_details", lambda identifier: scraper._known_jobs[identifier]
    )
    with scraper:
        jobs = list(
            scraper.search(SearchCriteria(keywords=["backend", "développeur C#"]))
        )
    assert calls == [["backend"], ["développeur C#"]]
    assert len(jobs) == 1
    assert jobs[0].matched_queries == ["backend", "développeur C#"]


def test_compatible_unknown_and_incompatible_are_all_ranked():
    jobs = [
        offer("senior", ExperienceLevel.SENIOR),
        offer("unknown"),
        offer("junior", ExperienceLevel.JUNIOR),
    ]
    ranked = rank_jobs(jobs, SearchCriteria(experience_levels=[ExperienceLevel.JUNIOR]))
    assert [job.id for job in ranked] == ["junior", "unknown", "senior"]
    assert [job.experience_match for job in ranked] == [
        PreferenceMatch.COMPATIBLE,
        PreferenceMatch.UNKNOWN,
        PreferenceMatch.INCOMPATIBLE,
    ]


def test_unrecognized_wttj_experience_keeps_the_offer():
    with WTTJScraper() as scraper:
        job = scraper._parse_hit(
            _hit("unknown", "Développeur Java", experience="unknown")
        )
    assert job is not None
    assert job.experience_level is None


def test_hellowork_unknown_experience_and_missing_description_are_kept(
    tmp_path, monkeypatch
):
    scraper = HelloWorkScraper({"delay": 0, "data_dir": tmp_path})
    payload = detail_page("Développeur Java", qualifications="", months=None)
    empty = json.loads(payload.split('application/ld+json">')[1].split("</script>")[0])
    empty["description"] = ""
    monkeypatch.setattr(
        scraper,
        "_fetch_page",
        Mock(
            side_effect=[
                listing_page([("1", "Développeur Java")]),
                '<script type="application/ld+json">' + json.dumps(empty) + "</script>",
            ]
        ),
    )
    with scraper:
        jobs = list(
            scraper.search(
                SearchCriteria(
                    experience_levels=[ExperienceLevel.JUNIOR],
                    max_results=1,
                )
            )
        )
    assert len(jobs) == 1
    assert jobs[0].status == JobStatus.PARTIAL
    assert jobs[0].experience_match == PreferenceMatch.UNKNOWN


@pytest.mark.parametrize(
    "failure, expected",
    [
        (requests.Timeout("timeout"), JobStatus.RETRY_PENDING),
        (requests.HTTPError(response=Mock(status_code=404)), JobStatus.UNAVAILABLE),
        (requests.HTTPError(response=Mock(status_code=503)), JobStatus.RETRY_PENDING),
    ],
)
def test_hellowork_network_failures_keep_listing(
    tmp_path, monkeypatch, failure, expected
):
    scraper = HelloWorkScraper({"delay": 0, "data_dir": tmp_path})
    monkeypatch.setattr(
        scraper,
        "_fetch_page",
        Mock(
            side_effect=[
                listing_page([("1", "Développeur Java")]),
                failure,
            ]
        ),
    )
    with scraper:
        jobs = list(scraper.search(SearchCriteria(max_results=1)))
    assert len(jobs) == 1
    assert jobs[0].status == expected
    assert jobs[0].title == "Développeur Java"


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("timeout", JobStatus.RETRY_PENDING),
        ("removed", JobStatus.UNAVAILABLE),
        ("archived", JobStatus.UNAVAILABLE),
        ("empty", JobStatus.PARTIAL),
        ("malformed", JobStatus.PARTIAL),
    ],
)
def test_wttj_enrichment_failures_keep_summary(tmp_path, monkeypatch, kind, expected):
    scraper = WTTJScraper({"delay": 0, "data_dir": tmp_path})
    monkeypatch.setattr(
        scraper,
        "_fetch_algolia",
        Mock(
            return_value={
                "hits": [_hit("1", "Développeur Java", summary="Résumé découvert")],
                "nbPages": 1,
            }
        ),
    )
    payload = _detail_payload("1")
    if kind == "archived":
        payload["job"]["status"] = "archived"
    if kind == "empty":
        payload["job"]["description"] = ""
    if kind == "malformed":
        payload = {}
    response = Mock(status_code=404 if kind == "removed" else 200)
    response.json.return_value = payload
    get = (
        Mock(side_effect=requests.Timeout("timeout"))
        if kind == "timeout"
        else Mock(return_value=response)
    )
    monkeypatch.setattr(scraper._session, "get", get)
    with scraper:
        jobs = list(scraper.search(SearchCriteria(max_results=1)))
        assert scraper._store.get("wttj", "wttj_1").status == expected
    assert jobs[0].status == expected
    assert jobs[0].description == "Résumé découvert"


def test_temporary_failure_can_be_retried_in_same_scraper(tmp_path, monkeypatch):
    with WTTJScraper({"delay": 0, "data_dir": tmp_path}) as scraper:
        job = scraper._parse_hit(_hit("1", "Développeur Java"))
        scraper._known_jobs[job.id] = job
        response = Mock(status_code=200)
        response.json.return_value = _detail_payload("1")
        monkeypatch.setattr(
            scraper._session, "get", Mock(side_effect=[requests.Timeout(), response])
        )
        assert scraper.get_job_details(job.id).status == JobStatus.RETRY_PENDING
        assert scraper.get_job_details(job.id).status == JobStatus.VERIFIED


def test_later_timeout_preserves_previous_full_description(tmp_path, monkeypatch):
    with WTTJScraper({"delay": 0, "data_dir": tmp_path}) as scraper:
        monkeypatch.setattr(
            scraper,
            "_fetch_algolia",
            Mock(
                return_value={
                    "hits": [_hit("1", "Développeur Java", summary="Résumé")],
                    "nbPages": 1,
                }
            ),
        )
        response = Mock(status_code=200)
        response.json.return_value = _detail_payload("1")
        monkeypatch.setattr(
            scraper._session, "get", Mock(side_effect=[response, requests.Timeout()])
        )
        original = list(scraper.search(SearchCriteria()))[0]
        retried = list(scraper.search(SearchCriteria()))[0]
        assert original.status == JobStatus.VERIFIED
        assert retried.status == JobStatus.RETRY_PENDING
        assert retried.description == original.description
        assert scraper._store.get("wttj", "wttj_1").description == original.description


def test_wttj_failed_query_does_not_block_following_queries(tmp_path, monkeypatch):
    with WTTJScraper({"delay": 0, "data_dir": tmp_path}) as scraper:
        fetch = Mock(
            side_effect=[
                requests.Timeout(),
                {
                    "hits": [_hit("1", "Backend")],
                    "nbPages": 1,
                },
            ]
        )
        monkeypatch.setattr(scraper, "_fetch_algolia", fetch)
        monkeypatch.setattr(
            scraper,
            "get_job_details",
            lambda identifier: scraper._known_jobs[identifier],
        )
        jobs = list(scraper.search(SearchCriteria(keywords=["Java", "backend"])))
    assert len(jobs) == 1
    assert jobs[0].matched_queries == ["backend"]
    assert [call.args[0] for call in fetch.call_args_list] == ["Java", "backend"]


def test_wttj_city_is_geographic_even_without_explicit_radius(tmp_path, monkeypatch):
    with WTTJScraper({"delay": 0, "data_dir": tmp_path}) as scraper:
        fetch = Mock(return_value={"hits": [], "nbPages": 1})
        monkeypatch.setattr(scraper, "_fetch_algolia", fetch)
        list(
            scraper.search(
                SearchCriteria(keywords=["développeur", "backend"], location="Paris")
            )
        )
    assert [call.args[0] for call in fetch.call_args_list] == ["développeur", "backend"]
    assert all(call.args[3] == (48.8566, 2.3522) for call in fetch.call_args_list)
    assert all(call.args[4] == 25000 for call in fetch.call_args_list)


def test_france_travail_uses_commune_and_adzuna_encodes_csharp():
    criteria = SearchCriteria(keywords=["développeur C#"], location="Paris")
    ft = parse_qs(urlsplit(FranceTravailScraper()._build_search_url(criteria)).query)
    assert ft["motsCles"] == ["développeur C#"]
    assert ft["lieux"] == ["75056C"]
    adzuna = AdzunaScraper({"app_id": "id", "app_key": "key"})
    params = parse_qs(urlsplit(adzuna._build_search_url(criteria, 1, 50)).query)
    assert params["what"] == ["développeur C#"]
    assert params["where"] == ["Paris"]


@pytest.mark.parametrize(
    "location, expected",
    [
        ("Île-de-France", "11R"),
        ("Auvergne-Rhône-Alpes", "84R"),
        ("75", "75D"),
        ("2A", "2AD"),
        ("75056C", "75056C"),
    ],
)
def test_france_travail_region_and_department_filters(location, expected):
    assert france_travail_location(location) == expected


def test_exports_contain_verification_and_relevance(tmp_path, capsys):
    job = rank_jobs(
        [offer("1")], SearchCriteria(experience_levels=[ExperienceLevel.JUNIOR])
    )[0]
    save_jobs_json([job], None)
    exported = json.loads(capsys.readouterr().out)[0]
    assert exported["status"] == "partial"
    assert exported["experience_match"] == "unknown"
    assert exported["relevance_score"] > 0
    save_jobs_csv([job], None)
    exported_csv = next(csv.DictReader(StringIO(capsys.readouterr().out)))
    assert exported_csv["status"] == "partial"
    assert exported_csv["experience_match"] == "unknown"
