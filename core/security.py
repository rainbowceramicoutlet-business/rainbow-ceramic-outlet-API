from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth.hashers import make_password, check_password
from django.conf import settings
from .db import get_db, scope
from datetime import datetime, timezone

def now(): return datetime.now(timezone.utc)
def ensure_admin():
    db=get_db()
    username=settings.BOOTSTRAP_ADMIN_USERNAME
    if not username or not settings.BOOTSTRAP_ADMIN_PASSWORD:
        return
    if not db.users.find_one(scope({'username':username})):
        db.users.insert_one({'business_id':settings.BUSINESS_ID,'username':username,'name':settings.BOOTSTRAP_ADMIN_NAME,'role':'Admin','password_hash':make_password(settings.BOOTSTRAP_ADMIN_PASSWORD),'active':True,'created_at':now()})

def issue_tokens(user):
    # SimpleJWT's token class can issue tokens without persisting a Django user model.
    from rest_framework_simplejwt.tokens import AccessToken
    access=AccessToken(); access['uid']=str(user['_id']); access['username']=user['username']; access['role']=user['role']; access['business_id']=settings.BUSINESS_ID
    refresh=RefreshToken(); refresh['uid']=str(user['_id']); refresh['username']=user['username']; refresh['role']=user['role']; refresh['business_id']=settings.BUSINESS_ID
    return {'access':str(access),'refresh':str(refresh),'user':{'username':user['username'],'name':user.get('name',''),'role':user['role']}}
