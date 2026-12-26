from typing import List

from fastapi import APIRouter

from app.provider import registry

router = APIRouter()


@router.get("/providers", response_model=List[registry.ListedProvider])
def list_providers():
    return registry.providers()
