from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.tokens import AccessToken
class TokenUser:
    is_authenticated=True
    is_anonymous=False
    def __init__(self, token): self.id=token.get('uid'); self.username=token.get('username'); self.role=token.get('role')
    def __str__(self): return self.username or 'api-user'
class MongoJWTAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header=request.headers.get('Authorization','')
        if not header: return None
        parts=header.split()
        if len(parts)!=2 or parts[0].lower()!='bearer': raise AuthenticationFailed('Invalid authorization header.')
        try:
            token=AccessToken(parts[1])
            return (TokenUser(token),token)
        except Exception: raise AuthenticationFailed('Access token is invalid or expired.')
