import type { GmailSyncHealth } from "@/lib/gmail-sync";

export type { GmailScanResult, GmailSyncHealth } from "@/lib/gmail-sync";

export type PartyRole = "customer" | "vendor";

export type PartyAddress = {
  line1?: string | null;
  line2?: string | null;
  city?: string | null;
  region?: string | null;
  postal_code?: string | null;
  country_code?: string | null;
};

export type PartyContact = {
  contact_type: string;
  value: string;
  is_primary: boolean;
};

export type PartySummary = {
  id: string;
  party_type: "person" | "organization";
  display_name: string;
  legal_name?: string | null;
  roles: PartyRole[];
  version: number;
  is_imported: boolean;
  can_edit: boolean;
};

export type WorkspacePartySummary = PartySummary & {
  business_id: string;
  business_name: string;
};

export type PartyDetail = PartySummary & {
  notes?: string | null;
  contacts: PartyContact[];
  address?: PartyAddress | null;
};

export type PartyInput = {
  party_type: "person" | "organization";
  display_name: string;
  legal_name?: string;
  email?: string;
  phone?: string;
  mobile?: string;
  website?: string;
  notes?: string;
  address?: PartyAddress;
};

export function partyLabel(role: PartyRole) {
  return role === "customer" ? "customer" : "vendor";
}

export function partyPath(role: PartyRole) {
  return role === "customer" ? "customers" : "vendors";
}

export type ProductType = "product" | "service" | "digital";

export type ProductPriceInput = {
  currency: string;
  amount: string;
  price_type: string;
};

export type ProductPrice = ProductPriceInput & {
  id: string;
  version: number;
};

export type CollectionRef = {
  id: string;
  name: string;
};

export type LedgerAccountRef = {
  id: string;
  account_code: string;
  name: string;
};

export type TaxCodeRef = {
  id: string;
  tax_code: string;
  name: string;
};

export type ProductSummary = {
  id: string;
  product_type: ProductType;
  name: string;
  sku?: string | null;
  status: string;
  version: number;
  is_imported: boolean;
  can_edit: boolean;
  main_image_url?: string | null;
};

export type WorkspaceProductSummary = ProductSummary & {
  business_id: string;
  business_name: string;
};

export type ProductDetail = ProductSummary & {
  description?: string | null;
  sales_enabled: boolean;
  purchase_enabled: boolean;
  income_account_id?: string | null;
  expense_account_id?: string | null;
  default_tax_code_id?: string | null;
  income_account?: LedgerAccountRef | null;
  expense_account?: LedgerAccountRef | null;
  default_tax_code?: TaxCodeRef | null;
  collections: CollectionRef[];
  prices: ProductPrice[];
  images: ProductImageRead[];
};

export type ProductInput = {
  product_type: ProductType;
  name: string;
  description: string;
  sku: string;
  status: "draft" | "active";
  sales_enabled: boolean;
  purchase_enabled: boolean;
  collection_ids: string[];
  prices: ProductPriceInput[];
};

export type CollectionSummary = {
  id: string;
  name: string;
  slug: string;
  status: string;
};

export type FileObjectRead = {
  id: string;
  original_filename: string | null;
  content_type: string;
  size_bytes: number;
  file_url: string;
  public_url: string | null;
};

export type ProductImageRead = {
  id: string; // document_link id
  file_object_id: string;
  relationship: "main_image" | "gallery";
  original_filename: string | null;
  content_type: string;
  size_bytes: number;
  file_url: string;
  public_url: string | null;
};

// ── Order types ────────────────────────────────────────────────────────────────

export type OrderLine = {
  id: string;
  line_number: number;
  product_id?: string | null;
  description: string;
  quantity: string;
  unit_price: string;
  discount_amount: string;
  tax_code_id?: string | null;
  subtotal: string;
  tax_amount: string;
  total: string;
};

export type OrderStatusHistory = {
  id: string;
  from_status?: string | null;
  to_status: string;
  changed_at: string;
  reason?: string | null;
};

