"""行业知识包 API：列出可切换行业、从模板新建行业。

行业以文件系统为唯一事实来源（`industries/<name>/`），新建后立即生效，
无需修改配置或重启服务；Docker 部署时该目录需要持久化挂载。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ..auth.deps import get_current_user, require_permissions
from ..auth.models import User
from ..auth.service import log_audit
from ..industry import (
    available_industries,
    create_industry_pack,
    current_industry,
    get_industry_pack,
    industry_catalog,
)

router = APIRouter(prefix="/api/industries", tags=["industries"])


class CreateIndustryRequest(BaseModel):
    name: str = Field(min_length=1, max_length=32, description="小写字母开头的行业标识")
    label: str = Field(default="", max_length=64, description="展示名称，缺省用标识")
    description: str = Field(default="", max_length=500)
    template: str = Field(default="", max_length=32, description="克隆本体的模板行业，留空使用最小本体")


@router.get("")
def list_industries(user: User = Depends(get_current_user)) -> dict:
    return {
        "current": current_industry(),
        "items": industry_catalog(),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_industry(
    payload: CreateIndustryRequest,
    user: User = Depends(require_permissions("industry:manage")),
) -> dict:
    template = payload.template.strip().lower() or None
    if template and template not in available_industries():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"模板行业不存在：{template}")

    try:
        pack = create_industry_pack(
            payload.name,
            label=payload.label,
            description=payload.description,
            template=template,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    log_audit(user.id, user.username, "industry.create", "industry", pack.name)
    return {
        "name": pack.name,
        "label": pack.label,
        "description": pack.description,
        "template": template or "blank",
        "ontology": get_industry_pack(pack.name).ontology_path.name,
    }
