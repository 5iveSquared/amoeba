"use client";

import { cloneElement, useRef, useState, type FormEvent, type ReactElement } from "react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import { partyLabel, partyPath, type PartyDetail, type PartyInput, type PartyRole } from "@/components/commerce/types";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Field as UiField, FieldGrid, FieldSection, Input, Select, Textarea } from "@/components/ui/Form";

type FieldErrors = Record<string, string>;

const editableFields = ["display_name", "legal_name", "email", "phone", "mobile", "website", "notes"] as const;

function inputFromParty(party?: PartyDetail): PartyInput {
  const contact = (kind: string) => party?.contacts.find((item) => item.contact_type === kind)?.value ?? "";
  return {
    party_type: party?.party_type ?? "organization",
    display_name: party?.display_name ?? "",
    legal_name: party?.legal_name ?? "",
    email: contact("email"),
    phone: contact("phone"),
    mobile: contact("mobile"),
    website: contact("website"),
    notes: party?.notes ?? "",
    address: party?.address ?? undefined
  };
}

function createPayload(input: PartyInput) {
  const { address, ...fields } = input;
  const payload: Record<string, unknown> = Object.fromEntries(
    Object.entries(fields).filter(([, value]) => value !== "" && value !== undefined)
  );
  const compactAddress = Object.fromEntries(
    Object.entries(address ?? {}).filter(([, value]) => value !== "" && value !== undefined && value !== null)
  );
  if (Object.keys(compactAddress).length) {
    payload.address = compactAddress;
  }
  return payload;
}

