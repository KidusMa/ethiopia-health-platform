import pytest

from ethhealth import config

TEST_KEY = "test-key-0123456789abcdef"


@pytest.fixture
def lake(tmp_path, monkeypatch):
    """Isolated lake + settings for one test, with a PII key set."""
    monkeypatch.setenv("ETHHEALTH_LAKE_ROOT", str(tmp_path / "lake"))
    monkeypatch.setenv("ETHHEALTH_PII_HMAC_KEY", TEST_KEY)
    config.get_settings.cache_clear()
    config.get_sources.cache_clear()
    yield tmp_path
    config.get_settings.cache_clear()
    config.get_sources.cache_clear()


@pytest.fixture
def land(lake):
    """land(system, entity, rows, key) -> writes rows to Bronze as one ingestion run."""
    from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun

    writer = BronzeWriter(config.get_settings())

    def _land(system, entity, rows, key, updated="updated_at"):
        run = IngestionRun(system, entity)
        writer.write(run, rows, key=lambda r: str(r.get(key)), updated_at=lambda r: r.get(updated))
        writer.finish(run)
        return run

    return _land


@pytest.fixture
def silver(lake):
    from ethhealth.silver.catalog import Silver

    return Silver(config.get_settings(), config.get_sources())
