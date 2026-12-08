"use client";

import { useEffect, useRef, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import type {
  CollectionSummary,
  ProductDetail,
  ProductInput,
  ProductPriceInput
} from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { CheckboxField, Field, FieldGrid, FieldSection, Input, Select, Textarea } from "@/components/ui/Form";

type FieldErrors = Record<string, string>;

const editableFields = [
  "name",
  "description",
  "sku",
  "status",
  "sales_enabled",
  "purchase_enabled"
] as const;

function inputFromProduct(product?: ProductDetail): ProductInput {
  return {
    product_type: product?.product_type ?? "product",
    name: product?.name ?? "",
    description: product?.description ?? "",
    sku: product?.sku ?? "",
    status: (product?.status as "draft" | "active") ?? "draft",
    sales_enabled: product?.sales_enabled ?? true,
    purchase_enabled: product?.purchase_enabled ?? false,
    collection_ids: product?.collections.map((item) => item.id) ?? [],
    prices: product?.prices.map(({ currency, amount, price_type }) => ({ currency, amount, price_type })) ?? []
  };
}

function createPayload(input: ProductInput) {
  return {
    product_type: input.product_type,
    name: input.name,
    description: input.description || null,
    sku: input.sku || null,
    status: input.status,
    sales_enabled: input.sales_enabled,
    purchase_enabled: input.purchase_enabled,
    collection_ids: input.collection_ids,
    prices: input.prices
  };
}

function patchPayload(input: ProductInput, initial: ProductInput, version: number) {
  const payload: Record<string, unknown> = { expected_version: version };
  for (const field of editableFields) {
    if (input[field] !== initial[field]) {
      payload[field] = field === "description" || field === "sku" ? input[field] || null : input[field];
    }
  }
  if (JSON.stringify([...input.collection_ids].sort()) !== JSON.stringify([...initial.collection_ids].sort())) {
    payload.collection_ids = input.collection_ids;
  }
  if (JSON.stringify(input.prices) !== JSON.stringify(initial.prices)) {
    payload.prices = input.prices;
  }
  return payload;
}

function problemFieldErrors(error: ApiProblemError): FieldErrors {
  return Object.fromEntries(
    (error.errors ?? []).flatMap((item) => {
      const field = item.location.filter((value) => value !== "body").join(".");
      return field ? [[field, item.message]] : [];
    })
  );
}

export function ProductForm({
  businessId,
  client,
  product,
  onSuccess,
  onCancel,
  onReloadLatest
}: {
  businessId: string;
  client: AmoebaApiClient;
  product?: ProductDetail;
  onSuccess: (product: ProductDetail) => void;
  onCancel?: () => void;
  onReloadLatest?: () => void;
}) {
  const baseline = useRef<ProductInput>(inputFromProduct(product));
  const [input, setInput] = useState(() => baseline.current);
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [isStaleVersion, setIsStaleVersion] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [collections, setCollections] = useState<CollectionSummary[] | null>(null);
  const [newCategoryName, setNewCategoryName] = useState("");
  const [creatingCategory, setCreatingCategory] = useState(false);
  const createIdempotencyKey = useRef<string | null>(null);
  const isEdit = Boolean(product);

  useEffect(() => {
    if (businessId === "all") return;
    let active = true;
    void client
      .get<CollectionSummary[]>(`/v1/businesses/${businessId}/collections`)
      .then((response) => {
        if (active) setCollections(response.data);
      })
      .catch(() => {
        if (active) setCollections([]);
      });
    return () => {
      active = false;
    };
  }, [businessId, client]);

  const normalizedInput = { ...input, name: input.name.trim() };
  const editPayload = product ? patchPayload(normalizedInput, baseline.current, product.version) : null;
  const isDirty = editPayload ? Object.keys(editPayload).length > 1 : false;

  function update<K extends keyof ProductInput>(field: K, value: ProductInput[K]) {
    if (!isEdit) createIdempotencyKey.current = null;
    setInput((current) => ({ ...current, [field]: value }));
  }

  function toggleCategory(categoryId: string) {
    if (!isEdit) createIdempotencyKey.current = null;
    setInput((current) => ({
      ...current,
      collection_ids: current.collection_ids.includes(categoryId)
        ? current.collection_ids.filter((id) => id !== categoryId)
        : [...current.collection_ids, categoryId]
    }));
  }

  function updatePrice(index: number, field: keyof ProductPriceInput, value: string) {
    if (!isEdit) createIdempotencyKey.current = null;
    setInput((current) => ({
      ...current,
      prices: current.prices.map((price, priceIndex) =>
        priceIndex === index ? { ...price, [field]: value } : price
      )
    }));
  }

  function addPrice() {
    if (!isEdit) createIdempotencyKey.current = null;
    setInput((current) => ({
      ...current,
      prices: [...current.prices, { currency: "USD", amount: "", price_type: "sale" }]
    }));
  }

  function removePrice(index: number) {
    if (!isEdit) createIdempotencyKey.current = null;
    setInput((current) => ({
      ...current,
      prices: current.prices.filter((_, priceIndex) => priceIndex !== index)
    }));
  }

  async function createCategory(event: React.FormEvent) {
    event.preventDefault();
    if (!newCategoryName.trim() || creatingCategory) return;
    setCreatingCategory(true);
    try {
      const response = await client.post<CollectionSummary>(
        `/v1/businesses/${businessId}/collections`,
        { name: newCategoryName.trim() },
        { idempotencyKey: `collection_${crypto.randomUUID()}` }
      );
      setCollections((current) => [...(current ?? []), response.data]);
      toggleCategory(response.data.id);
      setNewCategoryName("");
    } catch {
      // The category list stays visible; the user can retry the name.
    } finally {
      setCreatingCategory(false);
    }
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!input.name.trim()) {
      setError("Name is required.");
      setFieldErrors({ name: "Name is required." });
      return;
    }
    for (const price of input.prices) {
      if (!price.amount.trim()) {
        setError("Every price needs an amount.");
        return;
      }
    }
    if (product && !isDirty) return;
    setSubmitting(true);
    setError(null);
    setFieldErrors({});
    setIsStaleVersion(false);
    const path = `/v1/businesses/${businessId}/products${product ? `/${product.id}` : ""}`;
    try {
      const response = product
        ? await client.patch<ProductDetail>(path, patchPayload(normalizedInput, baseline.current, product.version))
        : await client.post<ProductDetail>(
            path,
            createPayload(normalizedInput),
            { idempotencyKey: createIdempotencyKey.current ?? (createIdempotencyKey.current = `product_${crypto.randomUUID()}`) }
          );
      baseline.current = inputFromProduct(response.data);
      setInput(baseline.current);
      onSuccess(response.data);
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "The server could not save this record.");
      if (caught instanceof ApiProblemError) {
        setFieldErrors(problemFieldErrors(caught));
        setIsStaleVersion(caught.type.endsWith("/product-version-conflict"));
      }
    } finally {
      setSubmitting(false);
    }
  }

  const fieldError = (field: string) =>
    fieldErrors[field] ? <span id={`product-${field.replace(".", "-")}-error`}>{fieldErrors[field]}</span> : null;
  const describe = (field: string) =>
    fieldErrors[field]
      ? { "aria-describedby": `product-${field.replace(".", "-")}-error`, "aria-invalid": true }
      : {};

  if (businessId === "all") {
    return (
      <Panel role="alert">
        <strong>Select one business to create a record</strong>
        <p className="text-muted leading-normal">Choose a concrete business workspace before creating a product.</p>
        <Button variant="primary" type="button" disabled>
          Create product
        </Button>
      </Panel>
    );
  }

  return (
    <Panel>
      <form className="grid gap-[26px]" onSubmit={submit}>
        {error ? (
          <div role="alert">
            {error}
            {isStaleVersion && onReloadLatest ? (
              <Button variant="ghost" type="button" onClick={onReloadLatest}>
                Reload latest
              </Button>
            ) : null}
          </div>
        ) : null}

        <FieldSection title="Basics">
          <FieldGrid>
            <Field htmlFor="product-type" label="Product type">
              <Select
                id="product-type"
                value={input.product_type}
                onChange={(event) => update("product_type", event.target.value as ProductInput["product_type"])}
                disabled={isEdit}
              >
                <option value="product">Physical product</option>
                <option value="service">Service</option>
                <option value="digital">Digital</option>
              </Select>
            </Field>
            <Field htmlFor="product-name" label="Name" required>
              <Input
                id="product-name"
                value={input.name}
                onChange={(event) => update("name", event.target.value)}
                {...describe("name")}
              />
              {fieldError("name")}
            </Field>
            <Field htmlFor="product-sku" label="SKU">
              <Input
                id="product-sku"
                value={input.sku}
                placeholder={isEdit ? "" : "Leave blank to auto-generate"}
                onChange={(event) => update("sku", event.target.value)}
                {...describe("sku")}
              />
              {fieldError("sku")}
            </Field>
            <Field htmlFor="product-status" label="Status">
              <Select
                id="product-status"
                value={input.status}
                onChange={(event) => update("status", event.target.value as ProductInput["status"])}
              >
                <option value="draft">Draft</option>
                <option value="active">Active</option>
              </Select>
            </Field>
          </FieldGrid>
          <Field htmlFor="product-description" label="Description">
            <Textarea
              id="product-description"
              value={input.description}
              onChange={(event) => update("description", event.target.value)}
              {...describe("description")}
            />
            {fieldError("description")}
          </Field>
          <FieldGrid>
            <CheckboxField checked={input.sales_enabled} onChange={(event) => update("sales_enabled", event.target.checked)}>
              Available for sale
            </CheckboxField>
            <CheckboxField checked={input.purchase_enabled} onChange={(event) => update("purchase_enabled", event.target.checked)}>
              Available for purchase
            </CheckboxField>
          </FieldGrid>
        </FieldSection>

        <FieldSection title="Accounting">
          <p className="text-muted leading-normal">
            {input.product_type === "product"
              ? "Physical products post to the business's default product income and cost-of-goods-sold accounts unless changed later."
              : "Services post to the business's default service revenue account unless changed later."}
          </p>
          {product?.income_account || product?.expense_account ? (
            <FieldGrid>
              {product.income_account ? (
                <Field label="Income account">
                  <p>{product.income_account.account_code} · {product.income_account.name}</p>
                </Field>
              ) : null}
              {product.expense_account ? (
                <Field label="Expense account">
                  <p>{product.expense_account.account_code} · {product.expense_account.name}</p>
                </Field>
              ) : null}
            </FieldGrid>
          ) : null}
        </FieldSection>

        <FieldSection title="Categories">
          {collections === null ? (
            <p className="text-muted leading-normal">Loading categories…</p>
          ) : (
            <div className="flex flex-wrap gap-y-2.5 gap-x-[18px] mt-1" role="group" aria-label="Categories">
              {collections.length === 0 ? <p className="text-muted leading-normal">No categories yet.</p> : null}
              {collections.map((category) => (
                <CheckboxField key={category.id} checked={input.collection_ids.includes(category.id)} onChange={() => toggleCategory(category.id)}>
                  {category.name}
                </CheckboxField>
              ))}
            </div>
          )}
          <FieldGrid inline>
            <Field htmlFor="product-new-category" label="New category">
              <Input
                id="product-new-category"
                value={newCategoryName}
                onChange={(event) => setNewCategoryName(event.target.value)}
              />
            </Field>
            <Field label={<>&nbsp;</>}>
              <Button variant="ghost" type="button" disabled={creatingCategory || !newCategoryName.trim()} onClick={createCategory}>
                {creatingCategory ? "Adding…" : "Add category"}
              </Button>
            </Field>
          </FieldGrid>
        </FieldSection>

        <FieldSection title="Prices">
          {input.prices.map((price, index) => (
            <FieldGrid key={index}>
              <Field htmlFor={`price-currency-${index}`} label="Currency">
                <Input
                  id={`price-currency-${index}`}
                  value={price.currency}
                  maxLength={3}
                  onChange={(event) => updatePrice(index, "currency", event.target.value.toUpperCase())}
                />
              </Field>
              <Field htmlFor={`price-amount-${index}`} label="Amount">
                <Input
                  id={`price-amount-${index}`}
                  value={price.amount}
                  onChange={(event) => updatePrice(index, "amount", event.target.value)}
                />
              </Field>
              <Field htmlFor={`price-type-${index}`} label="Price type">
                <Input
                  id={`price-type-${index}`}
                  value={price.price_type}
                  onChange={(event) => updatePrice(index, "price_type", event.target.value)}
                />
              </Field>
              <Field label={<>&nbsp;</>}>
                <Button variant="ghost" type="button" onClick={() => removePrice(index)}>
                  Remove price
                </Button>
              </Field>
            </FieldGrid>
          ))}
          <Button variant="ghost" type="button" onClick={addPrice}>
            Add price
          </Button>
        </FieldSection>

        <div className="flex flex-wrap gap-2 mt-3.5">
          <Button variant="primary" type="submit" disabled={submitting || (isEdit && !isDirty)}>
            {submitting ? "Saving…" : isEdit ? "Save product" : "Create product"}
          </Button>
          {onCancel ? (
            <Button variant="ghost" type="button" disabled={submitting} onClick={onCancel}>
              Cancel
            </Button>
          ) : null}
        </div>
      </form>
    </Panel>
  );
}
