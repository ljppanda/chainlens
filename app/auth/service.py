"""权限的业务逻辑：初始化、注册、登录、角色分配、审计。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..config import get_settings
from ..store.mysql import session_scope, utcnow
from .models import AuditLog, Permission, Role, User
from .security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    validate_password_strength,
    verify_password,
)

PERMISSIONS: dict[str, str] = {
    "chat:ask": "发起产业链问答",
    "graph:read": "查看图谱与实体",
    "ingest:write": "导入文档与知识入库",
    "industry:manage": "新建与管理行业知识包",
    "eval:view": "查看评测趋势与基线",
    "admin:user": "用户与角色管理",
    "admin:audit": "查看审计日志",
}

ROLE_DEFINITIONS: dict[str, dict[str, Any]] = {
    "admin": {
        "description": "系统管理员，拥有全部权限",
        "permissions": list(PERMISSIONS),
    },
    "analyst": {
        "description": "分析师，可问答、查图、入库、查看评测",
        "permissions": ["chat:ask", "graph:read", "ingest:write", "eval:view"],
    },
    "viewer": {
        "description": "只读访客，只能问答与查图",
        "permissions": ["chat:ask", "graph:read"],
    },
}


def user_to_dict(user: User) -> dict[str, Any]:
    if user.is_superuser:
        permissions = sorted(PERMISSIONS)
    else:
        permissions = sorted({perm.code for role in user.roles for perm in role.permissions})
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
        "roles": sorted(role.name for role in user.roles),
        "permissions": permissions,
    }


def role_to_dict(role: Role) -> dict[str, Any]:
    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "permissions": sorted(perm.code for perm in role.permissions),
    }


def bootstrap_rbac() -> dict[str, Any]:
    """幂等初始化权限、角色与默认管理员。"""
    settings = get_settings()
    with session_scope() as db:
        permission_map: dict[str, Permission] = {}
        for code, description in PERMISSIONS.items():
            permission = db.scalar(select(Permission).where(Permission.code == code))
            if permission is None:
                permission = Permission(code=code, description=description)
                db.add(permission)
                db.flush()
            permission_map[code] = permission

        role_map: dict[str, Role] = {}
        for name, config in ROLE_DEFINITIONS.items():
            role = db.scalar(select(Role).where(Role.name == name))
            if role is None:
                role = Role(name=name, description=config["description"])
                role.permissions = [permission_map[code] for code in config["permissions"]]
                db.add(role)
                db.flush()
            else:
                # 新版本新增的系统权限要能补齐到已有角色，且不删除手工追加的权限
                owned = {permission.code for permission in role.permissions}
                for code in config["permissions"]:
                    if code not in owned:
                        role.permissions.append(permission_map[code])
            role_map[name] = role

        admin = db.scalar(select(User).where(User.username == settings.admin_username))
        created = False
        if admin is None:
            admin = User(
                username=settings.admin_username,
                email="",
                hashed_password=hash_password(settings.admin_password),
                is_superuser=True,
                is_active=True,
            )
            db.add(admin)
            db.flush()
            admin.roles = [role_map["admin"]]
            created = True

        return {
            "permissions": len(permission_map),
            "roles": list(role_map),
            "admin_created": created,
            "admin_username": settings.admin_username,
        }


def register_user(username: str, password: str, email: str = "") -> dict[str, Any]:
    validate_password_strength(password, get_settings().password_min_length)
    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is not None:
            raise ValueError("用户名已存在")
        role = db.scalar(select(Role).where(Role.name == "viewer"))
        user = User(username=username, email=email, hashed_password=hash_password(password))
        if role is not None:
            user.roles.append(role)
        db.add(user)
        try:
            db.flush()
        except IntegrityError as exc:
            raise ValueError("用户名已存在") from exc
        return user_to_dict(user)


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None or not user.is_active:
            return None
        if not verify_password(password, user.hashed_password):
            return None
        user.last_login_at = utcnow()
        db.flush()
        return user_to_dict(user)


def issue_tokens(user_id: int) -> dict[str, Any]:
    settings = get_settings()
    return {
        "access_token": create_access_token(str(user_id)),
        "refresh_token": create_refresh_token(str(user_id)),
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


def get_user_dict(user_id: int) -> dict[str, Any] | None:
    with session_scope() as db:
        user = db.get(User, user_id)
        return user_to_dict(user) if user else None


def list_users() -> list[dict[str, Any]]:
    with session_scope() as db:
        users = db.scalars(select(User).order_by(User.id)).all()
        return [user_to_dict(user) for user in users]


def assign_roles(user_id: int, role_names: list[str]) -> dict[str, Any]:
    with session_scope() as db:
        user = db.get(User, user_id)
        if user is None:
            raise ValueError("用户不存在")
        roles = list(db.scalars(select(Role).where(Role.name.in_(role_names))))
        missing = set(role_names) - {role.name for role in roles}
        if missing:
            raise ValueError(f"角色不存在: {', '.join(sorted(missing))}")
        user.roles = roles
        db.flush()
        return user_to_dict(user)


def set_user_active(user_id: int, is_active: bool) -> dict[str, Any]:
    with session_scope() as db:
        user = db.get(User, user_id)
        if user is None:
            raise ValueError("用户不存在")
        user.is_active = is_active
        db.flush()
        return user_to_dict(user)


def change_password(user_id: int, old_password: str, new_password: str) -> dict[str, Any]:
    with session_scope() as db:
        user = db.get(User, user_id)
        if user is None or not verify_password(old_password, user.hashed_password):
            raise ValueError("原密码错误")
        validate_password_strength(new_password, get_settings().password_min_length)
        if verify_password(new_password, user.hashed_password):
            raise ValueError("新密码不能与原密码相同")
        user.hashed_password = hash_password(new_password)
        db.flush()
        return user_to_dict(user)


def create_role(name: str, description: str, permission_codes: list[str]) -> dict[str, Any]:
    with session_scope() as db:
        if db.scalar(select(Role).where(Role.name == name)) is not None:
            raise ValueError("角色已存在")
        permissions = list(db.scalars(select(Permission).where(Permission.code.in_(permission_codes))))
        missing = set(permission_codes) - {permission.code for permission in permissions}
        if missing:
            raise ValueError(f"权限不存在: {', '.join(sorted(missing))}")
        role = Role(name=name, description=description)
        role.permissions = permissions
        db.add(role)
        db.flush()
        return role_to_dict(role)


def list_roles() -> list[dict[str, Any]]:
    with session_scope() as db:
        roles = db.scalars(select(Role).order_by(Role.id)).all()
        return [role_to_dict(role) for role in roles]


def list_permissions() -> list[dict[str, Any]]:
    with session_scope() as db:
        permissions = db.scalars(select(Permission).order_by(Permission.code)).all()
        return [{"code": item.code, "description": item.description} for item in permissions]


def list_audit(limit: int = 50) -> list[dict[str, Any]]:
    with session_scope() as db:
        rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all()
        return [
            {
                "id": row.id,
                "user_id": row.user_id,
                "username": row.username,
                "action": row.action,
                "resource": row.resource,
                "detail": row.detail,
                "ip": row.ip,
                "created_at": row.created_at,
            }
            for row in rows
        ]


def log_audit(
    user_id: int | None,
    username: str,
    action: str,
    resource: str = "",
    detail: str = "",
    ip: str = "",
) -> None:
    try:
        with session_scope() as db:
            db.add(
                AuditLog(
                    user_id=user_id,
                    username=username,
                    action=action,
                    resource=resource,
                    detail=detail[:2000],
                    ip=ip,
                )
            )
    except Exception:
        # 审计失败不影响主流程
        pass
