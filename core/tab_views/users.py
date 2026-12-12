from django.contrib.auth.hashers import check_password, make_password
from django.conf import settings
from rest_framework.response import Response
from ..db import get_db, scope
from ..views import _resource_router

def handle(request, resource, item_id=None, action=None):
    """Serve user administration and the signed-in user's password change."""
    if resource == 'auth' and item_id == 'change-password' and request.method == 'POST':
        try:
            current_password = str(request.data.get('current_password', ''))
            new_password = str(request.data.get('new_password', ''))
            if len(new_password) < 8:
                return Response({'message': 'New password must contain at least 8 characters.'}, status=400)
            db = get_db()
            user = db.users.find_one(scope({'username': request.auth.get('username')}))
            if not user or not check_password(current_password, user.get('password_hash', '')):
                return Response({'message': 'Current password is incorrect.'}, status=400)
            db.users.update_one({'_id': user['_id'], 'business_id': settings.BUSINESS_ID}, {'$set': {'password_hash': make_password(new_password)}})
            return Response({'message': 'Password changed successfully.'})
        except Exception:
            return Response({'message': 'Unable to change password right now. Please try again.'}, status=500)
    return _resource_router(request, resource, item_id, action)
