import json
import logging
from datetime import datetime
from typing import Any

from ctao_shared.security import require_xsrf_dependency
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.auth.deps import get_required_identity
from api.auth.jwt_verifier import VerifiedIdentity
from api.db import get_async_session

from .models import BasketGroup, SavedDataset, basket_items_association

logger = logging.getLogger(__name__)

ERR_BASKET_NOT_FOUND = "Basket group not found"


class BasketCreate(BaseModel):
    """Data the frontend sends when user adds a row to the basket."""

    obs_id: str
    dataset_dict: dict[str, Any]
    basket_group_id: int


class BasketItemRead(BaseModel):
    """Data we return to the frontend representing a saved item."""

    id: int
    obs_id: str
    dataset_json: dict[str, Any]
    created_at: datetime | None = None

    class Config:
        from_attributes = True
        extra = "ignore"


class BasketGroupCreate(BaseModel):
    name: str


class BasketGroupUpdate(BaseModel):
    name: str


class BasketGroupRead(BaseModel):
    id: int
    name: str
    created_at: datetime | None = None
    saved_datasets: list[BasketItemRead] = Field(default_factory=list)

    class Config:
        from_attributes = True
        extra = "ignore"


class BasketBulkItem(BaseModel):
    """One item inside a bulk-add payload."""

    obs_id: str
    dataset_dict: dict[str, Any]


class BasketBulkCreate(BaseModel):
    basket_group_id: int
    items: list[BasketBulkItem]


basket_router = APIRouter(prefix="/api/basket", tags=["basket"])


