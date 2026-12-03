"""FastAPI 依赖：当前用户与权限校验。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from ..store.mysql import SessionLocal
from .models import User
from .security import decode_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效或过期的凭证",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token, "access")
        user_id = int(payload["sub"])
    except (ValueError, KeyError, TypeError):
        raise credentials_error from None

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise credentials_error
    return user


def can_view_all(user: User) -> bool:
    """管理员或拥有审计权限的角色可以查看全部用户的数据。"""
    if user.is_superuser:
        return True
    return any(perm.code == "admin:audit" for role in user.roles for perm in role.permissions)


def require_permissions(*codes: str):
    """返回一个依赖，要求当前用户拥有全部指定权限；超级用户直接放行。"""

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.is_superuser:
            return user
        owned = {perm.code for role in user.roles for perm in role.permissions}
        missing = set(codes) - owned
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"缺少权限: {', '.join(sorted(missing))}",
            )
        return user

    return checker
