from ..views import _resource_router

def handle(request, resource, item_id=None, action=None):
    # Receipt numbering, payment allocations, and commitment records.
    return _resource_router(request, resource, item_id, action)
