from uuid import UUID

from pydantic import BaseModel


class BusinessRead(BaseModel):
    id: UUID
    legal_name: str
    display_name: str
    slug: str
    business_type: str | None
    country_code: str
    timezone: str
    base_currency: str
    status: str


class BusinessMembershipRead(BaseModel):
    membership_id: UUID
    business: BusinessRead
