"""Chaque test utilise son propre catalogue, sans toucher aux découvertes locales."""

import pytest

from jobscraper import config


@pytest.fixture(autouse=True)
def isolated_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_config", config.Config(data_dir=tmp_path))
