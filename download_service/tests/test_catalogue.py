from types import SimpleNamespace

import pytest
from astropy.table import Table
from fastapi import HTTPException

from api import download_catalogue as catalogue


def test_catalogue_escapes_adql_and_does_not_invent_sizes(monkeypatch):
    monkeypatch.setattr(
        catalogue,
        "get_api_settings",
        lambda: SimpleNamespace(
            DEFAULT_TAP_URL="https://tap.test", DEFAULT_OBSCORE_TABLE="ivoa.obscore"
        ),
    )
    queries = []

    class Tap:
        def __init__(self, *args):
            pass

        def connect(self, **kwargs):
            pass

        def query(self, query):
            queries.append(query)
            return None, SimpleNamespace(
                to_table=lambda: Table(
                    rows=[("a'b", "lfn:/data/file.fits", 123.4)],
                    names=["obs_id", "lfn", "access_estsize"],
                )
            )

    monkeypatch.setattr(catalogue, "Tap", Tap)
    monkeypatch.setattr(catalogue, "_tap_results_overflowed", lambda result: False)
    files = catalogue.load_files(["a'b", "missing"])
    assert "'a''b'" in queries[0]
    assert files[0]["size_bytes"] is None
    assert files[0]["checksum"] is None
    assert files[1] == {"obs_id": "missing"}
    monkeypatch.setattr(catalogue, "_tap_results_overflowed", lambda result: True)
    with pytest.raises(HTTPException) as error:
        catalogue.load_files(["a"])
    assert error.value.status_code == 503


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_basket_catalogue_checks_owner_and_ignores_browser_metadata(monkeypatch):
    import json

    import httpx
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from api.auth.deps import get_required_identity
    from api.basket import basket_router
    from api.db import get_async_session
    from api.db_base import Base
    from api.models import BasketGroup, SavedDataset

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        group = BasketGroup(
            user_sub="alice",
            name="science",
            saved_datasets=[
                SavedDataset(
                    user_sub="alice",
                    obs_id="42",
                    dataset_json=json.dumps({"lfn": "lfn:/private/injected"}),
                )
            ],
        )
        session.add(group)
        await session.commit()
        group_id = group.id
    identity = SimpleNamespace(sub="bob")
    queries = []

    def load(ids):
        queries.append(ids)
        return [{"obs_id": "42", "lfn": "lfn:/data/trusted.fits"}]

    monkeypatch.setattr(catalogue, "load_files", load)

    async def database():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(basket_router)
    app.dependency_overrides[get_async_session] = database
    app.dependency_overrides[get_required_identity] = lambda: identity
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="https://backend.test"
        ) as client:
            path = f"/api/basket/groups/{group_id}/download-catalogue"
            assert (await client.get(path)).status_code == 404
            assert queries == []
            identity.sub = "alice"
            response = await client.get(path)
            assert response.status_code == 200
            assert response.json()["files"][0]["lfn"] == "lfn:/data/trusted.fits"
            assert queries == [["42"]]
    finally:
        await engine.dispose()
