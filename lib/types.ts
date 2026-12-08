export type BusinessId = string;

export type Business = {
  id: BusinessId;
  name: string;
  type: string;
  health: "Healthy" | "Setup" | "Planned";
  modules: string[];
  stripe: "Connected" | "Needs setup" | "Not connected";
  github: "Connected" | "Planned" | "Not connected";
};

export type Website = {
  id: string;
  businessId: BusinessId;
  name: string;
  type: string;
  status: "Draft" | "Published";
  domain: string;
  pages: number;
  sections: string[];
  lastDeployed: string;
};

export type ProductService = {
  id: string;
  businessId: BusinessId;
  name: string;
  sku: string;
  price: number;
  inventory: string;
  category: string;
  status: "Draft" | "Active" | "Archived";
  channel: string;
  seoScore: number;
  description: string;
  aiDrafted: boolean;
};

export type Customer = {
  id: string;
  businessId: BusinessId;
  name: string;
  email: string;
  relationship: string;
  lifetimeValue: number;
  tags: string[];
  sentiment: "Positive" | "Neutral" | "Needs review";
};

export type OrderLead = {
  id: string;
  businessId: BusinessId;
  number: string;
  customerId: string;
  productId: string;
  status: "New" | "Paid" | "Processing" | "Cancelled";
  paymentStatus: "Not invoiced" | "Invoice drafted" | "Paid";
  fulfillmentStatus: string;
  total: number;
  date: string;
  notes: string;
};

export type Invoice = {
  id: string;
  businessId: BusinessId;
  number: string;
  customerId: string;
  orderId: string | null;
  status: "Draft" | "Sent" | "Paid" | "Overdue" | "Void";
  amount: number;
  dueDate: string;
  paymentLink: boolean;
  notes: string;
};

export type Payment = {
  id: string;
  businessId: BusinessId;
  invoiceId: string;
  amount: number;
  source: "Stripe" | "Manual";
  status: "Pending" | "Cleared";
};

export type Transaction = {
  id: string;
  businessId: BusinessId;
  date: string;
  type: string;
  source: string;
  amount: number;
  status: "Uncategorized" | "Suggested" | "Cleared" | "Reconciled";
  linked: string;
  category: string;
  taxCategory: string;
  aiSuggestion: string;
};

export type Approval = {
  id: string;
  businessId: BusinessId;
  type: "publish_website" | "send_invoice" | "mark_paid" | "cancel_order" | "change_category";
  title: string;
  summary: string;
  targetId: string;
  risk: "Low" | "Medium" | "High";
  status: "Pending" | "Approved" | "Rejected";
  impact: string;
};

export type AgentTask = {
  id: string;
  businessId: BusinessId;
  agent: string;
  task: string;
  status: "Ready for review" | "Suggested" | "Complete";
  time: string;
};

export type AuditLog = {
  id: string;
  businessId: BusinessId;
  time: string;
  actor: string;
  action: string;
  detail: string;
  risk: "Low" | "Medium" | "High";
};

export type DocumentRecord = {
  id: string;
  businessId: BusinessId;
  name: string;
  type: string;
  linkedRecord: string;
  uploadedAt: string;
  aiSummary: string;
  taxRelevance: string;
  security: "Standard" | "Sensitive" | "Restricted";
};

export type AmoebaState = {
  businesses: Business[];
  websites: Website[];
  products: ProductService[];
  customers: Customer[];
  orders: OrderLead[];
  invoices: Invoice[];
  payments: Payment[];
  transactions: Transaction[];
  approvals: Approval[];
  agentTasks: AgentTask[];
  audit: AuditLog[];
  documents: DocumentRecord[];
};
