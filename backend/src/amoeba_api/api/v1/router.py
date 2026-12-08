from fastapi import APIRouter

from amoeba_api.api.v1.endpoints.accounting import router as accounting_router
from amoeba_api.api.v1.endpoints.agents import router as agents_router
from amoeba_api.api.v1.endpoints.agent_tasks import router as agent_tasks_router
from amoeba_api.api.v1.endpoints.approvals import router as approvals_router
from amoeba_api.api.v1.endpoints.automations import router as automations_router
from amoeba_api.api.v1.endpoints.ask import router as ask_router
from amoeba_api.api.v1.endpoints.audit_events import router as audit_events_router
from amoeba_api.api.v1.endpoints.businesses import router as businesses_router
from amoeba_api.api.v1.endpoints.connectors import router as connectors_router
from amoeba_api.api.v1.endpoints.customers import router as customers_router
from amoeba_api.api.v1.endpoints.invoices import router as invoices_router
from amoeba_api.api.v1.endpoints.orders import router as orders_router
from amoeba_api.api.v1.endpoints.products import router as products_router
from amoeba_api.api.v1.endpoints.storefront import router as storefront_router
from amoeba_api.api.v1.endpoints.tax import router as tax_router
from amoeba_api.api.v1.endpoints.uploads import router as uploads_router
from amoeba_api.api.v1.endpoints.vendor_bills import router as vendor_bills_router
from amoeba_api.api.v1.endpoints.vendors import router as vendors_router
from amoeba_api.api.v1.endpoints.roles import router as roles_router
from amoeba_api.api.v1.endpoints.scheduled_jobs import router as scheduled_jobs_router
from amoeba_api.api.v1.endpoints.search import router as search_router
from amoeba_api.api.v1.endpoints.setup import router as setup_router
from amoeba_api.api.v1.endpoints.workspace import router as workspace_router


api_v1_router = APIRouter()
api_v1_router.include_router(roles_router)
api_v1_router.include_router(agents_router)
api_v1_router.include_router(agent_tasks_router)
api_v1_router.include_router(approvals_router)
api_v1_router.include_router(automations_router)
api_v1_router.include_router(scheduled_jobs_router)
api_v1_router.include_router(audit_events_router)
api_v1_router.include_router(search_router)
api_v1_router.include_router(ask_router)
api_v1_router.include_router(workspace_router)
api_v1_router.include_router(businesses_router)
api_v1_router.include_router(invoices_router)
api_v1_router.include_router(orders_router)
api_v1_router.include_router(customers_router)
api_v1_router.include_router(vendors_router)
api_v1_router.include_router(vendor_bills_router)
api_v1_router.include_router(products_router)
api_v1_router.include_router(uploads_router)
api_v1_router.include_router(storefront_router)
api_v1_router.include_router(accounting_router)
api_v1_router.include_router(tax_router)
api_v1_router.include_router(connectors_router)
api_v1_router.include_router(setup_router)
