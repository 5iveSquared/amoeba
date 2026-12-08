"use client";

import { useEffect, useRef, useState } from "react";
import { Drawer } from "./Drawer";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { ProductSummary } from "./types";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Form";

type ProductTypeLabel = "product" | "service" | "digital";

const TYPE_BADGE: Record<ProductTypeLabel, string> = {
  product: "bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300",
  service: "bg-purple-100 text-purple-700 dark:bg-purple-900/40 dark:text-purple-300",
  digital: "bg-teal-100 text-teal-700 dark:bg-teal-900/40 dark:text-teal-300",
};

export function ProductDrawer({
  open,
  onClose,
  businessId,
  client,
  onSelect,
  onCreateNew,
}: {
  open: boolean;
  onClose: () => void;
  businessId: string;
  client: AmoebaApiClient;
  onSelect: (product: ProductSummary) => void;
  onCreateNew: () => void;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<ProductSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<ProductSummary | null>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Reset state when drawer opens/closes
  useEffect(() => {
    if (!open) {
      setQuery("");
      setResults([]);
      setSelected(null);
      setLoading(false);
    }
  }, [open]);

  // Fetch products with 300ms debounce whenever query or open changes
  useEffect(() => {
    if (!open) return;

    if (debounceRef.current) clearTimeout(debounceRef.current);

    debounceRef.current = setTimeout(async () => {
      setLoading(true);
      try {
        const searchParam = query.trim()
          ? `&search=${encodeURIComponent(query.trim())}`
          : "";
        const { data } = await client.get<ProductSummary[]>(
          `/v1/businesses/${businessId}/products?limit=30${searchParam}`
        );
        setResults(data ?? []);
      } catch {
        setResults([]);
      } finally {
        setLoading(false);
      }
    }, 300);

    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [open, query, businessId, client]);

  function handleSelect(product: ProductSummary) {
    setSelected((prev) => (prev?.id === product.id ? null : product));
  }

  function handleConfirm() {
    if (!selected) return;
    onSelect(selected);
    onClose();
  }

  function handleCreateNew() {
    onCreateNew();
    onClose();
  }

  const hasQuery = query.trim().length > 0;
  const isEmpty = !loading && results.length === 0;

  const footer = (
    <Button
      type="button"
      onClick={handleConfirm}
      disabled={selected === null}
      variant="primary" className="w-full disabled:opacity-40 disabled:cursor-not-allowed"
    >
      {selected ? `Add ${selected.name}` : "Select a product"}
    </Button>
  );

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title="Add product"
      subtitle="Search your catalog and pick a product to add as a line item."
      footer={footer}
    >
      {/* Search input */}
      <div className="mb-3">
        <Input
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search by name or SKU…"
          className="w-full text-sm"
          autoComplete="off"
        />
      </div>

      {/* Loading state */}
      {loading && (
        <div className="flex items-center justify-center py-10 text-muted text-sm">
          Loading…
        </div>
      )}

      {/* Results list */}
      {!loading && results.length > 0 && (
        <ul className="space-y-1">
          {results.map((product) => {
            const isSelected = selected?.id === product.id;
            const badgeClass =
              TYPE_BADGE[product.product_type as ProductTypeLabel] ??
              "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400";

            return (
              <li key={product.id}>
                <button
                  type="button"
                  onClick={() => handleSelect(product)}
                  className={[
                    "w-full flex items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors",
                    isSelected
                      ? "ring-2 ring-primary bg-primary/5"
                      : "hover:bg-surface-raised",
                  ].join(" ")}
                >
                  {/* Thumbnail */}
                  <div className="flex-shrink-0 w-10 h-10 rounded overflow-hidden bg-surface-raised flex items-center justify-center">
                    {product.main_image_url ? (
                      <img
                        src={product.main_image_url}
                        alt={product.name}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <span className="text-lg leading-none" aria-hidden>📦</span>
                    )}
                  </div>

                  {/* Info */}
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium truncate">{product.name}</p>
                    {product.sku && (
                      <p className="text-xs text-muted truncate">SKU: {product.sku}</p>
                    )}
                  </div>

                  {/* Type badge */}
                  <span
                    className={[
                      "flex-shrink-0 text-xs font-medium px-1.5 py-0.5 rounded",
                      badgeClass,
                    ].join(" ")}
                  >
                    {product.product_type}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {/* Empty state — query present but no results */}
      {!loading && isEmpty && hasQuery && (
        <div className="text-center py-8 text-sm text-muted">
          No products found for &ldquo;{query.trim()}&rdquo;
        </div>
      )}

      {/* Create new escape hatch */}
      <div
        className={[
          "text-sm text-muted",
          !loading && results.length > 0 ? "mt-4 pt-4 border-t border-line" : "mt-2",
        ].join(" ")}
      >
        <p className="mb-1">Don&rsquo;t see what you need?</p>
        <button
          type="button"
          onClick={handleCreateNew}
          className="inline-flex items-center gap-1 text-primary hover:underline font-medium text-sm"
        >
          + Create new product ↗
        </button>
      </div>
    </Drawer>
  );
}
