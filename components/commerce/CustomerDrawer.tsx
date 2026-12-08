"use client";

import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { Drawer } from "@/components/commerce/Drawer";
import { PartyForm } from "@/components/commerce/PartyForm";
import type { PartyDetail } from "@/components/commerce/types";

export function CustomerDrawer({
  open,
  onClose,
  businessId,
  businessLabel,
  client,
  onSuccess,
}: {
  open: boolean;
  onClose: () => void;
  businessId: string;
  businessLabel: string;
  client: AmoebaApiClient;
  onSuccess: (party: PartyDetail) => void;
}) {
  function handleSuccess(party: PartyDetail) {
    onSuccess(party);
    onClose();
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title="New Customer"
      subtitle="Fill in what you have — you can add more later"
    >
      <PartyForm
        role="customer"
        businessId={businessId}
        client={client}
        onSuccess={handleSuccess}
        onCancel={onClose}
      />
    </Drawer>
  );
}
