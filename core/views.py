from datetime import datetime, timezone, timedelta
import re
import base64
import mimetypes
from pathlib import Path
from bson import ObjectId
from bson.errors import InvalidId
from pymongo.errors import DuplicateKeyError
from django.http import JsonResponse
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from rest_framework_simplejwt.tokens import RefreshToken
from .db import get_db, scope
from .security import ensure_admin, issue_tokens, now
from .permissions import RolePermission

COLLECTIONS={'dashboard','customers','products','categories','invoices','quotations','receipts','payments','inventory','stock_movements','notifications','users','settings','audit_logs','templates','commitments','reports','billing_config'}
def clean(doc):
    if not doc: return doc
    doc['_id']=str(doc['_id'])
    for k,v in list(doc.items()):
        if k=='password_hash': doc.pop(k,None); continue
        if isinstance(v,ObjectId): doc[k]=str(v)
        # BSON datetimes are returned as naive UTC values by PyMongo; mark them
        # as UTC so browsers convert receipt and invoice times to local time.
        elif isinstance(v,datetime): doc[k]=v.replace(tzinfo=timezone.utc).isoformat().replace('+00:00','Z') if v.tzinfo is None else v.astimezone(timezone.utc).isoformat().replace('+00:00','Z')
    return doc

def audit(db, request, action, entity, entity_id=None, before=None, after=None, details=None):
    db.audit_logs.insert_one({'business_id':settings.BUSINESS_ID,'actor':request.auth.get('username'),'role':request.auth.get('role'),'action':action,'entity':entity,'entity_id':str(entity_id) if entity_id else None,'before':before,'after':after,'details':details or {},'created_at':now()})

@api_view(['GET'])
@permission_classes([AllowAny])
def health(request):
    try:
        db=get_db(); db.command('ping')
        return Response({'ok':True,'service':'Rainbow Ceramic API','database':'connected','database_name':settings.MONGO_DB_NAME})
    except Exception as e: return Response({'ok':False,'message':str(e)},status=503)

@api_view(['POST'])
@permission_classes([AllowAny])
def login_view(request):
    try:
        ensure_admin(); db=get_db(); username=request.data.get('username','').strip(); password=request.data.get('password','')
        user=db.users.find_one(scope({'username':username,'active':True}))
        if not user or not check_password(password,user.get('password_hash','')): return Response({'message':'Username or password is incorrect.'},status=401)
        return Response(issue_tokens(user))
    except Exception as e: return Response({'message':'Unable to sign in. Check server configuration.','detail':str(e)},status=503)

@api_view(['POST'])
@permission_classes([AllowAny])
def refresh_view(request):
    """Issue a new access token from a valid refresh token, including after access expiry."""
    try:
        token=RefreshToken(request.data.get('refresh',''))
        return Response({'access':str(token.access_token)})
    except Exception: return Response({'message':'Refresh token is invalid or expired.'},status=401)