export type LinkedInvoice = {
  id: string;
  invoice_number: string;
  status: string;
  total: string;
  currency: string;
};

export type OrderCustomer = {
  id: string;
  display_name: string;
};

export type OrderSummary = {
  id: string;
  business_id: string;
  business_name: string;
  order_number: string;
  customer_name?: string | null;
  status: string;
  currency: string;
  total: string;
  version: number;
  is_imported: boolean;
  can_edit: boolean;
  order_date?: string | null;
  quote_valid_until?: string | null;
};

export type OrderDetail = {
  id: string;
  business_id: string;
  order_number: string;
  customer?: OrderCustomer | null;
  status: string;
  currency: string;
  notes?: string | null;
  quote_valid_until?: string | null;
  sent_at?: string | null;
  confirmed_at?: string | null;
  cancelled_at?: string | null;
  subtotal: string;
  discount_total: string;
  tax_total: string;
  total: string;
  version: number;
  is_imported: boolean;
  can_edit: boolean;
  can_submit_quote: boolean;
  can_send: boolean;
  can_confirm: boolean;
  can_cancel: boolean;
  lines: OrderLine[];
  status_history: OrderStatusHistory[];
  linked_invoices: LinkedInvoice[];
};

export type DraftLineInput = {
  product_id?: string | null;
  description: string;
  quantity: string;
  unit_price: string;
  discount_amount?: string;
  tax_code_id?: string | null;
};

export type OrderCreateInput = {
  customer_id: string;
  currency: string;
  notes?: string;
  quote_valid_until?: string | null;
  lines: DraftLineInput[];
};

// ── Invoice types ──────────────────────────────────────────────────────────────

/** One selectable tax code, from `GET /businesses/{id}/tax-codes`. */
export type TaxCodeSummary = {
  id: string;
  tax_code: string;
  name: string;
  direction: string;
};

/**
 * A line on a new invoice. Narrower than `DraftLineInput`: `invoice_lines` has
 * no discount column, and the money a line carries is the server's to compute.
 */
export type InvoiceLineInput = {
  product_id?: string | null;
  description: string;
  quantity: string;
  unit_price: string;
  tax_code_id?: string | null;
};

/** Standalone invoice creation. The from-order path sends `order_id` instead. */
export type InvoiceCreateInput = {
  customer_id: string;
  currency: string;
  issue_date?: string;
  due_date?: string;
  customer_notes?: string;
  lines: InvoiceLineInput[];
};

export type InvoiceLine = {
  id: string;
  line_number: number;
  product_id?: string | null;
  description: string;
  quantity: string;
  unit_price: string;
  subtotal: string;
  tax_amount: string;
  total: string;
};

export type InvoiceSummary = {
  id: string;
  business_id: string;
  business_name: string;
  invoice_number: string;
  order_number?: string | null;
  customer_name?: string | null;
  status: string;
  issue_date?: string | null;
  due_date?: string | null;
  currency: string;
  total: string;
  amount_paid: string;
  amount_due: string;
};

export type InvoiceDetail = {
  id: string;
  business_id: string;
  invoice_number: string;
  order_id?: string | null;
  order_number?: string | null;
  customer_id: string;
  customer_name?: string | null;
  customer_email?: string | null;
  status: string;
  issue_date?: string | null;
  due_date?: string | null;
  sent_at?: string | null;
  paid_at?: string | null;
  currency: string;
  subtotal: string;
  tax_total: string;
  total: string;
  amount_paid: string;
  amount_due: string;
  customer_notes?: string | null;
  version: number;
  can_post: boolean;
  can_send: boolean;
  can_record_payment: boolean;
  can_void: boolean;
  lines: InvoiceLine[];
};

// ── Accounting types ───────────────────────────────────────────────────────────

export type LedgerAccount = {
  id: string;
  account_code: string;
  name: string;
  account_type: string;
  normal_balance: "debit" | "credit";
  active: boolean;
};

