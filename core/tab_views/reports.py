from datetime import datetime, timezone, timedelta
from django.conf import settings
from rest_framework.response import Response
from ..db import get_db, scope
from ..views import clean

def handle(request, resource, item_id=None, action=None):
    db=get_db(); report=request.query_params.get('type','sales'); query={}
    date_key='created_at' if report=='payments' else 'issued_at'
    start=request.query_params.get('from'); end=request.query_params.get('to')
    if start or end:
        try:
            bounds={}
            if start: bounds['$gte']=datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
            if end: bounds['$lte']=datetime.fromisoformat(end).replace(hour=23,minute=59,second=59,tzinfo=timezone.utc)
            query[date_key]=bounds
        except ValueError: return Response({'message':'Choose valid start and end dates.'},status=400)
    if report=='payments':
        rows=[clean(x) for x in db.receipts.find(scope(query)).sort('created_at',-1).limit(500)]
    elif report=='outstanding':
        query['balance']={'$gt':0}
        rows=[clean(x) for x in db.invoices.find(scope(query)).sort('issued_at',-1).limit(500)]
    elif report=='stock_sold':
        invoices=list(db.invoices.find(scope(query)).sort('issued_at',-1).limit(500))
        rows=[]
        for invoice in invoices:
            for line in invoice.get('items',[]):
                rows.append({'invoice_id':str(invoice['_id']),'invoice_no':invoice.get('invoice_no'),'issued_at':invoice.get('issued_at'),'customer_name':invoice.get('customer_name'),'customer_mobile':invoice.get('customer_mobile'),'product_id':line.get('product_id'),'product_name':line.get('name'),'quantity':line.get('quantity'),'unit':line.get('unit'),'quantity_pieces':line.get('quantity_pieces'),'line_total':line.get('line_subtotal',line.get('line_total',0))})
    else:
        rows=[clean(x) for x in db.invoices.find(scope(query)).sort('issued_at',-1).limit(500)]
    return Response({'results':rows,'count':len(rows),'report':report})