def _resource_router(request,resource,item_id=None,action=None):
    if resource not in COLLECTIONS: return Response({'message':'Unknown resource.'},status=404)
    if resource=='audit_logs' and request.auth.get('role')!='Admin': return Response({'message':'Only Admin can view audit history.'},status=403)
    db=get_db(); col=db[resource] if resource not in ('dashboard',) else db['invoices']; base=scope()
    if resource=='dashboard' and request.method=='GET':
        today=datetime.now(timezone.utc); end=today.replace(hour=23,minute=59,second=59,microsecond=999999)
        start=today.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=6)
        if request.query_params.get('from') and request.query_params.get('to'):
            try:
                start=datetime.fromisoformat(request.query_params['from']).replace(tzinfo=timezone.utc)
                end=datetime.fromisoformat(request.query_params['to']).replace(hour=23,minute=59,second=59,tzinfo=timezone.utc)
            except ValueError: return Response({'message':'Choose valid start and end dates.'},status=400)
        inv=list(db.invoices.find(scope({'issued_at':{'$gte':start,'$lte':end}})))
        today_invoices=list(db.invoices.find(scope({'issued_at':{'$gte':today.replace(hour=0,minute=0,second=0,microsecond=0),'$lte':end}})))
        sales=sum(float(x.get('grand_total',0)) for x in inv); collections=sum(float(x.get('receipts_total',0)) for x in inv)
        trend_by_day={}
        for invoice in inv:
            issued=invoice.get('issued_at')
            day=issued.date().isoformat() if isinstance(issued,datetime) else str(issued or '')[:10]
            if not day: continue
            totals=trend_by_day.setdefault(day,{'date':day,'sales':0.0,'collections':0.0})
            totals['sales']+=float(invoice.get('grand_total',0)); totals['collections']+=float(invoice.get('receipts_total',0))
        trend=[{'date':day,'sales':round(values['sales'],2),'collections':round(values['collections'],2)} for day,values in sorted(trend_by_day.items())]
        outstanding=sum(float(x.get('balance',0)) for x in db.invoices.find(scope({'balance':{'$gt':0}})))
        today_collections=sum(float(x.get('receipts_total',0)) for x in today_invoices)
        return Response({'today_sales':sum(float(x.get('grand_total',0)) for x in today_invoices),'today_collections':today_collections,'today_invoices':len(today_invoices),'last_7_days_sales':sales,'last_7_days_collections':collections,'invoice_count':len(inv),'total_outstanding':outstanding,'due_collections':outstanding,'period_sales':sales,'period_collections':collections,'trend':trend,'range_from':start.isoformat(),'range_to':end.isoformat()})
    if resource=='invoices' and request.method=='POST':
        data=request.data.copy(); customer_id=data.get('customer_id')
        if not customer_id or not data.get('items'): return Response({'message':'Choose a customer and add at least one product.'},status=400)
        if not data.get('customer_name') or not data.get('customer_mobile') or not data.get('customer_address'): return Response({'message':'Customer name, mobile and address are required.'},status=400)
        if not re.fullmatch(r'\d{10}',str(data.get('customer_mobile',''))): return Response({'message':'Enter a valid 10-digit customer mobile number.'},status=400)
        total=float(data.get('grand_total',0)); paid=float(data.get('paid_amount',0)); methods=data.get('payment_methods',[]); commitments=data.get('commitments',[])
        if total<=0 or paid<0 or paid>total: return Response({'message':'Enter a valid invoice total and amount received.'},status=400)
        if paid>0 and not methods: return Response({'message':'Add at least one payment method for the amount received.'},status=400)
        if abs(sum(float(x.get('amount',0)) for x in methods)-paid)>0.01: return Response({'message':'Payment method amounts must equal the amount received.'},status=400)
        if any(x.get('method')=='Other' and not str(x.get('description','')).strip() for x in methods): return Response({'message':'Describe the Other payment method.'},status=400)
        unpaid=total-paid
        if unpaid>0 and not commitments: return Response({'message':'Add one or more payment commitments for the unpaid balance.'},status=400)
        if commitments and abs(sum(float(x.get('amount',0)) for x in commitments)-unpaid)>0.01: return Response({'message':'Commitment amounts must equal the unpaid balance.'},status=400)
        if any(not x.get('date') or float(x.get('amount',0))<=0 for x in commitments): return Response({'message':'Each commitment needs a future date and positive amount.'},status=400)
        settings_doc=db.settings.find_one(scope()) or {}
        if float(data.get('invoice_discount_amount',0))>0 and not settings_doc.get('allow_invoice_discount',True): return Response({'message':'Invoice discounts are disabled by business settings.'},status=400)
        if not settings_doc.get('allow_item_discount',True) and any(float(item.get('discount_amount',0))>0 for item in data['items']): return Response({'message':'Product discounts are disabled by business settings.'},status=400)
        net_subtotal=0.0; line_tax_bases=[]
        for item in data['items']:
            try: product_id=ObjectId(item.get('product_id',''))
            except Exception: return Response({'message':'Choose a valid product for every invoice line.'},status=400)
            product=db.products.find_one(scope({'_id':product_id,'active':{'$ne':False}}))
            if not product: return Response({'message':'One of the selected products is no longer available.'},status=400)
            unit=item.get('unit','piece'); box=unit=='box'
            expected=float(product.get('selling_price_per_box',product.get('box_selling_price',product.get('selling_price',0))) if box else product.get('selling_price_per_piece',product.get('piece_selling_price',product.get('selling_price',0))))
            cost=float(product.get('purchase_cost_per_box',product.get('box_purchase_cost',product.get('purchase_cost',0))) if box else product.get('purchase_cost_per_piece',product.get('piece_purchase_cost',product.get('purchase_cost',0))))
            selling=float(item.get('selling_price',0))
            quantity=float(item.get('quantity',0))
            if quantity<=0 or selling<0: return Response({'message':'Product quantities must be positive and prices cannot be negative.'},status=400)
            if not settings_doc.get('allow_price_edit',False) and abs(selling-expected)>0.01: return Response({'message':f'Price editing is disabled. Use the product price for {product.get("name","this product")}.'},status=400)
            if selling<cost:
                if not settings_doc.get('allow_below_cost',False): return Response({'message':f'{product.get("name","A product")} is priced below purchase cost. Adjust the price or ask an administrator.'},status=400)
                audit(db,request,'BELOW_COST_OVERRIDE','invoice',None,details={'product_id':str(product_id),'product':product.get('name'),'selling_price':selling,'purchase_cost':cost})
            item['purchase_cost']=cost
            item['gst_rate']=float(product.get('gst_rate',0))
            item['pieces_per_box']=int(float(product.get('pieces_per_box',1) or 1))
            discount_percent=float(item.get('discount_percent',0))
            if discount_percent<0 or discount_percent>100: return Response({'message':'Product discount must be between 0 and 100 percent.'},status=400)
            discount_amount=quantity*selling*discount_percent/100
            item['discount_amount']=discount_amount; item['line_subtotal']=quantity*selling-discount_amount
            net_subtotal+=item['line_subtotal']; line_tax_bases.append((item['line_subtotal'],item['gst_rate']))
        invoice_discount=float(data.get('invoice_discount_amount',0))
        if invoice_discount<0 or invoice_discount>net_subtotal+0.01: return Response({'message':'Invoice discount cannot exceed the discounted product subtotal.'},status=400)
        taxable=max(0,net_subtotal-invoice_discount); computed_tax=0.0
        if data.get('gst_mode')=='GST':
            try: gst_rate=float(data.get('gst_rate'))
            except (TypeError,ValueError): return Response({'message':'GST percentage is required and must be between 1 and 100.'},status=400)
            if not 1<=gst_rate<=100: return Response({'message':'GST percentage is required and must be between 1 and 100.'},status=400)
            if data.get('gst_type')=='product':
                computed_tax=sum(max(0,line-invoice_discount*(line/net_subtotal if net_subtotal else 0))*rate/100 for line,rate in line_tax_bases)
            else: computed_tax=taxable*gst_rate/100
        computed_total=taxable+computed_tax
        if abs(computed_total-total)>0.05: return Response({'message':'The invoice total does not match the product prices, discounts and GST. Review the bill summary.'},status=400)
        data['subtotal']=net_subtotal; data['discount_amount']=sum(float(i.get('discount_amount',0)) for i in data['items'])+invoice_discount; data['taxable_value']=taxable; data['tax_amount']=computed_tax; data['grand_total']=computed_total
        source=data.get('quotation_source')
        if source:
            try: source_id=ObjectId(str(source.get('revision_id') if isinstance(source,dict) else source))
            except (InvalidId,TypeError): return Response({'message':'The selected quotation revision is invalid.'},status=400)
            quotation=db.quotations.find_one(scope({'_id':source_id}))
            if not quotation: return Response({'message':'The selected quotation revision was not found.'},status=404)
            if quotation.get('status')=='Converted' or db.invoices.find_one(scope({'quotation_source_revision_id':str(source_id)})):
                return Response({'message':'This quotation revision has already been converted to an invoice.'},status=409)
            data['quotation_source_revision_id']=str(source_id)
            data['quotation_source']={'quotation_group_id':quotation['quotation_group_id'],'quotation_number':quotation['quotation_number'],'revision_number':quotation['revision_number'],'revision_label':quotation['revision_label']}
        return _create_invoice(db,request,data)
    if resource=='payments' and request.method=='POST':
        allocations=request.data.get('allocations',[]); methods=request.data.get('methods',[]); total=sum(float(m.get('amount',0)) for m in methods)
        if not allocations: return Response({'message':'Select at least one invoice allocation.'},status=400)
        if any(float(m.get('amount',0))<=0 for m in methods): return Response({'message':'Each payment method needs a positive amount.'},status=400)
        if any(m.get('method')=='Other' and not str(m.get('description','')).strip() for m in methods): return Response({'message':'Describe the Other payment method.'},status=400)
        if abs(total-sum(float(a.get('amount',0)) for a in allocations))>0.01: return Response({'message':'Payment method amounts must equal the total allocated amount.'},status=400)
        created=[]
        for allocation in allocations:
            try: iid=ObjectId(allocation['invoice_id'])
            except Exception: return Response({'message':'An invoice selection is invalid.'},status=400)
            invoice=db.invoices.find_one(scope({'_id':iid}))
            amount=float(allocation.get('amount',0))
            if not invoice or amount<=0 or amount>float(invoice.get('balance',0))+0.01: return Response({'message':'Check the invoice and allocated amount.'},status=400)
            remaining=max(0,float(invoice.get('balance',0))-amount)
            if 'commitment_date' in allocation and remaining>0.01:
                commitment_date=allocation.get('commitment_date')
                if not commitment_date: return Response({'message':'Choose an expected date for the remaining balance.'},status=400)
                try: datetime.strptime(str(commitment_date),'%Y-%m-%d')
                except ValueError: return Response({'message':'Choose a valid expected payment date.'},status=400)
            # Each allocation becomes a separate child receipt for exactly one master invoice.
            create_receipt(db,request,iid,invoice,amount,allocation.get('methods') or methods,allocation.get('commitment_date'))
            if 'commitment_date' in allocation:
                if remaining>0.01:
                    db.commitments.insert_one({'business_id':settings.BUSINESS_ID,'invoice_id':str(iid),'invoice_no':invoice.get('invoice_no'),'customer_id':invoice.get('customer_id'),'date':str(allocation['commitment_date']),'amount':remaining,'status':'Pending','created_by':request.auth.get('username'),'created_at':now()})
            created.append({'invoice_no':invoice.get('invoice_no'),'amount':amount,'remaining':remaining})
        return Response({'message':'Payment recorded. Separate receipts were created for each invoice.','receipts':created},status=201)
    if request.method=='GET':
        if resource=='dashboard': return Response({})
        if resource=='customers':
            mobile=request.query_params.get('mobile')
            if mobile: base['mobile']=mobile
            elif request.query_params.get('include_inactive')!='true': base['active']={'$ne':False}
        if resource=='products' and request.query_params.get('include_inactive')!='true': base['active']={'$ne':False}
        if resource=='notifications':
            role=request.auth.get('role'); username=request.auth.get('username')
            if role!='Admin': base['user']=username
            base['dismissed_at']={'$exists':False}
            if request.query_params.get('unread')=='true': base['read']={'$ne':True}
        if resource=='commitments' and request.query_params.get('status'): base['status']=request.query_params.get('status')
        for key in ('invoice_id','customer_id','product_id','status','category'):
            if request.query_params.get(key): base[key]=request.query_params.get(key)
        if item_id:
            try: doc=col.find_one({**base,'_id':ObjectId(item_id)})
            except InvalidId: return Response({'message':'Invalid record identifier.'},status=400)
            return Response(clean(doc) if doc else {'message':'Record not found.'},status=200 if doc else 404)
        docs=[clean(x) for x in col.find(base).sort('created_at',-1).limit(min(500,int(request.query_params.get('limit',200))))]
        return Response({'results':docs,'count':len(docs)})
    if request.method=='POST':
        data=request.data.copy(); data.pop('_id',None); data['business_id']=settings.BUSINESS_ID; data.setdefault('active',True); data['created_at']=now(); data['created_by']=request.auth.get('username')
        existing_mobile_customer=None; duplicate_customer_reason=''
        if resource=='customers':
            if not str(data.get('name','')).strip() or not str(data.get('address','')).strip(): return Response({'message':'Customer name and billing address are required.'},status=400)
            if not re.fullmatch(r'\d{10}',str(data.get('mobile',''))): return Response({'message':'Enter a valid 10-digit mobile number.'},status=400)
            existing_mobile_customer=col.find_one(scope({'mobile':str(data['mobile'])}))
            duplicate_customer_reason=str(data.pop('duplicate_mobile_reason','')).strip() or 'Created a separate profile for a shared mobile number.'
        if resource=='users':
            if not data.get('password'): return Response({'message':'Password is required.'},status=400)
            data['password_hash']=make_password(data.pop('password'))
        if resource=='settings' and any(key in data for key in ('mobile','mobile_2','mobile_3')):
            if not re.fullmatch(r'\d{10}',str(data.get('mobile',''))): return Response({'message':'Enter the required 10-digit primary business mobile number.'},status=400)
            if any(value and not re.fullmatch(r'\d{10}',str(value)) for value in (data.get('mobile_2',''),data.get('mobile_3',''))): return Response({'message':'Optional business mobile numbers must contain exactly 10 digits.'},status=400)
        if resource=='invoices':
            return _create_invoice(db,request,data)
        if resource=='inventory':
            data.setdefault('quantity_boxes',0); data.setdefault('quantity_pieces',0)
            data['updated_at']=now(); data['updated_by']=request.auth.get('username')
            inserted=col.insert_one(data).inserted_id
            db.stock_movements.insert_one({'business_id':settings.BUSINESS_ID,'product_id':data.get('product_id'),'operation':'ADD','boxes':data['quantity_boxes'],'pieces':data['quantity_pieces'],'reference':data.get('reference','Initial stock'),'actor':request.auth.get('username'),'created_at':now()})
            audit(db,request,'STOCK_ADD','inventory',inserted,after={'boxes':data['quantity_boxes'],'pieces':data['quantity_pieces']})
            return Response({'id':str(inserted),'message':'Stock added and movement recorded.'},status=201)
        if resource=='notifications' and data.get('action')=='clear_all':
            filters={'dismissed_at':{'$exists':False}}
            if request.auth.get('role')!='Admin': filters['user']=request.auth.get('username')
            col.update_many(scope(filters),{'$set':{'read':True,'dismissed_at':now()}})
            return Response({'message':'All notifications cleared.'})
        if resource=='notifications' and data.get('action')=='dismiss_one':
            try: notification_id=ObjectId(data.get('id'))
            except Exception: return Response({'message':'Invalid notification identifier.'},status=400)
            filters={'_id':notification_id}
            if request.auth.get('role')!='Admin': filters['user']=request.auth.get('username')
            notification_scope=scope(filters)
            result=col.update_one(notification_scope,{'$set':{'read':True,'dismissed_at':now()}})
            if not result.matched_count: return Response({'message':'Notification not found.'},status=404)
            return Response({'message':'Notification cleared.'})
        if resource=='notifications' and data.get('action')=='remind_next':
            if not data.get('remind_at'): return Response({'message':'Choose a reminder date.'},status=400)
            col.update_one({**base,'_id':ObjectId(data.get('id'))},{'$set':{'remind_at':data['remind_at'],'read':False}})
            return Response({'message':'Reminder scheduled.'})
        if resource=='receipts': return Response({'message':'Create receipts through the invoice payment endpoint.'},status=400)
        try: inserted=col.insert_one(data).inserted_id
        except DuplicateKeyError:
            return Response({'message':'A customer with this mobile number already exists.'} if resource=='customers' else {'message':'A record with these details already exists.'},status=409)
        if resource=='customers' and existing_mobile_customer:
            audit(db,request,'CREATE_DUPLICATE_MOBILE_CUSTOMER','customer',inserted,before={'matching_customer_id':str(existing_mobile_customer['_id']),'name':existing_mobile_customer.get('name'),'mobile':existing_mobile_customer.get('mobile'),'address':existing_mobile_customer.get('address')},after={'name':data.get('name'),'mobile':data.get('mobile'),'address':data.get('address'),'reason':duplicate_customer_reason})
        else:
            audit(db,request,'CREATE',resource,inserted,after={'created':True})
        return Response({'id':str(inserted),'message':'Record created successfully.'},status=201)
    if request.method in ('PATCH','PUT'):
        try: oid=ObjectId(item_id)
        except Exception: return Response({'message':'Invalid record identifier.'},status=400)
        before=col.find_one({**base,'_id':oid})
        if not before: return Response({'message':'Record not found.'},status=404)
        if resource=='invoices' and request.auth.get('role') not in ('Admin','Accounts','Accountant'):
            return Response({'message':'Issued invoices cannot be edited. Contact Accounts for a controlled adjustment.'},status=403)
        if resource=='invoices' and not (db.settings.find_one(scope()) or {}).get('allow_invoice_adjustments',False):
            return Response({'message':'Controlled invoice adjustments are disabled in business settings.'},status=403)
        data=request.data.copy(); data.pop('_id',None); data.pop('business_id',None); data.pop('created_at',None)
        if resource=='settings' and any(key in data for key in ('mobile','mobile_2','mobile_3')):
            mobile=data.get('mobile',before.get('mobile',''))
            mobile_2=data.get('mobile_2',before.get('mobile_2',''))
            mobile_3=data.get('mobile_3',before.get('mobile_3',''))
            if not re.fullmatch(r'\d{10}',str(mobile)): return Response({'message':'Enter the required 10-digit primary business mobile number.'},status=400)
            if any(value and not re.fullmatch(r'\d{10}',str(value)) for value in (mobile_2,mobile_3)): return Response({'message':'Optional business mobile numbers must contain exactly 10 digits.'},status=400)
        if resource=='customers':
            if not str(data.get('name',before.get('name',''))).strip() or not str(data.get('address',before.get('address',''))).strip(): return Response({'message':'Customer name and billing address are required.'},status=400)
            if not re.fullmatch(r'\d{10}',str(data.get('mobile',before.get('mobile','')))): return Response({'message':'Enter a valid 10-digit mobile number.'},status=400)
        if resource=='users' and data.get('password'): data['password_hash']=make_password(data.pop('password'))
        data['updated_at']=now(); data['updated_by']=request.auth.get('username')
        col.update_one({'_id':oid,'business_id':settings.BUSINESS_ID},{'$set':data})
        if resource=='invoices': audit(db,request,'INVOICE_ADJUSTMENT',resource,oid,before=before,after=data)
        if resource=='inventory':
            db.stock_movements.insert_one({'business_id':settings.BUSINESS_ID,'product_id':before.get('product_id'),'operation':'UPDATE','before':{'boxes':before.get('quantity_boxes',0),'pieces':before.get('quantity_pieces',0)},'after':{'boxes':data.get('quantity_boxes',before.get('quantity_boxes',0)),'pieces':data.get('quantity_pieces',before.get('quantity_pieces',0))},'reference':data.get('reference','Stock adjustment'),'actor':request.auth.get('username'),'created_at':now()})
        audit(db,request,'UPDATE',resource,oid,before={'active':before.get('active')},after={k:v for k,v in data.items() if k not in ('password_hash',)})
        return Response({'message':'Record updated successfully.'})
    if request.method=='DELETE':
        try: oid=ObjectId(item_id)
        except Exception: return Response({'message':'Invalid record identifier.'},status=400)
        before=col.find_one({**base,'_id':oid})
        if not before: return Response({'message':'Record not found.'},status=404)
        col.update_one({'_id':oid},{'$set':{'active':False,'deactivated_at':now(),'deactivated_by':request.auth.get('username')}})
        audit(db,request,'DEACTIVATE',resource,oid,before={'active':before.get('active')},after={'active':False})
        return Response({'message':'Record deactivated successfully.'})

