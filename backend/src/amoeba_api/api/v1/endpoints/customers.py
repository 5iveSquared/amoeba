"""Customer routes for the configured UAT business."""

from amoeba_api.api.v1.endpoints.parties import register_party_routes


router = register_party_routes(role="customer")
