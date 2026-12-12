from rest_framework.response import Response
from django.conf import settings
from pathlib import Path
from uuid import uuid4
import base64
import mimetypes
from ..db import get_db, scope
from ..views import _resource_router

INVOICE_LOGO_DIR = Path(settings.MEDIA_ROOT) / 'invoice_logos'
ALLOWED_LOGO_TYPES = {'image/png', 'image/jpeg', 'image/webp', 'image/svg+xml'}

def _logo_record(path):
    """Return invoice-logo metadata and a data URL used for invoice previews."""
    mime = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    data = base64.b64encode(path.read_bytes()).decode('ascii')
    return {'id': path.stem, 'name': path.name.split('__', 1)[-1], 'type': mime, 'data_url': f'data:{mime};base64,{data}'}

def _invoice_logos(request, item_id=None):
    """List, store, or remove uploaded invoice logos in their dedicated folder."""
    try:
        INVOICE_LOGO_DIR.mkdir(parents=True, exist_ok=True)
        if request.method == 'GET':
            return Response({'results': [_logo_record(path) for path in sorted(INVOICE_LOGO_DIR.iterdir()) if path.is_file()]})
        if request.method == 'POST':
            upload = request.FILES.get('file')
            if not upload or upload.content_type not in ALLOWED_LOGO_TYPES:
                return Response({'message': 'Choose a PNG, JPG, WEBP or SVG image.'}, status=400)
            if upload.size > 2 * 1024 * 1024:
                return Response({'message': 'Logo files must be 2 MB or smaller.'}, status=400)
            suffix = Path(upload.name).suffix.lower()
            if suffix not in {'.png', '.jpg', '.jpeg', '.webp', '.svg'}:
                return Response({'message': 'The logo file extension is not supported.'}, status=400)
            logo_id = f'upload-{uuid4().hex}'
            target = INVOICE_LOGO_DIR / f'{logo_id}__{Path(upload.name).name}'
            with target.open('wb') as destination:
                for chunk in upload.chunks(): destination.write(chunk)
            return Response(_logo_record(target), status=201)
        if request.method == 'DELETE':
            target = next((path for path in INVOICE_LOGO_DIR.glob(f'{item_id}__*') if path.is_file()), None)
            if not target: return Response({'message': 'Invoice logo was not found.'}, status=404)
            target.unlink()
            return Response({'message': 'Invoice logo removed.'})
        return Response({'message': 'Unsupported invoice-logo action.'}, status=405)
    except Exception:
        return Response({'message': 'Could not access the invoice logo library.'}, status=500)

def handle(request, resource, item_id=None, action=None):
    # Business configuration and invoice templates.
    if resource=='invoice_logos': return _invoice_logos(request, item_id)
    if resource=='billing_config' and request.method=='GET':
        doc=get_db().settings.find_one(scope(),sort=[('updated_at',-1),('created_at',-1)]) or {}
        defaults={'allow_price_edit':False,'allow_below_cost':False,'allow_invoice_discount':True,'allow_item_discount':True,'default_gst_rate':18}
        return Response({key:doc.get(key,value) for key,value in defaults.items()})
    return _resource_router(request, resource, item_id, action)
