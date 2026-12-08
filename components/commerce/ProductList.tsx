"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Search } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ResourcePageState } from "@/components/commerce/ResourcePageState";
import type { WorkspaceProductSummary } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

type ListState = {
  scope: string;
  cursor: string | null;
  records: WorkspaceProductSummary[] | null;
  nextCursor: string | null;
};

function dedupeRecords(records: WorkspaceProductSummary[], fallbackBusinessId: string) {
  return Array.from(
    new Map(
      records.map((record) => [`${record.business_id ?? fallbackBusinessId}:${record.id}`, record])
    ).values()
  );
}

const PRODUCT_TYPE_LABEL: Record<string, string> = {
  product: "Physical product",
  service: "Service",
  digital: "Digital"
};

type ColumnKey = "type" | "sku" | "business" | "status" | "source" | "access";

const ALL_COLUMNS: { key: ColumnKey; label: string }[] = [
  { key: "type", label: "Type" },
  { key: "sku", label: "SKU" },
  { key: "business", label: "Business" },
  { key: "status", label: "Status" },
  { key: "source", label: "Source" },
  { key: "access", label: "Access" },
];

const DEFAULT_COLUMNS: ColumnKey[] = ["type", "sku", "business", "status", "source", "access"];
const STORAGE_KEY = "amoeba:product_columns_v1";

function loadColumns(): ColumnKey[] {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored) {
      const parsed = JSON.parse(stored) as unknown;
      if (Array.isArray(parsed) && parsed.every((item) => typeof item === "string")) {
        const valid = parsed.filter((item): item is ColumnKey =>
          ALL_COLUMNS.some((col) => col.key === item)
        );
        if (valid.length > 0) return valid;
      }
    }
  } catch {
    // ignore
  }
  return DEFAULT_COLUMNS;
}

