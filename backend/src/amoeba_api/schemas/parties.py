"""Request and response models for customer and vendor parties."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PartyAddressInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line1: str | None = Field(default=None, max_length=500)
    line2: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=200)
    region: str | None = Field(default=None, max_length=200)
    postal_code: str | None = Field(default=None, max_length=40)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)

class PartyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    party_type: str = Field(pattern="^(person|organization)$")
    display_name: str = Field(min_length=1, max_length=500)
    legal_name: str | None = Field(default=None, max_length=500)
    notes: str | None = None
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=100)
    mobile: str | None = Field(default=None, max_length=100)
    website: str | None = Field(default=None, max_length=500)
    address: PartyAddressInput | None = None


class PartyAddressPatch(PartyAddressInput):
    @model_validator(mode="after")
    def rejects_explicit_nulls(self) -> "PartyAddressPatch":
        if not self.model_fields_set:
            raise ValueError("At least one address field is required.")
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Address fields cannot be null.")
        return self


class PartyPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    display_name: str | None = Field(default=None, min_length=1, max_length=500)
    legal_name: str | None = Field(default=None, max_length=500)
    notes: str | None = None
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=100)
    mobile: str | None = Field(default=None, max_length=100)
    website: str | None = Field(default=None, max_length=500)
    address: PartyAddressPatch | None = None

    @model_validator(mode="after")
    def requires_change(self) -> "PartyPatch":
        if self.model_fields_set == {"expected_version"}:
            raise ValueError("At least one editable field is required.")
        if any(
            getattr(self, field) is None
            for field in self.model_fields_set - {"expected_version"}
        ):
            raise ValueError("Editable fields cannot be null.")
        return self


class PartyArchive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class PartyContact(BaseModel):
    contact_type: str
    value: str
    is_primary: bool


class PartyAddress(PartyAddressInput):
    pass


class PartySummary(BaseModel):
    id: UUID
    party_type: str
    display_name: str
    legal_name: str | None = None
    roles: list[str]
    version: int
    is_imported: bool
    can_edit: bool


class WorkspacePartySummary(PartySummary):
    business_id: UUID
    business_name: str


class PartyDetail(PartySummary):
    notes: str | None = None
    contacts: list[PartyContact]
    address: PartyAddress | None = None