@api_view(['GET','POST','PATCH','PUT','DELETE'])
@permission_classes([IsAuthenticated,RolePermission])
def api_router(request,resource,item_id=None,action=None):
    from .tab_views import dispatch
    return dispatch(request,resource,item_id,action)

def next_number(db,counter,prefix):
    n=db.counters.find_one_and_update({'_id':counter},{'$inc':{'value':1}},upsert=True,return_document=True)['value']
    return f'{prefix}{10000000+n}'

def _create_invoice(db,request,data):
    data['business_id']=settings.BUSINESS_ID; data['created_by']=request.auth.get('username'); data['created_at']=now()
    data['invoice_no']=data.get('invoice_no') or next_number(db,'invoice_counter','INV-')
    data['status']='Pending'; data['issued_at']=now(); data['receipts_total']=0
    data['balance']=float(data.get('grand_total',0))
    # Snapshot the chosen built-in layout and business details on issue. Historical
    # invoices therefore remain stable when the administrator changes settings.
    # Use the most recently edited business settings record so the active
    # invoice design selection is the one applied to newly issued invoices.
    profile=db.settings.find_one(scope(),sort=[('updated_at',-1),('created_at',-1)]) or {}
    sample_id=profile.get('primary_invoice_sample','sample-classic')
    sample_catalog={
        'sample-classic':{'name':'Rainbow classic','version':1,'style':'classic'},
        'sample-centered':{'name':'Centered brand','version':1,'style':'centered'},
        'sample-sidebar':{'name':'Studio ledger','version':1,'style':'sidebar'},
    }
    sample=sample_catalog.get(sample_id,sample_catalog['sample-classic'])
    data['template_snapshot']={'sample_id':sample_id,'name':sample['name'],'version':sample['version'],'style':sample['style']}
    # Store the selected logo with the invoice so later library edits do not alter issued documents.
    selected_logo_id=profile.get('primary_invoice_logo','brand-transparent')
    uploaded_logos=profile.get('invoice_logos',[]) if isinstance(profile.get('invoice_logos',[]),list) else []
    selected_logo=next((logo for logo in uploaded_logos if logo.get('id')==selected_logo_id),None)
    builtin_logo_assets={'brand-horizontal':'rainbow-ceramic-horizontal.jpeg','brand-symbol':'rainbow-ceramic-symbol.jpeg','brand-transparent':'rainbow-ceramic-transparent.png'}
    if selected_logo:
        data_url=selected_logo.get('data_url')
        if not data_url:
            try:
                logo_path=next((path for path in (settings.MEDIA_ROOT/'invoice_logos').glob(f"{selected_logo_id}__*") if path.is_file()),None)
                if logo_path:
                    mime=mimetypes.guess_type(logo_path.name)[0] or 'application/octet-stream'
                    data_url=f"data:{mime};base64,{base64.b64encode(logo_path.read_bytes()).decode('ascii')}"
            except OSError: data_url=None
        data['logo_snapshot']={'id':selected_logo.get('id'),'name':selected_logo.get('name','Invoice logo'),'data_url':data_url}
    else:
        data['logo_snapshot']={'id':selected_logo_id,'name':selected_logo.get('name') if selected_logo else 'Rainbow Ceramic logo','asset':builtin_logo_assets.get(selected_logo_id,builtin_logo_assets['brand-transparent'])}
    profile_defaults={'business_name':'Rainbow Ceramic','legal_name':'The Factory Outlet Pvt Ltd','email':'rainbowceramicoutlet@gmail.com','address':'Bendi Gate, Opp to HP Petrol Bunk, Srikakulam, 532221','mobile':'9876543210','mobile_2':'9876543210','mobile_3':'','gstin':''}
    data['business_profile_snapshot']={key:profile.get(key) or profile_defaults[key] for key in profile_defaults}
    try:
        invoice_id=db.invoices.insert_one(data).inserted_id
    except DuplicateKeyError:
        return Response({'message':'This quotation revision already has an invoice.'},status=409)
    for commitment in data.get('commitments',[]):
        db.commitments.insert_one({**commitment,'business_id':settings.BUSINESS_ID,'invoice_id':str(invoice_id),'invoice_no':data['invoice_no'],'customer_id':data.get('customer_id'),'created_by':request.auth.get('username'),'created_at':now()})
    if float(data.get('paid_amount',0))>0: create_receipt(db,request,invoice_id,data,float(data['paid_amount']),data.get('payment_methods',[]),(data.get('commitments') or [{}])[0].get('date'))
    for item in data.get('items',[]):
        if item.get('product_id'):
            try:
                stock=db.inventory.find_one(scope({'product_id':item['product_id']}))
                if stock:
                    pieces=int(item.get('quantity_pieces',item.get('quantity',0)))
                    total=int(stock.get('quantity_boxes',0))*int(item.get('pieces_per_box',1))+int(stock.get('quantity_pieces',0))-pieces
                    total=max(0,total); pbox=max(1,int(item.get('pieces_per_box',1)))
                    db.inventory.update_one({'_id':stock['_id']},{'$set':{'quantity_boxes':total//pbox,'quantity_pieces':total%pbox}})
                    db.stock_movements.insert_one({'business_id':settings.BUSINESS_ID,'product_id':item['product_id'],'operation':'SALE','pieces':pieces,'reference':data['invoice_no'],'actor':request.auth.get('username'),'created_at':now()})
            except (ValueError,TypeError): pass
    audit(db,request,'CREATE','invoice',invoice_id,after={'invoice_no':data['invoice_no']})
    if data.get('quotation_source_revision_id'):
        db.quotations.update_one(scope({'_id':ObjectId(data['quotation_source_revision_id']),'status':{'$ne':'Converted'}}),{'$set':{
            'status':'Converted','invoice_id':str(invoice_id),'invoice_number':data['invoice_no'],'converted_at':data['issued_at'],'conversion_lock':None,
        }})
        audit(db,request,'QUOTATION_CONVERTED','quotation',data['quotation_source_revision_id'],after={'invoice_id':str(invoice_id),'invoice_number':data['invoice_no']})
    return Response({'id':str(invoice_id),'invoice_no':data['invoice_no'],'template_snapshot':data['template_snapshot'],'logo_snapshot':data['logo_snapshot'],'business_profile_snapshot':data['business_profile_snapshot'],'message':'Invoice created successfully.'},status=201)

def create_receipt(db,request,invoice_id,invoice,amount,methods,commitment_date=None):
    seq=db.receipts.count_documents({'business_id':settings.BUSINESS_ID,'invoice_id':str(invoice_id)})+1
    invoice_no=invoice.get('invoice_no','INV')
    receipt={'business_id':settings.BUSINESS_ID,'invoice_id':str(invoice_id),'invoice_no':invoice_no,'receipt_no':f'REC-{invoice_no.replace("INV-","")}-{seq}','sequence':seq,'amount':amount,'methods':methods,'commitment_date':commitment_date,'created_at':now(),'created_by':request.auth.get('username')}
    db.receipts.insert_one(receipt)
    total=float(invoice.get('receipts_total',0))+amount; balance=max(0,float(invoice.get('grand_total',0))-total)
    db.invoices.update_one({'_id':invoice_id},{'$set':{'receipts_total':total,'balance':balance,'status':'Paid' if balance<=0 else 'Partial'}})
    audit(db,request,'PAYMENT_RECEIVED','receipt',receipt['receipt_no'],after={'invoice_no':invoice_no,'amount':amount,'balance':balance})
