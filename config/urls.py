from django.urls import path
from core.views import health, login_view, refresh_view, api_router
urlpatterns = [path('api/health/', health), path('api/auth/login/', login_view), path('api/auth/refresh/', refresh_view), path('api/<str:resource>/', api_router), path('api/<str:resource>/<str:item_id>/', api_router), path('api/<str:resource>/<str:item_id>/<str:action>/', api_router)]
