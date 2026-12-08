"use client";

import { useEffect, useRef, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import { ImageUploader } from "@/components/commerce/ImageUploader";
import { ProductForm } from "@/components/commerce/ProductForm";
import type { ProductDetail as ProductRecord, ProductImageRead } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { DetailRow } from "@/components/ui/DetailRow";

const PRODUCT_TYPE_LABEL: Record<string, string> = {
  product: "Physical product",
  service: "Service",
  digital: "Digital"
};

function ConfirmDialog({
  title,
  message,
  confirmLabel,
  danger,
  onConfirm,
  onCancel,
}: {
  title: string;
  message: string;
  confirmLabel: string;
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const confirmRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { confirmRef.current?.focus(); }, []);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-title"
      onClick={(e) => { if (e.target === e.currentTarget) onCancel(); }}
    >
      <Panel as="div" className="w-full max-w-sm mx-4 flex flex-col gap-4">
        <h2 id="confirm-title" className="text-base font-semibold">{title}</h2>
        <p className="text-sm text-muted">{message}</p>
        <div className="flex gap-2 justify-end">
          <Button variant="ghost" type="button" onClick={onCancel}>Cancel</Button>
          <Button
            ref={confirmRef}
            variant={danger ? "danger" : "primary"}
            type="button"
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </Panel>
    </div>
  );
}

