from ..views import _resource_router

def handle(request, resource, item_id=None, action=None):
    # Inventory quantities, stock movement history, and admin audit records.
    return _resource_router(request, resource, item_id, action)
