"""Classe de base abstraite pour tous les scrapers."""

from abc import ABC, abstractmethod
from pathlib import Path
from typing import AsyncIterator, Dict, Iterator, Optional

from loguru import logger
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from jobscraper.config import get_config
from jobscraper.models.job import JobOffer, JobStatus, SearchCriteria
from jobscraper.storage import JobStore
from jobscraper.utils.relevance import rank_jobs


def _is_retryable_fetch_error(exc: Exception) -> bool:
    """Ne répète que les erreurs réseau et les réponses HTTP temporaires."""
    import requests

    if not isinstance(exc, requests.RequestException):
        return False
    if not isinstance(exc, requests.HTTPError):
        return True
    response = exc.response
    return response is None or response.status_code in {408, 425, 429, 500, 502, 503, 504}


class BaseScraper(ABC):
    """Classe de base pour tous les scrapers d'offres d'emploi."""

    # Nom du scraper (à définir dans les sous-classes)
    name: str = "base"

    # URL de base du site
    base_url: str = ""
    enrich_by_default: bool = False

    def __init__(self, config: Optional[Dict] = None):
        """
        Initialise le scraper.

        Args:
            config: Configuration optionnelle du scraper
        """
        self.config = config or {}
        self._session = None
        self._store: Optional[JobStore] = None
        self._known_jobs: Dict[str, JobOffer] = {}
        logger.info(f"Scraper {self.name} initialisé")

    def search(self, criteria: SearchCriteria) -> Iterator[JobOffer]:
        """Découvre, persiste, fusionne puis enrichit et classe les offres."""
        if self._store is None:
            data_dir = Path(self.config.get("data_dir", get_config().data_dir))
            self._store = JobStore(data_dir / "jobs.sqlite3")
        self._known_jobs.clear()
        if hasattr(self, "_details_cache"):
            self._details_cache.clear()
        self.detail_failures = 0
        self.unavailable_jobs = 0
        discovered: Dict[str, JobOffer] = {}

        terms = list(
            dict.fromkeys(
                term.strip()
                for term in [criteria.title or "", *criteria.keywords]
                if term.strip()
            )
        ) or [""]
        exact_title = criteria.title.strip() if criteria.title else None
        # Les préférences sont évaluées après découverte : les métadonnées
        # déclarées par les sources sont souvent incomplètes ou contradictoires.
        for term in terms:
            query = criteria.model_copy(
                update={
                    "title": term if term == exact_title else None,
                    "keywords": [] if term == exact_title or not term else [term],
                    "experience_levels": [],
                    "contract_types": [],
                    "workplace_types": [],
                    "companies": [],
                    "exclude_companies": [],
                    "salary_min": None,
                }
            )
            for listing in self._search(query):
                self._store.discover(listing, term)
                if listing.id in discovered:
                    job = discovered[listing.id]
                    if term not in job.matched_queries:
                        job.matched_queries.append(term)
                    # Une autre requête peut livrer une carte plus complète.
                    for field in (
                        "description",
                        "contract_type",
                        "experience_level",
                        "posted_at",
                        "workplace_type",
                        "salary_min",
                    ):
                        if (
                            getattr(job, field) is None
                            and getattr(listing, field) is not None
                        ):
                            setattr(job, field, getattr(listing, field))
                    continue
                listing.matched_queries = [term] if term else []
                previous = self._store.get(listing.source, listing.id)
                if previous:
                    # Garder aussi les données acquises lors d'une recherche antérieure.
                    if len(previous.description or "") > len(listing.description or ""):
                        listing.description = previous.description
                    for field in (
                        "contract_type",
                        "experience_level",
                        "posted_at",
                        "workplace_type",
                        "salary_min",
                    ):
                        if getattr(listing, field) is None:
                            setattr(listing, field, getattr(previous, field))
                discovered[listing.id] = listing
                self._known_jobs[listing.id] = listing
                self._known_jobs[str(listing.url)] = listing

        jobs = []
        enrich = (
            self.enrich_by_default
            or self.config.get("enrich", False)
            or bool(criteria.experience_levels)
            or bool(criteria.contract_types)
            or bool(criteria.workplace_types)
            or criteria.exclude_over_100_applicants
        )
        for listing in discovered.values():
            job = (
                self.enrich_job(listing)
                if enrich and self.name != "adzuna"
                else listing
            )
            jobs.append(job)
        ranked = rank_jobs(jobs, criteria)
        for job in ranked:
            self._store.save(job)

        # Cette exclusion explicitement demandée ne supprime jamais la découverte.
        if criteria.exclude_over_100_applicants and self.name == "linkedin":
            ranked = [
                job
                for job in ranked
                if not self.is_over_100_application_activity(job.application_activity)
            ]
        yield from ranked[: criteria.max_results]

    @abstractmethod
    def _search(self, criteria: SearchCriteria) -> Iterator[JobOffer]:
        """Recherche une seule expression, sans enrichissement ni préférences."""
        pass

    def enrich_job(self, listing: JobOffer) -> JobOffer:
        """Préserve les données découvertes même si la fiche est inaccessible."""
        try:
            detailed = self.get_job_details(listing.id)
            if detailed is None:
                job = listing.model_copy(
                    update={
                        "status": JobStatus.RETRY_PENDING,
                        "enrichment_error": "Détails non récupérés",
                    }
                )
            else:
                updates = {
                    key: value
                    for key, value in detailed.model_dump().items()
                    if value is not None
                    and value != ""
                    and key
                    not in {
                        "id",
                        "source",
                        "url",
                        "scraped_at",
                        "matched_queries",
                        "relevance_score",
                        "experience_match",
                    }
                }
                for key in ("title", "company", "location"):
                    if updates.get(key) in (
                        "Unknown",
                        "Non spécifié",
                        "Entreprise confidentielle",
                    ):
                        updates.pop(key)
                updates["enrichment_error"] = detailed.enrichment_error
                job = listing.model_copy(update=updates)
        except Exception as exc:
            job = self._detail_error(listing, exc)
        if self._store:
            previous = self._store.get(listing.source, listing.id)
            if previous and job.status != JobStatus.VERIFIED:
                # Une panne ultérieure ne doit pas effacer une description déjà acquise.
                if len(previous.description or "") > len(job.description or ""):
                    job.description = previous.description
                for field in (
                    "contract_type",
                    "experience_level",
                    "posted_at",
                    "workplace_type",
                    "salary_min",
                ):
                    if getattr(job, field) is None:
                        setattr(job, field, getattr(previous, field))
            self._store.save(job)
        return job

    @staticmethod
    def _detail_error(listing: JobOffer, exc: Exception) -> JobOffer:
        import requests

        # tenacity encapsule l'erreur HTTP finale après épuisement des essais.
        cause = exc.last_attempt.exception() if hasattr(exc, "last_attempt") else exc
        response = getattr(cause, "response", None)
        status = JobStatus.PARTIAL
        if response is not None and response.status_code in (404, 410):
            status = JobStatus.UNAVAILABLE
        elif isinstance(cause, requests.RequestException):
            status = JobStatus.RETRY_PENDING
        return listing.model_copy(
            update={"status": status, "enrichment_error": str(cause)}
        )

    @abstractmethod
    def get_job_details(self, job_id: str) -> Optional[JobOffer]:
        """
        Récupère les détails complets d'une offre d'emploi.

        Args:
            job_id: Identifiant de l'offre

        Returns:
            JobOffer ou None si non trouvée
        """
        pass

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(_is_retryable_fetch_error),
        reraise=True,
    )
    def _fetch_page(self, url: str) -> str:
        """
        Récupère le contenu d'une page avec retry automatique.

        Args:
            url: URL de la page à récupérer

        Returns:
            Contenu HTML de la page
        """
        import requests

        headers = self._get_headers()
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        return response.text

    def _get_headers(self) -> dict:
        """
        Retourne les headers HTTP à utiliser pour les requêtes.

        Returns:
            Dictionnaire des headers
        """
        return {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        }

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.close()

    def close(self):
        """Ferme les ressources du scraper."""
        if self._session:
            self._session.close()
            self._session = None
        if self._store:
            self._store.close()
            self._store = None
        logger.info(f"Scraper {self.name} fermé")


class AsyncBaseScraper(BaseScraper):
    """Classe de base pour les scrapers asynchrones."""

    @abstractmethod
    async def search_async(self, criteria: SearchCriteria) -> AsyncIterator[JobOffer]:
        """
        Recherche asynchrone des offres d'emploi.

        Args:
            criteria: Critères de recherche

        Yields:
            JobOffer: Les offres d'emploi trouvées
        """
        pass

    @abstractmethod
    async def get_job_details_async(self, job_id: str) -> Optional[JobOffer]:
        """
        Récupère les détails d'une offre de manière asynchrone.

        Args:
            job_id: Identifiant de l'offre

        Returns:
            JobOffer ou None si non trouvée
        """
        pass

    async def __aenter__(self):
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close_async()

    async def close_async(self):
        """Ferme les ressources de manière asynchrone."""
        self.close()