export function ProductDetail({
  businessId,
  productId,
  businessLabel,
  client,
  navigate
}: {
  businessId: string;
  productId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string, replace?: boolean) => void;
}) {
  const [product, setProduct] = useState<ProductRecord | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [editing, setEditing] = useState(false);
  const [reloading, setReloading] = useState(0);
  const [archiving, setArchiving] = useState(false);
  const [archiveError, setArchiveError] = useState<ApiProblemError | Error | null>(null);
  const [images, setImages] = useState<ProductImageRead[]>([]);
  const [confirmArchive, setConfirmArchive] = useState(false);

  const apiBase = process.env.NEXT_PUBLIC_AMOEBA_API_URL?.replace(/\/$/, "") ?? "";

  useEffect(() => {
    if (businessId === "all") return;
    let active = true;
    setProduct(null);
    setError(null);
    void client
      .get<ProductRecord>(`/v1/businesses/${businessId}/products/${productId}`)
      .then((response) => {
        if (active) {
          setProduct(response.data);
          setImages(response.data.images ?? []);
        }
      })
      .catch((caught: unknown) => {
        if (active) setError(caught);
      });
    return () => { active = false; };
  }, [businessId, client, productId, reloading]);

  async function archive() {
    if (!product) return;
    setArchiving(true);
    setArchiveError(null);
    try {
      await client.post<ProductRecord>(`/v1/businesses/${businessId}/products/${product.id}/archive`, {
        expected_version: product.version
      });
      navigate("/products", businessId, true);
    } catch (caught) {
      setArchiveError(
        caught instanceof ApiProblemError ? caught : new Error("The server could not archive this product.")
      );
    } finally {
      setArchiving(false);
    }
  }

  if (businessId === "all") {
    return (
      <Panel role="alert">
        Select a concrete business to view this product.
      </Panel>
    );
  }
  if (!product && !error) {
    return (
      <Panel className="grid min-h-[220px] place-items-center text-muted" aria-live="polite">
        Loading product…
      </Panel>
    );
  }
  if (error) {
    const detail = error instanceof ApiProblemError ? error.detail : "The server may be temporarily unavailable.";
    return (
      <Panel role="alert">
        <strong>{error instanceof ApiProblemError && error.status === 404 ? "Product not found" : "We couldn't load this product."}</strong>
        <p className="text-muted leading-normal">{detail}</p>
        <Button variant="primary" type="button" onClick={() => setReloading((v) => v + 1)}>
          Retry
        </Button>
      </Panel>
    );
  }
  if (!product) return null;

  const mainImage = images.find((img) => img.relationship === "main_image");

  if (editing) {
    return (
      <>
        <div className="flex items-start justify-between gap-[18px] mb-[18px]">
          <div>
            <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
            <h1>Edit {product.name}</h1>
          </div>
        </div>
        <ProductForm
          businessId={businessId}
          client={client}
          product={product}
          onSuccess={(saved) => {
            setProduct(saved);
            setImages(saved.images ?? []);
            setEditing(false);
          }}
          onCancel={() => setEditing(false)}
          onReloadLatest={() => {
            setEditing(false);
            setReloading((v) => v + 1);
          }}
        />
        <Panel>
          <h2>Images</h2>
          <ImageUploader
            businessId={businessId}
            client={client}
            images={images}
            productId={productId}
            onImagesChange={setImages}
            disabled={false}
          />
        </Panel>
      </>
    );
  }

  return (
    <>
      {confirmArchive ? (
        <ConfirmDialog
          title="Archive product?"
          message={`"${product.name}" will be archived and removed from your active product list. This can be undone.`}
          confirmLabel={archiving ? "Archiving…" : "Archive"}
          danger
          onConfirm={() => { setConfirmArchive(false); void archive(); }}
          onCancel={() => setConfirmArchive(false)}
        />
      ) : null}

      <div className="flex items-start justify-between gap-[18px] mb-[18px]">
        <div className="flex items-center gap-4">
          {mainImage ? (
            <img
              src={mainImage.public_url ? `${apiBase}${mainImage.public_url}` : `${apiBase}${mainImage.file_url}`}
              alt={mainImage.original_filename ?? product.name}
              className="w-16 h-16 rounded object-cover border border-line shrink-0"
            />
          ) : null}
          <div>
            <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
            <h1>{product.name}</h1>
            <p className="text-muted leading-normal">
              {PRODUCT_TYPE_LABEL[product.product_type] ?? product.product_type} · version {product.version}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2 mt-3.5">
          {product.can_edit ? (
            <>
              <Button variant="ghost" type="button" onClick={() => setEditing(true)}>
                Edit product
              </Button>
              <Button
                variant="danger"
                type="button"
                disabled={archiving}
                onClick={() => setConfirmArchive(true)}
              >
                Archive product
              </Button>
            </>
          ) : null}
        </div>
      </div>

      {product.is_imported ? (
        <Panel>
          <strong>Imported record · Read-only</strong>
          <p className="text-muted leading-normal">Imported records are read-only in UAT.</p>
        </Panel>
      ) : !product.can_edit ? (
        <Panel>
          <strong>Read-only in this workspace</strong>
          <p className="text-muted leading-normal">The server did not grant edit access for this record in the current workspace.</p>
        </Panel>
      ) : null}

      {archiveError ? (
        <Panel role="alert">
          {archiveError.message}
          {archiveError instanceof ApiProblemError && archiveError.type.endsWith("/product-version-conflict") ? (
            <Button
              variant="ghost"
              type="button"
              onClick={() => { setArchiveError(null); setReloading((v) => v + 1); }}
            >
              Reload latest
            </Button>
          ) : null}
        </Panel>
      ) : null}

      <Panel>
        <DetailRow label="SKU">{product.sku ?? "Not set"}</DetailRow>
        <DetailRow label="Status">{product.status}</DetailRow>
        <DetailRow label="Description">{product.description ?? "Not provided"}</DetailRow>
        <DetailRow label="Available for sale">{product.sales_enabled ? "Yes" : "No"}</DetailRow>
        <DetailRow label="Available for purchase">{product.purchase_enabled ? "Yes" : "No"}</DetailRow>
        <DetailRow label="Income account">{product.income_account ? `${product.income_account.account_code} · ${product.income_account.name}` : "Not set"}</DetailRow>
        {product.product_type === "product" ? (
          <DetailRow label="Expense account">{product.expense_account ? `${product.expense_account.account_code} · ${product.expense_account.name}` : "Not set"}</DetailRow>
        ) : null}
        <DetailRow label="Tax code">{product.default_tax_code ? `${product.default_tax_code.tax_code} · ${product.default_tax_code.name}` : "Not set"}</DetailRow>
        <DetailRow label="Categories">{product.collections.length ? product.collections.map((item) => item.name).join(", ") : "None"}</DetailRow>
      </Panel>

      <Panel>
        <h2>Prices</h2>
        {product.prices.length === 0 ? (
          <p className="text-muted leading-normal">No prices set.</p>
        ) : (
          <Table>
            <caption>Prices</caption>
            <thead>
              <tr>
                <Th>Currency</Th>
                <Th>Amount</Th>
                <Th>Type</Th>
              </tr>
            </thead>
            <tbody>
              {product.prices.map((price) => (
                <tr key={price.id}>
                  <Td>{price.currency}</Td>
                  <Td>{price.amount}</Td>
                  <Td>{price.price_type}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>

      <Panel>
        <h2>Images</h2>
        <ImageUploader
          businessId={businessId}
          client={client}
          images={images}
          productId={productId}
          onImagesChange={setImages}
          disabled={!product.can_edit || product.is_imported}
        />
      </Panel>

      <Button variant="ghost" type="button" onClick={() => navigate("/products", businessId)}>
        Back to Products
      </Button>
    </>
  );
}
