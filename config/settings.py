import os
import sys
from pathlib import Path
from datetime import timedelta
from dotenv import load_dotenv
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')
SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', 'unsafe-development-key-change-me')
DEBUG = os.getenv('DEBUG', 'false').lower() == 'true' and not os.getenv('VERCEL')
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv(
        'ALLOWED_HOSTS',
        'localhost,127.0.0.1,rainbowceramicdashboardapi.vercel.app,rainbowceramicdashboardui.vercel.app',
    ).split(',')
    if host.strip()
]

for vercel_host_variable in (
    'VERCEL_URL',
    'VERCEL_BRANCH_URL',
    'VERCEL_PROJECT_PRODUCTION_URL',
):
    vercel_host = os.getenv(vercel_host_variable)
    if vercel_host:
        ALLOWED_HOSTS.append(vercel_host.strip())

ALLOWED_HOSTS = list(dict.fromkeys(ALLOWED_HOSTS))

print("Allowed Hosts:", ALLOWED_HOSTS, file=sys.stderr)

INSTALLED_APPS = ['django.contrib.contenttypes','django.contrib.auth','django.contrib.sessions','django.contrib.messages','django.contrib.staticfiles','rest_framework','corsheaders','core']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware','corsheaders.middleware.CorsMiddleware','django.contrib.sessions.middleware.SessionMiddleware','django.middleware.common.CommonMiddleware','django.middleware.csrf.CsrfViewMiddleware','django.contrib.auth.middleware.AuthenticationMiddleware','django.contrib.messages.middleware.MessageMiddleware']
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND':'django.template.backends.django.DjangoTemplates','DIRS':[],'APP_DIRS':True,'OPTIONS':{'context_processors':['django.template.context_processors.request','django.contrib.auth.context_processors.auth','django.contrib.messages.context_processors.messages']}}]
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'
# MongoDB is accessed through PyMongo. Django's relational ORM is intentionally unused.
DATABASES = {'default': {'ENGINE':'django.db.backends.sqlite3','NAME': BASE_DIR / 'unused.sqlite3'}}
REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES':['core.authentication.MongoJWTAuthentication'],'DEFAULT_PERMISSION_CLASSES':['rest_framework.permissions.IsAuthenticated'],'DEFAULT_RENDERER_CLASSES':['rest_framework.renderers.JSONRenderer']}
DATA_UPLOAD_MAX_MEMORY_SIZE=16*1024*1024
SIMPLE_JWT = {'ACCESS_TOKEN_LIFETIME':timedelta(hours=1),'REFRESH_TOKEN_LIFETIME':timedelta(days=1),'AUTH_HEADER_TYPES':('Bearer',)}
CORS_ALLOWED_ORIGINS = list(dict.fromkeys([
    'https://rainbowceramicdashboardui.vercel.app',
    'https://rainbowceramic.dpdns.org',
    *[
        origin.strip()
        for origin in os.getenv('CORS_ALLOWED_ORIGINS', 'http://localhost:5173').split(',')
        if origin.strip()
    ],
]))
# Permit this UI project's Vercel preview and branch deployment URLs.
CORS_ALLOWED_ORIGIN_REGEXES = [
    r'^https://rainbowceramicdashboardui(?:-[a-z0-9-]+)?\.vercel\.app$',
    *[
        pattern.strip()
        for pattern in os.getenv('CORS_ALLOWED_ORIGIN_REGEXES', '').split(',')
        if pattern.strip()
    ],
]
CORS_ALLOW_CREDENTIALS = True
LANGUAGE_CODE='en-us'; TIME_ZONE='Asia/Kolkata'; USE_I18N=True; USE_TZ=True
STATIC_URL='static/'
MEDIA_ROOT=BASE_DIR / 'media'
MEDIA_URL='/media/'
DEFAULT_AUTO_FIELD='django.db.models.BigAutoField'
MONGO_URI=os.getenv('MONGO_URI',''); MONGO_DB_NAME=os.getenv('MONGO_DB_NAME','rainbow_ceramic_db'); BUSINESS_ID=os.getenv('BUSINESS_ID','rainbow_ceramic_outlet')
BOOTSTRAP_ADMIN_USERNAME=os.getenv('BOOTSTRAP_ADMIN_USERNAME','admin'); BOOTSTRAP_ADMIN_PASSWORD=os.getenv('BOOTSTRAP_ADMIN_PASSWORD',''); BOOTSTRAP_ADMIN_NAME=os.getenv('BOOTSTRAP_ADMIN_NAME','Administrator')
