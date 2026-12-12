import logging
from rest_framework.response import Response
from . import dashboard, billing, customers, products, payments, inventory, reports, users, settings, quotations

logger = logging.getLogger(__name__)

RESOURCE_HANDLERS = {
    'auth': users.handle,
    'dashboard': dashboard.handle,
    'notifications': dashboard.handle,
    'invoices': billing.handle,
    'customers': customers.handle,
    'products': products.handle,
    'categories': products.handle,
    'receipts': payments.handle,
    'payments': payments.handle,
    'commitments': payments.handle,
    'inventory': inventory.handle,
    'stock_movements': inventory.handle,
    'audit_logs': inventory.handle,
    'users': users.handle,
    'settings': settings.handle,
    'templates': settings.handle,
    'reports': reports.handle,
    'billing_config': settings.handle,
    'invoice_logos': settings.handle,
    'quotations': quotations.handle,
}

def dispatch(request, resource, item_id=None, action=None):
    """Route API requests to the handler module for the selected workspace tab."""
    try:
        handler = RESOURCE_HANDLERS.get(resource)
        if handler is None:
            from ..views import _resource_router
            return _resource_router(request, resource, item_id, action)
        return handler(request, resource, item_id, action)
    except Exception:
        logger.exception('Unhandled API error in %s handler', resource)
        return Response({'message': 'The request could not be completed. Please try again.'}, status=500)
