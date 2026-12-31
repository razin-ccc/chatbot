from typing import Type, TypeVar
from uuid import UUID

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from auth.security import get_hash
from core.errors import BadRequest, ConflictError, UnknownError
from core.logging import logger
from schemas.models import Roles, User, user_roles_table
from schemas.schema import UserCreate, UserResponse

ModelType = TypeVar("ModelType")

GENERIC_REGISTRATION_CONFLICT_MSG = (
    "Unable to complete registration. Please check your details or sign in."
)


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_by_id(
    db: AsyncSession, id: UUID, model: Type[ModelType]
) -> ModelType | None:
    return await db.get(model, id)


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    normalized = normalize_email(email)
    result = await db.execute(
        select(User)
        .options(selectinload(User.roles).selectinload(Roles.permissions))
        .where(func.lower(User.email) == normalized)
    )
    return result.scalar_one_or_none()


async def get_role(db: AsyncSession, model: Type[ModelType], name) -> ModelType | None:
    result = await db.execute(select(model).where(model.name == name))
    return result.scalar_one_or_none()


async def create_user_service(db: AsyncSession, user: UserCreate) -> UserResponse:
    normalized_email = normalize_email(str(user.email))
    if await get_user_by_email(db, normalized_email):
        raise ConflictError(GENERIC_REGISTRATION_CONFLICT_MSG)

    try:
        db_user = User(email=normalized_email, password=get_hash(user.password))
        db.add(db_user)
        await db.flush()
        role_name = "users"
        db_role = await get_role(db, Roles, role_name)

        if not db_role:
            raise BadRequest(
                "Role does not exist in database. Please seed the roles table."
            )

        await db.execute(
            insert(user_roles_table).values(
                user_id=db_user.id,
                role_id=db_role.id,
            )
        )
        await db.commit()

        return UserResponse(id=db_user.id, email=db_user.email)

    except BadRequest:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise ConflictError(GENERIC_REGISTRATION_CONFLICT_MSG)
    except Exception:
        await db.rollback()
        logger.exception("Failed to create user")
        raise UnknownError("Failed to create user")
