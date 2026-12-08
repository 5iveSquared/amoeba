"""Request and response models for products, services, and categories."""

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProductPriceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: Decimal = Field(ge=0)
    price_type: str = Field(default="sale", max_length=50)


class ProductPrice(ProductPriceInput):
    id: UUID
    version: int


class CollectionRef(BaseModel):
    id: UUID
    name: str


class LedgerAccountRef(BaseModel):
    id: UUID
    account_code: str
    name: str


class TaxCodeRef(BaseModel):
    id: UUID
    tax_code: str
    name: str


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_type: str = Field(pattern="^(product|service|digital)$")
    name: str = Field(min_length=1, max_length=500)
    description: str | None = None
    sku: str | None = Field(default=None, max_length=100)
    status: str = Field(default="draft", pattern="^(draft|active)$")
    sales_enabled: bool = True
    purchase_enabled: bool = False
    income_account_id: UUID | None = None
    expense_account_id: UUID | None = None
    default_tax_code_id: UUID | None = None
    collection_ids: list[UUID] = Field(default_factory=list)
    prices: list[ProductPriceInput] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def rejects_blank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be blank.")
        return value

    @field_validator("sku")
    @classmethod
    def blank_sku_is_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class ProductPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=500)
    description: str | None = None
    sku: str | None = None

    @field_validator("sku")
    @classmethod
    def blank_sku_is_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None
    status: str | None = Field(default=None, pattern="^(draft|active)$")
    sales_enabled: bool | None = None
    purchase_enabled: bool | None = None
    income_account_id: UUID | None = None
    expense_account_id: UUID | None = None
    default_tax_code_id: UUID | None = None
    collection_ids: list[UUID] | None = None
    prices: list[ProductPriceInput] | None = None

    @model_validator(mode="after")
    def requires_change(self) -> "ProductPatch":
        if self.model_fields_set == {"expected_version"}:
            raise ValueError("At least one editable field is required.")
        return self


class ProductArchive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class ProductSummary(BaseModel):
    id: UUID
    product_type: str
    name: str
    sku: str | None = None
    status: str
    version: int
    is_imported: bool
    can_edit: bool
    main_image_url: str | None = None


class WorkspaceProductSummary(ProductSummary):
    business_id: UUID
    business_name: str


class ProductImageRead(BaseModel):
    id: UUID
    file_object_id: UUID
    relationship: str
    original_filename: str | None = None
    content_type: str
    size_bytes: int
    file_url: str
    public_url: str | None = None


class ProductDetail(ProductSummary):
    description: str | None = None
    sales_enabled: bool
    purchase_enabled: bool
    income_account_id: UUID | None = None
    expense_account_id: UUID | None = None
    default_tax_code_id: UUID | None = None
    income_account: LedgerAccountRef | None = None
    expense_account: LedgerAccountRef | None = None
    default_tax_code: TaxCodeRef | None = None
    collections: list[CollectionRef]
    prices: list[ProductPrice]
    images: list[ProductImageRead] = []


class CollectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=500)
    description: str | None = None

    @field_validator("name")
    @classmethod
    def rejects_blank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be blank.")
        return value


class CollectionSummary(BaseModel):
    id: UUID
    name: str
    slug: str
    status: str
