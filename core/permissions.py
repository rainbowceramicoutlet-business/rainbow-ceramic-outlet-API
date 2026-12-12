from rest_framework.permissions import BasePermission
class RolePermission(BasePermission):
    def has_permission(self, request, view):
        role = request.auth.get('role') if request.auth else None
        resource = view.kwargs.get('resource')
        method = request.method
        if resource == 'dashboard': return role in ('Admin','Accounts','Accountant')
        if resource == 'customers' and method == 'DELETE': return role == 'Admin'
        if resource == 'customers' and method == 'PATCH':
            # Reactivation is allowed to all operational roles; deactivation only Admin.
            data = request.data or {}
            if data.get('active') is False: return role == 'Admin'
            return role in ('Admin','Accountant','Accounts','Biller')
        if resource in ('users','settings','audit','invoice_logos') and role != 'Admin': return False
        if resource == 'templates' and method in ('POST','PATCH','PUT','DELETE') and role != 'Admin': return False
        if resource == 'products' and method == 'DELETE': return role == 'Admin'
        if resource == 'products' and method in ('POST','PATCH','PUT'): return role in ('Admin','Accounts','Accountant')
        if resource == 'inventory' and method in ('POST','PATCH','PUT'): return role in ('Admin','Accounts','Accountant')
        if resource == 'invoices' and method in ('PATCH','PUT'): return role in ('Admin','Accounts','Accountant')
        return role in ('Admin','Accounts','Accountant','Biller')
