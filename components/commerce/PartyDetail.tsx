"use client";

import { useEffect, useState } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import { PartyForm } from "@/components/commerce/PartyForm";
import { partyLabel, partyPath, type PartyDetail as PartyRecord, type PartyRole } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { DetailRow } from "@/components/ui/DetailRow";

export function PartyDetail({
  role,
  businessId,
  partyId,
  businessLabel,
  client,
  navigate
}: {
  role: PartyRole;
  businessId: string;
  partyId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string, replace?: boolean) => void;
}) {
  const [party, setParty] = useState<PartyRecord | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [editing, setEditing] = useState(false);
  const [reloading, setReloading] = useState(0);
  const [archiving, setArchiving] = useState(false);
  const [archiveError, setArchiveError] = useState<ApiProblemError | Error | null>(null);
  const plural = partyPath(role);
  const label = partyLabel(role);

  useEffect(() => {
    if (businessId === "all") return;
    let active = true;
    setParty(null);
    setError(null);
    void client.get<PartyRecord>(`/v1/businesses/${businessId}/${plural}/${partyId}`)
      .then((response) => { if (active) setParty(response.data); })
      .catch((caught: unknown) => { if (active) setError(caught); });
    return () => { active = false; };
  }, [businessId, client, partyId, plural, reloading]);

  async function archive() {
    if (!party) return;
    setArchiving(true);
    setArchiveError(null);
    try {
      await client.post<PartyRecord>(`/v1/businesses/${businessId}/${plural}/${party.id}/archive`, { expected_version: party.version });
      navigate(`/${plural}`, businessId, true);
    } catch (caught) {
      setArchiveError(caught instanceof ApiProblemError ? caught : new Error(`The server could not archive this ${label}.`));
    } finally {
      setArchiving(false);
    }
  }

  if (businessId === "all") return <Panel role="alert">Select a concrete business to view this {label}.</Panel>;
  if (!party && !error) return <Panel className="grid min-h-[220px] place-items-center text-muted" aria-live="polite">Loading {label}…</Panel>;
  if (error) {
    const detail = error instanceof ApiProblemError ? error.detail : "The server may be temporarily unavailable.";
    return <Panel role="alert"><strong>{error instanceof ApiProblemError && error.status === 404 ? `${label[0].toUpperCase()}${label.slice(1)} not found` : `We couldn’t load this ${label}.`}</strong><p className="text-muted leading-normal">{detail}</p><Button variant="primary" type="button" onClick={() => setReloading((value) => value + 1)}>Retry</Button></Panel>;
  }
  if (!party) return null;
  if (editing) return <><div className="flex items-start justify-between gap-[18px] mb-[18px]"><div><div className="text-teal text-xs font-bold uppercase">{businessLabel}</div><h1>Edit {party.display_name}</h1></div></div><PartyForm role={role} businessId={businessId} client={client} party={party} onSuccess={(saved) => { setParty(saved); setEditing(false); }} onCancel={() => setEditing(false)} onReloadLatest={() => { setEditing(false); setReloading((value) => value + 1); }} /></>;

  return (
    <>
      <div className="flex items-start justify-between gap-[18px] mb-[18px]"><div><div className="text-teal text-xs font-bold uppercase">{businessLabel}</div><h1>{party.display_name}</h1><p className="text-muted leading-normal">{label[0].toUpperCase()}{label.slice(1)} record · version {party.version}</p></div><div className="flex flex-wrap gap-2 mt-3.5">{role === "vendor" && <Button variant="primary" type="button" onClick={() => navigate(`/bills/new?vendor_id=${party.id}`, businessId)}>New Bill</Button>}{party.can_edit ? <><Button variant="ghost" type="button" onClick={() => setEditing(true)}>Edit {label}</Button><Button variant="danger" type="button" disabled={archiving} onClick={archive}>Archive {label}</Button></> : null}</div></div>
      {party.is_imported ? <Panel><strong>Imported record · Read-only</strong><p className="text-muted leading-normal">Imported records are read-only in UAT.</p></Panel> : !party.can_edit ? <Panel><strong>Read-only in this workspace</strong><p className="text-muted leading-normal">The server did not grant edit access for this record in the current workspace.</p></Panel> : null}
      {archiveError ? <Panel role="alert">{archiveError.message}{archiveError instanceof ApiProblemError && archiveError.type.endsWith("/party-version-conflict") ? <Button variant="ghost" type="button" onClick={() => { setArchiveError(null); setReloading((value) => value + 1); }}>Reload latest</Button> : null}</Panel> : null}
      <Panel><DetailRow label="Type">{party.party_type}</DetailRow><DetailRow label="Legal name">{party.legal_name ?? "Not provided"}</DetailRow><DetailRow label="Roles">{party.roles.join(", ")}</DetailRow><DetailRow label="Notes">{party.notes ?? "Not provided"}</DetailRow>{party.address ? <DetailRow label="Primary address">{[party.address.line1, party.address.line2, party.address.city, party.address.region, party.address.postal_code, party.address.country_code].filter(Boolean).join(", ")}</DetailRow> : null}{party.contacts.map((contact) => <DetailRow key={`${contact.contact_type}:${contact.value}`} label={contact.contact_type}>{contact.value}</DetailRow>)}</Panel>
      <Button variant="ghost" type="button" onClick={() => navigate(`/${plural}`, businessId)}>Back to {plural[0].toUpperCase()}{plural.slice(1)}</Button>
    </>
  );
}
