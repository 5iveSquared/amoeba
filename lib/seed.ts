import type { AmoebaState } from "./types";

export const initialAmoebaState: AmoebaState = {
  businesses: [
    {
      id: "biz_furniture",
      name: "Furniture Making Business",
      type: "Custom furniture",
      health: "Healthy",
      modules: ["Website", "E-commerce", "Invoices", "Payments", "AI", "Approvals", "Audit Logs"],
      stripe: "Connected",
      github: "Planned"
    },
    {
      id: "biz_consulting",
      name: "Consulting Business",
      type: "Professional services",
      health: "Setup",
      modules: ["Website", "Invoices", "Payments", "AI", "Audit Logs"],
      stripe: "Connected",
      github: "Not connected"
    },
    {
      id: "biz_tax",
      name: "Tax Preparation Business",
      type: "Tax services",
      health: "Planned",
      modules: ["Website", "Invoices", "Tax Prep", "Documents", "Approvals"],
      stripe: "Needs setup",
      github: "Not connected"
    }
  ],
  websites: [
    {
      id: "web_furniture",
      businessId: "biz_furniture",
      name: "Driftline Furniture",
      type: "Structured storefront",
      status: "Draft",
      domain: "driftline.local",
      pages: 5,
      sections: ["Header", "Hero", "Featured product", "Custom order form", "FAQ", "Footer"],
      lastDeployed: "Not published"
    },
    {
      id: "web_consulting",
      businessId: "biz_consulting",
      name: "Apex Advisory",
      type: "Services website",
      status: "Published",
      domain: "apexadvisory.local",
      pages: 4,
      sections: ["Header", "Services", "Lead form", "Case studies", "Footer"],
      lastDeployed: "Jul 18, 2026"
    }
  ],
  products: [
    {
      id: "prod_table",
      businessId: "biz_furniture",
      name: "Custom Walnut Dining Table",
      sku: "WAL-DIN-001",
      price: 3850,
      inventory: "Made to order",
      category: "Furniture",
      status: "Draft",
      channel: "Website",
      seoScore: 68,
      description: "Hand-built walnut dining table with custom sizing, finish options, and a six-week production window.",
      aiDrafted: false
    },
    {
      id: "prod_console",
      businessId: "biz_furniture",
      name: "Ash Entry Console",
      sku: "ASH-CON-014",
      price: 1450,
      inventory: "2 available",
      category: "Furniture",
      status: "Active",
      channel: "Website",
      seoScore: 82,
      description: "A slim ash console table for entryways, finished by hand and ready to ship.",
      aiDrafted: true
    },
    {
      id: "svc_strategy",
      businessId: "biz_consulting",
      name: "Business Systems Audit",
      sku: "SVC-AUDIT",
      price: 2500,
      inventory: "Service",
      category: "Consulting",
      status: "Active",
      channel: "Website",
      seoScore: 76,
      description: "A fixed-scope operating systems audit for solo founders and small firms.",
      aiDrafted: false
    }
  ],
  customers: [
    {
      id: "cust_sarah",
      businessId: "biz_furniture",
      name: "Sarah Chen",
      email: "sarah@example.com",
      relationship: "Furniture client",
      lifetimeValue: 3850,
      tags: ["Custom order", "Dining room"],
      sentiment: "Positive"
    },
    {
      id: "cust_james",
      businessId: "biz_consulting",
      name: "James Park",
      email: "james@example.com",
      relationship: "Consulting client",
      lifetimeValue: 2500,
      tags: ["Retainer candidate"],
      sentiment: "Neutral"
    }
  ],
  orders: [
    {
      id: "ord_table",
      businessId: "biz_furniture",
      number: "ORD-1042",
      customerId: "cust_sarah",
      productId: "prod_table",
      status: "New",
      paymentStatus: "Not invoiced",
      fulfillmentStatus: "Design review",
      total: 3850,
      date: "Jul 22, 2026",
      notes: "Customer requested a 96 inch table with a matte oil finish."
    }
  ],
  invoices: [
    {
      id: "inv_consulting",
      businessId: "biz_consulting",
      number: "INV-2201",
      customerId: "cust_james",
      orderId: null,
      status: "Sent",
      amount: 2500,
      dueDate: "Aug 05, 2026",
      paymentLink: true,
      notes: "Systems audit deposit invoice."
    }
  ],
  payments: [],
  transactions: [
    {
      id: "txn_consulting",
      businessId: "biz_consulting",
      date: "Jul 20, 2026",
      type: "Invoice payment",
      source: "Stripe",
      amount: 2500,
      status: "Cleared",
      linked: "INV-2201",
      category: "Service revenue",
      taxCategory: "Schedule C income",
      aiSuggestion: "Matched to consulting invoice deposit."
    },
    {
      id: "txn_lumber",
      businessId: "biz_furniture",
      date: "Jul 21, 2026",
      type: "Expense",
      source: "Bank import",
      amount: -640,
      status: "Suggested",
      linked: "Receipt R-7742",
      category: "Cost of goods sold",
      taxCategory: "Materials",
      aiSuggestion: "Likely walnut lumber purchase for ORD-1042."
    }
  ],
  approvals: [
    {
      id: "appr_seed_publish",
      businessId: "biz_furniture",
      type: "publish_website",
      title: "Publish Driftline homepage",
      summary: "Amoeba Designer prepared the first furniture storefront draft for review.",
      targetId: "web_furniture",
      risk: "Medium",
      status: "Pending",
      impact: "Website visitors will see the new product-focused homepage."
    }
  ],
  agentTasks: [
    {
      id: "task_copy",
      businessId: "biz_furniture",
      agent: "Product Content Agent",
      task: "Drafted SEO copy for dining table page",
      status: "Ready for review",
      time: "10:42 AM"
    },
    {
      id: "task_invoice",
      businessId: "biz_furniture",
      agent: "Invoice Assistant",
      task: "Detected order ready for invoice",
      status: "Suggested",
      time: "10:39 AM"
    },
    {
      id: "task_consulting",
      businessId: "biz_consulting",
      agent: "CRM Agent",
      task: "Summarized consulting client conversation",
      status: "Complete",
      time: "9:58 AM"
    }
  ],
  audit: [
    {
      id: "log_1",
      businessId: "biz_furniture",
      time: "10:44 AM",
      actor: "Amoeba Designer",
      action: "Approval requested",
      detail: "Publish Driftline homepage",
      risk: "Medium"
    },
    {
      id: "log_2",
      businessId: "biz_furniture",
      time: "10:42 AM",
      actor: "Product Content Agent",
      action: "AI draft generated",
      detail: "SEO copy for Custom Walnut Dining Table",
      risk: "Low"
    },
    {
      id: "log_3",
      businessId: "biz_furniture",
      time: "10:36 AM",
      actor: "Alex Rivera",
      action: "Order created",
      detail: "ORD-1042 for Sarah Chen",
      risk: "Low"
    }
  ],
  documents: [
    {
      id: "doc_receipt",
      businessId: "biz_furniture",
      name: "Walnut lumber receipt",
      type: "Receipt",
      linkedRecord: "txn_lumber",
      uploadedAt: "Jul 21, 2026",
      aiSummary: "Material purchase likely tied to custom dining table order.",
      taxRelevance: "Potential COGS support",
      security: "Standard"
    },
    {
      id: "doc_w9",
      businessId: "biz_tax",
      name: "Client W-9 packet",
      type: "W-9",
      linkedRecord: "Tax prep intake",
      uploadedAt: "Jul 18, 2026",
      aiSummary: "Sensitive tax identity document. Masked by default.",
      taxRelevance: "Required for CPA export",
      security: "Sensitive"
    }
  ]
};
