"use client";

import { useEffect, useMemo, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ResourcePageState } from "@/components/commerce/ResourcePageState";
import { partyLabel, partyPath, type PartyRole, type WorkspacePartySummary } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

type ListState = {
  scope: string;
  cursor: string | null;
  records: WorkspacePartySummary[] | null;
  nextCursor: string | null;
};

function dedupeRecords(records: WorkspacePartySummary[], fallbackBusinessId: string) {
  return Array.from(new Map(records.map((record) => [`${record.business_id ?? fallbackBusinessId}:${record.id}`, record])).values());
}

export function PartyList({ role, businessId, businessLabel, client, navigate }: {
  role: PartyRole;
  businessId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
}) {
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const plural = partyPath(role);
  const scope = `${role}:${businessId}`;
  const [state, setState] = useState<ListState>({ scope, cursor: null, records: null, nextCursor: null });
  const [error, setError] = useState<{ scope: string; value: unknown } | null>(null);
  const [retry, setRetry] = useState(0);
  const stateIsCurrent = state.scope === scope;
  const cursor = stateIsCurrent ? state.cursor : null;
  const records = stateIsCurrent ? state.records : null;
  const nextCursor = stateIsCurrent ? state.nextCursor : null;
  const currentError = error?.scope === scope ? error.value : null;

  useEffect(() => {
    let active = true;
    const requestCursor = cursor;
    setError({ scope, value: null });
    const params = new URLSearchParams();
    if (businessId === "all") params.set("business_id", "all");
    params.set("limit", "50");
    if (submittedSearch) params.set("search", submittedSearch);
    if (requestCursor) params.set("cursor", requestCursor);
    const path = businessId === "all" ? `/v1/workspace/${plural}?${params}` : `/v1/businesses/${businessId}/${plural}?${params}`;
    void client.get<WorkspacePartySummary[]>(path).then((response) => {
      if (!active) return;
      setState((previous) => ({
        scope,
        cursor: requestCursor,
        records: dedupeRecords(requestCursor && previous.scope === scope ? [...(previous.records ?? []), ...response.data] : response.data, businessId),
        nextCursor: typeof response.meta?.next_cursor === "string" ? response.meta.next_cursor : null
      }));
    }).catch((caught: unknown) => {
      if (active) setError({ scope, value: caught });
    });
    return () => { active = false; };
  }, [businessId, client, cursor, plural, retry, scope, submittedSearch]);

  const rows = useMemo(() => records ?? [], [records]);
  const title = role === "customer" ? "Customer CRM" : "Vendors";
  const tableName = role === "customer" ? "Customers" : "Vendors";
  function submitSearch(event: React.FormEvent) {
    event.preventDefault();
    setState({ scope, cursor: null, records: null, nextCursor: null });
    setSubmittedSearch(search.trim());
  }

  return <>
    <div className="flex items-start justify-between gap-[18px] mb-[18px]"><div><div className="text-teal text-xs font-bold uppercase">{businessLabel}</div><h1>{title}</h1><p className="text-muted leading-normal">Server-backed {plural} in your authorized workspace.</p></div><div className="flex flex-wrap gap-2 mt-3.5"><Button variant="primary" type="button" disabled={businessId === "all"} onClick={() => navigate(`/${plural}/new`, businessId)}>Create {partyLabel(role)}</Button></div></div>
    <Panel>
      <form className="grid grid-cols-[minmax(0,1fr)_auto] gap-2.5 mt-3" onSubmit={submitSearch}><label htmlFor={`${role}-search`}>Search {plural}<input id={`${role}-search`} value={search} onChange={(event) => setSearch(event.target.value)} /></label><Button variant="ghost" type="submit">Search</Button></form>
      <ResourcePageState loading={records === null && !currentError} error={currentError} empty={records !== null && rows.length === 0} retry={() => setRetry((value) => value + 1)}>
        <Table><caption>{tableName}</caption><thead><tr><Th>Name</Th><Th>Business</Th><Th>Roles</Th><Th>Source</Th><Th>Access</Th></tr></thead><tbody>{rows.map((record) => {
          const recordBusinessId = record.business_id ?? businessId;
          return <tr key={`${recordBusinessId}:${record.id}`}><Td><a href={`/${plural}/${record.id}?business_id=${encodeURIComponent(recordBusinessId)}`} onClick={(event) => { event.preventDefault(); navigate(`/${plural}/${record.id}`, recordBusinessId); }}>{record.display_name}</a></Td><Td>{record.business_name ?? businessLabel}</Td><Td>{record.roles.join(", ")}</Td><Td>{record.is_imported ? "Imported" : "Native"}</Td><Td>{record.can_edit ? "Editable" : "Read-only"}</Td></tr>;
        })}</tbody></Table>
        {nextCursor ? <Button variant="ghost" type="button" onClick={() => setState((previous) => previous.scope === scope ? { ...previous, cursor: previous.nextCursor } : previous)}>Load more</Button> : null}
      </ResourcePageState>
    </Panel>
  </>;
}