export type TrialBalanceLine = {
  account_code: string;
  account_name: string;
  account_type: string;
  normal_balance: string;
  debit_total: string;
  credit_total: string;
  balance: string;
};

export type TrialBalanceReport = {
  business_id: string;
  as_of: string;
  currency: string;
  lines: TrialBalanceLine[];
  total_debits: string;
  total_credits: string;
};

export type PnLLine = {
  account_code: string;
  account_name: string;
  account_type: string;
  amount: string;
};

export type PnLSection = {
  label: string;
  lines: PnLLine[];
  total: string;
};

export type PnLReport = {
  business_id: string;
  date_from: string;
  date_to: string;
  currency: string;
  income: PnLSection;
  expenses: PnLSection;
  net_profit: string;
};

export type OrderAttachmentRead = {
  id: string; // document_link id
  file_object_id: string;
  relationship: string;
  original_filename: string | null;
  content_type: string;
  size_bytes: number;
  created_at: string;
  file_url: string;
  public_url: string | null;
};

// ── Vendor Bill types ──────────────────────────────────────────────────────────

export type VendorBillLineSummary = {
  id: string;
  line_number: number;
  description: string;
  quantity: string;
  unit_price: string;
  subtotal: string;
  expense_account_id?: string | null;
};

export type VendorBillSummary = {
  id: string;
  bill_number: string;
  vendor_id: string;
  vendor_name?: string | null;
  status: string;
  bill_date?: string | null;
  due_date?: string | null;
  currency: string;
  total: string;
  amount_due: string;
  created_at: string;
  version: number;
};

export type VendorBillDetail = VendorBillSummary & {
  vendor_reference?: string | null;
  amount_paid: string;
  journal_entry_id?: string | null;
  inbox_sender_email?: string | null;
  lines: VendorBillLineSummary[];
  can_post: boolean;
  can_pay: boolean;
  can_void: boolean;
  can_edit: boolean;
  can_reset_to_draft: boolean;
};

// ── Gmail connector types ──────────────────────────────────────────────────

export type GmailConnectionStatus = "active" | "needs_reauth";

export type GmailConnection = {
  id: string;
  business_id: string;
  gmail_address: string;
  /** Retained for existing callers; equivalent to `status === "active"`. */
  is_active: boolean;
  status: GmailConnectionStatus;
  /** Absent (not null) unless `status === "needs_reauth"` — the API omits null fields. */
  needs_reauth_at?: string;
  pubsub_watch_expiry?: string;
  token_expires_at?: string;
  /** How far the inbox has been read. Absent when it never has been. */
  inbox_synced_through?: string;
  created_at: string;
  /**
   * How far behind the inbox is and whether anything is catching it up.
   *
   * Optional because an older backend omits it, and because a connection whose
   * row could not be read has no health to report. Absent must read as "not
   * known" — the whole incident was a healthy-looking connection over an inbox
   * nothing had read for forty days.
   */
  sync?: GmailSyncHealth;
};

export type EmailInboxItem = {
  id: string;
  business_id: string;
  gmail_message_id: string;
  sender_email: string;
  sender_name?: string | null;
  subject?: string | null;
  received_at?: string | null;
  classification?: string | null;
  confidence?: number | null;
  extracted_vendor?: string | null;
  extracted_amount?: string | null;
  extracted_currency?: string | null;
  extracted_due_date?: string | null;
  status: "pending_review" | "auto_drafted" | "approved" | "dismissed";
  draft_invoice_id?: string | null;
  reviewed_at?: string | null;
  last_reminder_sent_at?: string | null;
  created_at: string;
};

export type GmailSenderTrust = {
  id: string;
  business_id: string;
  sender_email: string;
  approve_count: number;
  dismiss_count: number;
  is_trusted: boolean;
  updated_at: string;
};

export type InboxList = {
  pending_review: EmailInboxItem[];
  auto_drafted: EmailInboxItem[];
};