function patchPayload(input: PartyInput, initial: PartyInput, version: number) {
  const payload: Record<string, unknown> = { expected_version: version };
  for (const field of editableFields) {
    if (input[field] !== initial[field]) {
      payload[field] = input[field];
    }
  }
  const addressFields = new Set([...Object.keys(initial.address ?? {}), ...Object.keys(input.address ?? {})]);
  const address = Object.fromEntries(
    Array.from(addressFields).flatMap((field) => {
      const key = field as keyof NonNullable<PartyInput["address"]>;
      const nextValue = input.address?.[key] ?? "";
      const previousValue = initial.address?.[key] ?? "";
      return nextValue !== previousValue ? [[field, nextValue]] : [];
    })
  );
  if (Object.keys(address).length) {
    payload.address = address;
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

export function PartyForm({
  role,
  businessId,
  client,
  party,
  defaultDisplayName,
  onSuccess,
  onCancel,
  onReloadLatest
}: {
  role: PartyRole;
  businessId: string;
  client: AmoebaApiClient;
  party?: PartyDetail;
  defaultDisplayName?: string;
  onSuccess: (party: PartyDetail) => void;
  onCancel?: () => void;
  onReloadLatest?: () => void;
}) {
  const baseline = useRef<PartyInput>({
    ...inputFromParty(party),
    display_name: party?.display_name ?? defaultDisplayName ?? "",
  });
  const [input, setInput] = useState(() => baseline.current);
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [isStaleVersion, setIsStaleVersion] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const createIdempotencyKey = useRef<string | null>(null);

  const isEdit = Boolean(party);
  const label = partyLabel(role);
  const normalizedInput = { ...input, display_name: input.display_name.trim() };
  const editPayload = party ? patchPayload(normalizedInput, baseline.current, party.version) : null;
  const isDirty = editPayload ? Object.keys(editPayload).length > 1 : false;

  function update(field: keyof PartyInput, value: string) {
    if (!isEdit) {
      createIdempotencyKey.current = null;
    }
    setInput((current) => ({ ...current, [field]: value }));
  }

  function updateAddress(field: string, value: string) {
    if (!isEdit) {
      createIdempotencyKey.current = null;
    }
    setInput((current) => ({ ...current, address: { ...current.address, [field]: value } }));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!input.display_name.trim()) {
      setError("Display name is required.");
      setFieldErrors({ display_name: "Display name is required." });
      return;
    }
    // Vendors require an email (the field is marked required above, and both
    // the create and update service guards enforce it server-side).
    if (role === "vendor" && !(input.email ?? "").trim()) {
      setError("Email is required for vendors.");
      setFieldErrors({ email: "Email is required for vendors." });
      return;
    }
    if (party && !isDirty) {
      return;
    }
    setSubmitting(true);
    setError(null);
    setFieldErrors({});
    setIsStaleVersion(false);
    const path = `/v1/businesses/${businessId}/${partyPath(role)}${party ? `/${party.id}` : ""}`;
    try {
      const response = party
        ? await client.patch<PartyDetail>(path, patchPayload(normalizedInput, baseline.current, party.version))
        : await client.post<PartyDetail>(
            path,
            createPayload(normalizedInput),
            { idempotencyKey: createIdempotencyKey.current ?? (createIdempotencyKey.current = `party_${crypto.randomUUID()}`) }
          );
      baseline.current = inputFromParty(response.data);
      setInput(baseline.current);
      onSuccess(response.data);
    } catch (caught) {
      setError(caught instanceof ApiProblemError ? caught.detail : "The server could not save this record.");
      if (caught instanceof ApiProblemError) {
        setFieldErrors(problemFieldErrors(caught));
        setIsStaleVersion(caught.type.endsWith("/party-version-conflict"));
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (businessId === "all") {
    return (
      <Panel role="alert">
        <strong>Select one business to create a record</strong>
        <p className="text-muted leading-normal">Choose a concrete business workspace before creating a {label}.</p>
        <Button variant="primary" type="button" disabled>
          Create {label}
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
            <Field id="party-type" label="Party type" error={fieldErrors.party_type}>
              <Select
                id="party-type"
                value={input.party_type}
                onChange={(event) => update("party_type", event.target.value)}
                disabled={isEdit}
              >
                <option value="organization">Organization</option>
                <option value="person">Person</option>
              </Select>
            </Field>
            <Field id="party-display-name" label="Display name" error={fieldErrors.display_name} required>
              <Input
                id="party-display-name"
                value={input.display_name}
                onChange={(event) => update("display_name", event.target.value)}
              />
            </Field>
            <Field id="party-legal-name" label="Legal name" error={fieldErrors.legal_name}>
              <Input
                id="party-legal-name"
                value={input.legal_name}
                onChange={(event) => update("legal_name", event.target.value)}
              />
            </Field>
          </FieldGrid>
        </FieldSection>

        <FieldSection title="Contact">
          <FieldGrid>
            <Field id="party-email" label="Email" error={fieldErrors.email} required={role === "vendor"}>
              <Input
                id="party-email"
                type="email"
                value={input.email}
                onChange={(event) => update("email", event.target.value)}
              />
            </Field>
            <Field id="party-website" label="Website" error={fieldErrors.website}>
              <Input
                id="party-website"
                value={input.website}
                onChange={(event) => update("website", event.target.value)}
              />
            </Field>
            <Field id="party-phone" label="Phone" error={fieldErrors.phone}>
              <Input
                id="party-phone"
                value={input.phone}
                onChange={(event) => update("phone", event.target.value)}
              />
            </Field>
            <Field id="party-mobile" label="Mobile" error={fieldErrors.mobile}>
              <Input
                id="party-mobile"
                value={input.mobile}
                onChange={(event) => update("mobile", event.target.value)}
              />
            </Field>
          </FieldGrid>
        </FieldSection>

        <FieldSection title="Address">
          <FieldGrid>
            <Field id="party-address-line1" label="Address line 1" error={fieldErrors["address.line1"]} wide>
              <Input
                id="party-address-line1"
                value={input.address?.line1 ?? ""}
                onChange={(event) => updateAddress("line1", event.target.value)}
              />
            </Field>
            <Field id="party-address-city" label="City" error={fieldErrors["address.city"]}>
              <Input
                id="party-address-city"
                value={input.address?.city ?? ""}
                onChange={(event) => updateAddress("city", event.target.value)}
              />
            </Field>
            <Field id="party-address-region" label="Region" error={fieldErrors["address.region"]}>
              <Input
                id="party-address-region"
                value={input.address?.region ?? ""}
                onChange={(event) => updateAddress("region", event.target.value)}
              />
            </Field>
            <Field id="party-address-postal-code" label="Postal code" error={fieldErrors["address.postal_code"]}>
              <Input
                id="party-address-postal-code"
                value={input.address?.postal_code ?? ""}
                onChange={(event) => updateAddress("postal_code", event.target.value)}
              />
            </Field>
            <Field id="party-address-country-code" label="Country code" error={fieldErrors["address.country_code"]}>
              <Input
                id="party-address-country-code"
                value={input.address?.country_code ?? ""}
                onChange={(event) => updateAddress("country_code", event.target.value.toUpperCase())}
                maxLength={2}
              />
            </Field>
          </FieldGrid>
        </FieldSection>

        <FieldSection title="Notes">
          <Field id="party-notes" label="Notes" error={fieldErrors.notes}>
            <Textarea
              id="party-notes"
              value={input.notes}
              onChange={(event) => update("notes", event.target.value)}
            />
          </Field>
        </FieldSection>

        <div className="flex flex-wrap gap-2 mt-3.5">
          <Button variant="primary" type="submit" disabled={submitting || (isEdit && !isDirty)}>
            {submitting ? "Saving…" : isEdit ? `Save ${label}` : `Create ${label}`}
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

function Field({
  id,
  label,
  error,
  wide,
  required,
  children
}: {
  id: string;
  label: string;
  error?: string;
  wide?: boolean;
  required?: boolean;
  children: ReactElement<Record<string, unknown>>;
}) {
  const errorId = `${id}-error`;
  const childProps: Record<string, unknown> = {};
  if (error) {
    childProps["aria-describedby"] = errorId;
    childProps["aria-invalid"] = true;
  }
  if (required) {
    childProps["aria-required"] = true;
  }
  return (
    <UiField htmlFor={id} label={label} required={required} wide={wide} error={error}>
      {cloneElement(children, childProps)}
    </UiField>
  );
}
