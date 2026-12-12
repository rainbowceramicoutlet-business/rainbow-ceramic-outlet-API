from ..views import _resource_router

def handle(request, resource, item_id=None, action=None):
    # Invoice issuance, validation, stock deduction, and invoice audit trail.
    return _resource_router(request, resource, item_id, action)