export function ProductList({ businessId, businessLabel, client, navigate }: {
  businessId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const scope = `products:${businessId}`;
  const [state, setState] = useState<ListState>({ scope, cursor: null, records: null, nextCursor: null });
  const [error, setError] = useState<{ scope: string; value: unknown } | null>(null);
  const [retry, setRetry] = useState(0);
  const [visibleColumns, setVisibleColumns] = useState<ColumnKey[]>(DEFAULT_COLUMNS);
  const [columnPickerOpen, setColumnPickerOpen] = useState(false);
  const columnPickerRef = useRef<HTMLDivElement>(null);
  const apiBase = process.env.NEXT_PUBLIC_AMOEBA_API_URL?.replace(/\/$/, "") ?? "";

  const stateIsCurrent = state.scope === scope;
  const cursor = stateIsCurrent ? state.cursor : null;
  const records = stateIsCurrent ? state.records : null;
  const nextCursor = stateIsCurrent ? state.nextCursor : null;
  const currentError = error?.scope === scope ? error.value : null;

  useEffect(() => {
    setVisibleColumns(loadColumns());
  }, []);

  useEffect(() => {
    if (!columnPickerOpen) return;
    function handleMouseDown(event: MouseEvent) {
      if (columnPickerRef.current && !columnPickerRef.current.contains(event.target as Node)) {
        setColumnPickerOpen(false);
      }
    }
    document.addEventListener("mousedown", handleMouseDown);
    return () => document.removeEventListener("mousedown", handleMouseDown);
  }, [columnPickerOpen]);

  useEffect(() => {
    let active = true;
    const requestCursor = cursor;
    setError({ scope, value: null });
    const params = new URLSearchParams();
    if (businessId === "all") params.set("business_id", "all");
    params.set("limit", "50");
    if (submittedSearch) params.set("search", submittedSearch);
    if (requestCursor) params.set("cursor", requestCursor);
    const path =
      businessId === "all"
        ? `/v1/workspace/products?${params}`
        : `/v1/businesses/${businessId}/products?${params}`;
    void client
      .get<WorkspaceProductSummary[]>(path)
      .then((response) => {
        if (!active) return;
        setState((previous) => ({
          scope,
          cursor: requestCursor,
          records: dedupeRecords(
            requestCursor && previous.scope === scope
              ? [...(previous.records ?? []), ...response.data]
              : response.data,
            businessId
          ),
          nextCursor: typeof response.meta?.next_cursor === "string" ? response.meta.next_cursor : null
        }));
      })
      .catch((caught: unknown) => {
        if (active) setError({ scope, value: caught });
      });
    return () => {
      active = false;
    };
  }, [businessId, client, cursor, retry, scope, submittedSearch]);

  const rows = useMemo(() => records ?? [], [records]);

  function submitSearch(event: React.FormEvent) {
    event.preventDefault();
    setState({ scope, cursor: null, records: null, nextCursor: null });
    setSubmittedSearch(search.trim());
  }

  function toggleColumn(key: ColumnKey) {
    setVisibleColumns((current) => {
      const next = current.includes(key)
        ? current.filter((k) => k !== key)
        : [...current, key];
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { /* ignore */ }
      return next;
    });
  }

  const has = (key: ColumnKey) => visibleColumns.includes(key);

  return (
    <>
      <div className="flex items-start justify-between gap-[18px] mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Products and Services</h1>
        </div>
        <div className="flex flex-wrap gap-2 mt-3.5">
          <Button
            variant="primary"
            type="button"
            disabled={businessId === "all"}
            onClick={() => navigate("/products/new", businessId)}
          >
            Create product
          </Button>
        </div>
      </div>
      <div className="flex items-center gap-3">
        <form
          className="flex-1 flex items-center gap-3 min-h-[54px] px-4 border border-teal/[0.72] rounded-[12px] bg-[rgba(7,15,18,0.92)] shadow-[0_0_0_1px_rgba(40,214,192,0.15),0_0_24px_rgba(40,214,192,0.18)]"
          onSubmit={submitSearch}
        >
          <Search size={19} className="text-teal/60 shrink-0" />
          <input
            id="products-search"
            className="flex-1 min-w-0 border-0 outline-none bg-transparent text-xl placeholder:text-[#8f989c]"
            placeholder="Search products…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            aria-label="Search products"
          />
          <button type="submit" className="sr-only">Search</button>
        </form>
        <div className="relative" ref={columnPickerRef}>
          <button
            className="inline-flex items-center gap-2 h-[54px] px-4 rounded-[12px] border border-teal/[0.35] text-sm text-text bg-[rgba(12,20,24,0.86)] hover:border-teal/60"
            type="button"
            onClick={() => setColumnPickerOpen((open) => !open)}
            aria-expanded={columnPickerOpen}
            aria-haspopup="listbox"
          >
            Columns
          </button>
          {columnPickerOpen ? (
            <div
              className="absolute right-0 top-full mt-2 z-20 min-w-[160px] flex flex-col gap-1 p-3 rounded-[10px] border border-line bg-[rgba(8,18,24,0.97)] shadow-[0_8px_32px_rgba(0,0,0,0.4)]"
              role="listbox"
              aria-label="Toggle columns"
            >
              {ALL_COLUMNS.map(({ key, label }) => (
                <label key={key} className="flex items-center gap-2.5 py-1 text-sm text-muted hover:text-text cursor-pointer select-none">
                  <input
                    type="checkbox"
                    className="accent-teal"
                    checked={has(key)}
                    onChange={() => toggleColumn(key)}
                  />
                  {label}
                </label>
              ))}
            </div>
          ) : null}
        </div>
      </div>
      <Panel>
        <ResourcePageState
          loading={records === null && !currentError}
          error={currentError}
          empty={records !== null && rows.length === 0}
          retry={() => setRetry((value) => value + 1)}
        >
          <Table>
            <caption>Products and services</caption>
            <thead>
              <tr>
                <Th>Name</Th>
                {has("type") ? <Th>Type</Th> : null}
                {has("sku") ? <Th>SKU</Th> : null}
                {has("business") ? <Th>Business</Th> : null}
                {has("status") ? <Th>Status</Th> : null}
                {has("source") ? <Th>Source</Th> : null}
                {has("access") ? <Th>Access</Th> : null}
              </tr>
            </thead>
            <tbody>
              {rows.map((record) => {
                const recordBusinessId = record.business_id ?? businessId;
                return (
                  <tr key={`${recordBusinessId}:${record.id}`}>
                    <Td>
                      <a
                        href={`/products/${record.id}?business_id=${encodeURIComponent(recordBusinessId)}`}
                        className="flex items-center gap-3"
                        onClick={(event) => {
                          event.preventDefault();
                          navigate(`/products/${record.id}`, recordBusinessId);
                        }}
                      >
                        {record.main_image_url ? (
                          <img
                            src={`${apiBase}${record.main_image_url}`}
                            alt=""
                            className="w-10 h-10 rounded object-cover border border-line shrink-0"
                          />
                        ) : (
                          <span className="w-10 h-10 rounded border border-line border-dashed shrink-0 bg-surface" />
                        )}
                        {record.name}
                      </a>
                    </Td>
                    {has("type") ? <Td>{PRODUCT_TYPE_LABEL[record.product_type] ?? record.product_type}</Td> : null}
                    {has("sku") ? <Td>{record.sku ?? "—"}</Td> : null}
                    {has("business") ? <Td>{record.business_name ?? businessLabel}</Td> : null}
                    {has("status") ? <Td>{record.status}</Td> : null}
                    {has("source") ? <Td>{record.is_imported ? "Imported" : "Native"}</Td> : null}
                    {has("access") ? <Td>{record.can_edit ? "Editable" : "Read-only"}</Td> : null}
                  </tr>
                );
              })}
            </tbody>
          </Table>
          {nextCursor ? (
            <button
              className="mt-2 w-full py-2.5 rounded-[10px] border border-line text-sm text-muted hover:text-text hover:border-teal/40 bg-transparent transition-colors"
              type="button"
              onClick={() =>
                setState((previous) =>
                  previous.scope === scope ? { ...previous, cursor: previous.nextCursor } : previous
                )
              }
            >
              Load more
            </button>
          ) : null}
        </ResourcePageState>
      </Panel>
    </>
  );
}
