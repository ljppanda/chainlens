"""认证与权限管理 API。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field

from ..config import get_settings
from ..ratelimit import ip_rate_limit
from .deps import get_current_user, require_permissions
from .models import User
from .security import decode_token
from .service import (
    assign_roles,
    authenticate,
    change_password,
    create_role,
    get_user_dict,
    issue_tokens,
    list_audit,
    list_permissions,
    list_roles,
    list_users,
    log_audit,
    register_user,
    set_user_active,
    user_to_dict,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])

settings = get_settings()


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_]+$")
    password: str = Field(min_length=8, max_length=128)
    email: str = Field(default="", max_length=255)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    refresh_token: str


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    is_active: bool
    is_superuser: bool
    roles: list[str]
    permissions: list[str]


class RoleAssignRequest(BaseModel):
    roles: list[str] = Field(default_factory=list)


class UserActiveRequest(BaseModel):
    is_active: bool


class RoleCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    description: str = Field(default="", max_length=255)
    permissions: list[str] = Field(default_factory=list)


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class RoleOut(BaseModel):
    id: int
    name: str
    description: str
    permissions: list[str]


class PermissionOut(BaseModel):
    code: str
    description: str


class AuditOut(BaseModel):
    id: int
    user_id: int | None
    username: str
    action: str
    resource: str
    detail: str
    ip: str
    created_at: datetime


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(ip_rate_limit("register", settings.rate_limit_register_per_hour, 3600))],
)
def register(payload: RegisterRequest, request: Request) -> UserOut:
    if not get_settings().allow_registration:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="注册已关闭")
    try:
        data = register_user(payload.username, payload.password, payload.email)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    log_audit(None, payload.username, "auth.register", "user", payload.username, _client_ip(request))
    return UserOut(**data)


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(ip_rate_limit("login", settings.rate_limit_login_per_minute, 60))],
)
def login(request: Request, form: OAuth2PasswordRequestForm = Depends()) -> TokenResponse:
    data = authenticate(form.username, form.password)
    if data is None:
        log_audit(None, form.username, "auth.login_failed", "user", "", _client_ip(request))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )
    log_audit(data["id"], data["username"], "auth.login", "user", "", _client_ip(request))
    return TokenResponse(**issue_tokens(data["id"]))


@router.post("/refresh", response_model=TokenResponse)
def refresh(payload: RefreshRequest) -> TokenResponse:
    try:
        claims = decode_token(payload.refresh_token, "refresh")
        user_id = int(claims["sub"])
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的 refresh token",
        ) from exc
    data = get_user_dict(user_id)
    if data is None or not data["is_active"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不可用")
    return TokenResponse(**issue_tokens(user_id))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut(**user_to_dict(user))


@router.post("/password", response_model=UserOut)
def change_own_password(
    payload: PasswordChangeRequest,
    request: Request,
    user: User = Depends(get_current_user),
) -> UserOut:
    try:
        data = change_password(user.id, payload.old_password, payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    log_audit(user.id, user.username, "auth.change_password", "user", "", _client_ip(request))
    return UserOut(**data)


@admin_router.get("/users", response_model=list[UserOut])
def admin_list_users(_: User = Depends(require_permissions("admin:user"))) -> list[UserOut]:
    return [UserOut(**item) for item in list_users()]


@admin_router.post("/users/{user_id}/roles", response_model=UserOut)
def admin_assign_roles(
    user_id: int,
    payload: RoleAssignRequest,
    actor: User = Depends(require_permissions("admin:user")),
) -> UserOut:
    try:
        data = assign_roles(user_id, payload.roles)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    log_audit(actor.id, actor.username, "admin.assign_roles", "user", f"{user_id}:{payload.roles}")
    return UserOut(**data)


@admin_router.patch("/users/{user_id}", response_model=UserOut)
def admin_set_active(
    user_id: int,
    payload: UserActiveRequest,
    actor: User = Depends(require_permissions("admin:user")),
) -> UserOut:
    try:
        data = set_user_active(user_id, payload.is_active)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log_audit(actor.id, actor.username, "admin.set_active", "user", f"{user_id}:{payload.is_active}")
    return UserOut(**data)


@admin_router.get("/roles", response_model=list[RoleOut])
def admin_list_roles(_: User = Depends(require_permissions("admin:user"))) -> list[RoleOut]:
    return [RoleOut(**item) for item in list_roles()]


@admin_router.post("/roles", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
def admin_create_role(
    payload: RoleCreateRequest,
    actor: User = Depends(require_permissions("admin:user")),
) -> RoleOut:
    try:
        data = create_role(payload.name, payload.description, payload.permissions)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    log_audit(actor.id, actor.username, "admin.create_role", "role", payload.name)
    return RoleOut(**data)


@admin_router.get("/permissions", response_model=list[PermissionOut])
def admin_list_permissions(_: User = Depends(require_permissions("admin:user"))) -> list[PermissionOut]:
    return [PermissionOut(**item) for item in list_permissions()]


@admin_router.get("/audit", response_model=list[AuditOut])
def admin_audit(
    limit: int = 50,
    _: User = Depends(require_permissions("admin:audit")),
) -> list[AuditOut]:
    return [AuditOut(**item) for item in list_audit(max(1, min(limit, 200)))]