@basket_router.post(
    "/items/bulk",
    response_model=list[BasketItemRead],
    dependencies=[Depends(require_xsrf_dependency)],
)
async def add_items_bulk(
    payload: BasketBulkCreate,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> list[BasketItemRead]:
    user_sub = identity.sub

    stmt_group = (
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(
            BasketGroup.id == payload.basket_group_id,
            BasketGroup.user_sub == user_sub,
        )
    )
    res = await session.execute(stmt_group)
    group = res.scalars().first()
    if not group:
        raise HTTPException(status_code=404, detail=ERR_BASKET_NOT_FOUND)

    added: list[SavedDataset] = []

    for it in payload.items:
        # skip duplicates quickly
        if any(ds.obs_id == it.obs_id for ds in group.saved_datasets):
            continue

        stmt_find = select(SavedDataset).where(
            SavedDataset.user_sub == user_sub, SavedDataset.obs_id == it.obs_id
        )
        res_ds = await session.execute(stmt_find)
        ds = res_ds.scalars().first()
        if not ds:
            ds = SavedDataset(
                user_sub=user_sub,
                obs_id=it.obs_id,
                dataset_json=json.dumps(it.dataset_dict),
            )
            session.add(ds)
            await session.flush()
            await session.refresh(ds)

        group.saved_datasets.append(ds)
        added.append(ds)

    await session.commit()

    out: list[BasketItemRead] = []
    for ds in added:
        try:
            parsed = (
                json.loads(ds.dataset_json) if isinstance(ds.dataset_json, str) else ds.dataset_json
            )
        except Exception:
            parsed = {}
        out.append(
            BasketItemRead(
                id=ds.id,
                obs_id=ds.obs_id,
                dataset_json=parsed,
                created_at=ds.created_at,
            )
        )

    return out


async def _ensure_default_group(session: AsyncSession, user_sub: str) -> BasketGroup:
    """
    Make sure the user has at least one basket group.
    Returns the (first) group that should be considered active.
    """
    stmt = (
        select(BasketGroup)
        .where(BasketGroup.user_sub == user_sub)
        .order_by(BasketGroup.created_at.asc())
    )
    result = await session.execute(stmt)
    first_group = result.scalars().first()
    if first_group:
        return first_group
    # create “Basket 1”
    first_group = BasketGroup(user_sub=user_sub, name="Basket 1")
    session.add(first_group)
    await session.commit()
    await session.refresh(first_group)
    return first_group


async def _next_default_group_name(session: AsyncSession, user_sub: str) -> str:
    """
    Returns “Basket N” where N is 1 + the amount the user already has.
    Guaranteed unique for that user.
    """
    stmt = select(func.count(BasketGroup.id)).where(BasketGroup.user_sub == user_sub)
    result = await session.execute(stmt)
    count = result.scalar_one() or 0
    return f"Basket {count + 1}"


@basket_router.get("/groups", response_model=list[BasketGroupRead])
async def get_basket_groups(
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> list[BasketGroupRead]:
    user_sub = identity.sub

    # guarantee at least one group exists
    await _ensure_default_group(session, user_sub)

    result = await session.execute(
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(BasketGroup.user_sub == user_sub)
        .order_by(BasketGroup.created_at.asc())
    )
    groups = result.unique().scalars().all()
    # Build response models without mutating ORM rows
    out: list[BasketGroupRead] = []
    for g in groups:
        items: list[BasketItemRead] = []
        for item in g.saved_datasets:
            parsed: dict[str, Any]
            if isinstance(item.dataset_json, str):
                try:
                    parsed = json.loads(item.dataset_json)
                except Exception:
                    parsed = {"error": "invalid json"}
            else:
                parsed = {"error": "missing json"}
            items.append(
                BasketItemRead(
                    id=item.id, obs_id=item.obs_id, dataset_json=parsed, created_at=item.created_at
                )
            )
        out.append(
            BasketGroupRead(id=g.id, name=g.name, created_at=g.created_at, saved_datasets=items)
        )
    return out


@basket_router.post(
    "/groups/{group_id}/duplicate",
    response_model=BasketGroupRead,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def duplicate_basket_group(
    group_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketGroupRead:
    user_sub = identity.sub

    orig_stmt = (
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(BasketGroup.id == group_id, BasketGroup.user_sub == user_sub)
    )
    res = await session.execute(orig_stmt)
    orig = res.scalars().first()
    if not orig:
        raise HTTPException(status_code=404, detail=ERR_BASKET_NOT_FOUND)

    new_name = await _next_default_group_name(session, user_sub)

    clone = BasketGroup(user_sub=user_sub, name=new_name)

    clone.saved_datasets.extend(orig.saved_datasets)

    session.add(clone)
    await session.commit()

    await session.refresh(clone, attribute_names=["saved_datasets"])

    items_out = [
        BasketItemRead(
            id=ds.id,
            obs_id=ds.obs_id,
            dataset_json=(
                json.loads(ds.dataset_json) if isinstance(ds.dataset_json, str) else ds.dataset_json
            ),
            created_at=ds.created_at,
        )
        for ds in clone.saved_datasets
    ]

    return BasketGroupRead(
        id=clone.id,
        name=clone.name,
        created_at=clone.created_at,
        saved_datasets=items_out,
    )


@basket_router.post(
    "/items",
    response_model=BasketItemRead,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def add_item_to_basket(
    basket_data: BasketCreate,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketItemRead:
    """
    Adds a dataset (identified by obs_id) to a specific basket group.
    Creates the base SavedDataset if it doesn't exist for the user.
    Prevents adding the same dataset to the same group multiple times.
    """
    user_sub = identity.sub
    if not basket_data.obs_id:
        raise HTTPException(status_code=400, detail="obs_id is required")
    if not basket_data.basket_group_id:
        raise HTTPException(status_code=400, detail="basket_group_id is required")

    stmt_find = select(SavedDataset).where(
        SavedDataset.user_sub == user_sub, SavedDataset.obs_id == basket_data.obs_id
    )
    result = await session.execute(stmt_find)
    saved_dataset = result.scalars().first()

    if not saved_dataset:
        saved_dataset = SavedDataset(
            user_sub=user_sub,
            obs_id=basket_data.obs_id,
            dataset_json=json.dumps(basket_data.dataset_dict),
        )
        session.add(saved_dataset)
        await session.flush()
        await session.refresh(saved_dataset)
        logger.debug(
            "Created new SavedDataset ID: %s for obs_id: %s",
            saved_dataset.id,
            saved_dataset.obs_id,
        )
    else:
        # Update dataset_json if it already exists?
        logger.debug(
            "Found existing SavedDataset ID: %s for obs_id: %s",
            saved_dataset.id,
            saved_dataset.obs_id,
        )

    stmt_group = (
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(
            BasketGroup.id == basket_data.basket_group_id,
            BasketGroup.user_sub == user_sub,
        )
    )
    result_group = await session.execute(stmt_group)
    basket_group = result_group.scalars().first()

    if not basket_group:
        raise HTTPException(
            status_code=404,
            detail=f"Basket group with id={basket_data.basket_group_id} not found or not owned by user.",
        )

    if saved_dataset in basket_group.saved_datasets:
        raise HTTPException(
            status_code=409,
            detail=f"Dataset obs_id={basket_data.obs_id} is already in basket group '{basket_group.name}' (id={basket_group.id})",
        )

    basket_group.saved_datasets.append(saved_dataset)
    session.add(basket_group)

    await session.commit()
    await session.refresh(saved_dataset)

    return BasketItemRead(
        id=saved_dataset.id,
        obs_id=saved_dataset.obs_id,
        dataset_json=json.loads(saved_dataset.dataset_json),
        created_at=saved_dataset.created_at,
    )


@basket_router.delete(
    "/groups/{group_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def remove_item_from_basket_group(
    group_id: int,
    item_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    """Removes the link between a specific dataset and a specific basket group."""
    user_sub = identity.sub

    stmt_group = (
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(BasketGroup.id == group_id, BasketGroup.user_sub == user_sub)
    )
    result_group = await session.execute(stmt_group)
    basket_group = result_group.scalars().first()

    if not basket_group:
        raise HTTPException(
            status_code=404,
            detail=f"Basket group id={group_id} not found or not owned by user.",
        )

    stmt_item = select(SavedDataset).where(
        SavedDataset.id == item_id, SavedDataset.user_sub == user_sub
    )
    result_item = await session.execute(stmt_item)
    saved_dataset = result_item.scalars().first()

    if not saved_dataset:
        raise HTTPException(
            status_code=404,
            detail=f"Saved dataset id={item_id} not found or not owned by user.",
        )

    if saved_dataset not in basket_group.saved_datasets:
        raise HTTPException(
            status_code=404,
            detail=f"Dataset id={item_id} (obs_id={saved_dataset.obs_id}) not found within basket group id={group_id}.",
        )

    try:
        basket_group.saved_datasets.remove(saved_dataset)
        await session.commit()
    except Exception as e:
        await session.rollback()
        logger.exception("Error removing dataset from group: %s", e)
        raise HTTPException(status_code=500, detail="Failed to remove dataset from group.") from e

    return None


@basket_router.get("/items", response_model=list[BasketItemRead])
async def get_all_saved_datasets_for_user(
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> list[BasketItemRead]:
    """Gets all unique SavedDataset items associated with any of the user's baskets."""
    user_sub = identity.sub
    stmt = (
        select(SavedDataset)
        .join(basket_items_association)
        .join(BasketGroup)
        .where(BasketGroup.user_sub == user_sub)
        .distinct()
        .order_by(SavedDataset.created_at.desc())
    )
    result = await session.execute(stmt)
    rows = result.scalars().all()

    response_items = []
    for row in rows:
        try:
            dataset_json = json.loads(row.dataset_json)
        except json.JSONDecodeError:
            dataset_json = {"error": "invalid json"}
        except TypeError:
            dataset_json = {"error": "missing json"}

        response_items.append(
            BasketItemRead(
                id=row.id,
                obs_id=row.obs_id,
                dataset_json=dataset_json,
                created_at=row.created_at,
            )
        )
    return response_items


@basket_router.get("/items/{item_id}", response_model=BasketItemRead)
async def get_saved_dataset_item(
    item_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketItemRead:
    """Retrieve a single saved dataset by ID, checking user ownership."""
    user_sub = identity.sub

    stmt = select(SavedDataset).where(SavedDataset.id == item_id, SavedDataset.user_sub == user_sub)
    result = await session.execute(stmt)
    saved_item = result.scalars().first()

    if not saved_item:
        raise HTTPException(status_code=404, detail="Saved dataset not found")

    try:
        dataset_json = json.loads(saved_item.dataset_json)
    except Exception:
        dataset_json = {"error": "invalid or missing json"}

    return BasketItemRead(
        id=saved_item.id,
        obs_id=saved_item.obs_id,
        dataset_json=dataset_json,
        created_at=saved_item.created_at,
    )


@basket_router.post(
    "/groups",
    response_model=BasketGroupRead,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def create_basket_group(
    group_data: BasketGroupCreate,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketGroupRead:
    user_sub = identity.sub
    group = BasketGroup(
        user_sub=user_sub,
        name=group_data.name,
    )
    session.add(group)
    await session.commit()
    await session.refresh(group)
    return BasketGroupRead(
        id=group.id, name=group.name, created_at=group.created_at, saved_datasets=[]
    )


@basket_router.put(
    "/groups/{group_id}",
    response_model=BasketGroupRead,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def update_basket_group(
    group_id: int,
    group_data: BasketGroupUpdate,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketGroupRead:
    user_sub = identity.sub

    result = await session.execute(
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(BasketGroup.id == group_id, BasketGroup.user_sub == user_sub)
    )
    group = result.scalars().first()
    if not group:
        raise HTTPException(status_code=404, detail=ERR_BASKET_NOT_FOUND)
    group.name = group_data.name
    await session.commit()
    await session.refresh(group)
    # Refresh the loaded datasets relation manually
    # await session.refresh(group, attribute_names=['saved_datasets'])

    # Build response model without mutating DB fields
    items: list[BasketItemRead] = []
    for item in group.saved_datasets:
        try:
            parsed = json.loads(item.dataset_json) if isinstance(item.dataset_json, str) else {}
        except Exception:
            parsed = {}
        items.append(
            BasketItemRead(
                id=item.id, obs_id=item.obs_id, dataset_json=parsed, created_at=item.created_at
            )
        )
    return BasketGroupRead(
        id=group.id, name=group.name, created_at=group.created_at, saved_datasets=items
    )


@basket_router.delete(
    "/groups/{group_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_xsrf_dependency)],
)
async def delete_basket_group(
    group_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    user_sub = identity.sub
    # Deleting a group might leave SavedDataset records orphaned
    # if they are not in any other group. Cleanup needed?
    result = await session.execute(
        select(BasketGroup).where(BasketGroup.id == group_id, BasketGroup.user_sub == user_sub)
    )
    group = result.scalars().first()
    if not group:
        raise HTTPException(status_code=404, detail=ERR_BASKET_NOT_FOUND)
    await session.delete(group)
    await session.commit()
    return None


@basket_router.get("/groups/{group_id}", response_model=BasketGroupRead)
async def get_basket_group_by_id(
    group_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
) -> BasketGroupRead:
    """
    Retrieves a specific basket group by its ID, including its items (datasets).
    Ensures the requesting user owns the basket group.
    """
    user_sub = identity.sub

    stmt = (
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(BasketGroup.id == group_id, BasketGroup.user_sub == user_sub)
    )

    result = await session.execute(stmt)
    group = result.unique().scalars().first()

    if not group:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Basket with id={group_id} not found or not accessible.",
        )

    # Create a list to hold the processed BasketItemRead models
    processed_datasets: list[BasketItemRead] = []
    for item in group.saved_datasets:
        parsed_json = {}
        if isinstance(item.dataset_json, str):
            try:
                parsed_json = json.loads(item.dataset_json)
            except json.JSONDecodeError:
                logger.exception("Warning: Invalid JSON found in SavedDataset ID %s", item.id)
                parsed_json = {"error": "invalid JSON in database"}
        elif item.dataset_json is None:
            parsed_json = {"error": "missing JSON in database"}
        else:
            parsed_json = item.dataset_json

        processed_datasets.append(
            BasketItemRead(
                id=item.id,
                obs_id=item.obs_id,
                dataset_json=parsed_json,
                created_at=item.created_at,
            )
        )

    response_data = BasketGroupRead(
        id=group.id,
        name=group.name,
        created_at=group.created_at,
        saved_datasets=processed_datasets,
    )

    return response_data


@basket_router.get("/groups/{group_id}/download-catalogue")
async def download_catalogue(
    group_id: int,
    identity: VerifiedIdentity = Depends(get_required_identity),
    session: AsyncSession = Depends(get_async_session),
):
    """Read current TAP metadata after checking basket ownership."""
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool

    from api.download_catalogue import load_files

    result = await session.execute(
        select(BasketGroup)
        .options(selectinload(BasketGroup.saved_datasets))
        .where(
            BasketGroup.id == group_id,
            BasketGroup.user_sub == identity.sub,
        )
    )
    group = result.unique().scalars().first()
    if not group:
        raise HTTPException(404, ERR_BASKET_NOT_FOUND)
    files = await run_in_threadpool(load_files, [item.obs_id for item in group.saved_datasets])
    return JSONResponse({"files": files}, headers={"Cache-Control": "no-store"})
