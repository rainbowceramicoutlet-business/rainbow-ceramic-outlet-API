from datetime import datetime, timezone, timedelta, date, time
from zoneinfo import ZoneInfo
from bson import ObjectId
from bson.errors import InvalidId
from django.conf import settings
from rest_framework.response import Response
from ..db import get_db, scope
from ..views import _resource_router

def handle(request, resource, item_id=None, action=None):
    if resource=='dashboard' and request.method=='GET':
        db=get_db(); zone=ZoneInfo(settings.TIME_ZONE); now=datetime.now(timezone.utc).astimezone(zone); local_day=now.date()
        local_start=datetime.combine(local_day,time.min).replace(tzinfo=zone)
        day_start=local_start.astimezone(timezone.utc).replace(tzinfo=None)
        tomorrow_start=(local_start+timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None)
        end=tomorrow_start-timedelta(microseconds=1); start=day_start-timedelta(days=6)
        if request.query_params.get('from') and request.query_params.get('to'):
            try:
                from_day=date.fromisoformat(request.query_params['from']); to_day=date.fromisoformat(request.query_params['to'])
                start=datetime.combine(from_day,time.min).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
                end=(datetime.combine(to_day+timedelta(days=1),time.min).replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None))-timedelta(microseconds=1)
            except ValueError: return Response({'message':'Choose valid start and end dates.'},status=400)
        invoices=list(db.invoices.find(scope({'issued_at':{'$gte':start,'$lte':end}})))
        receipts=list(db.receipts.find(scope({'created_at':{'$gte':start,'$lte':end}})))
        today_invoices=list(db.invoices.find(scope({'issued_at':{'$gte':day_start,'$lt':tomorrow_start}})))
        today_receipts=list(db.receipts.find(scope({'created_at':{'$gte':day_start,'$lt':tomorrow_start}})))
        trend={}
        def trend_day(stamp):
            if stamp.tzinfo is None: stamp=stamp.replace(tzinfo=timezone.utc)
            return stamp.astimezone(zone).date().isoformat()
        for invoice in invoices:
            stamp=invoice.get('issued_at')
            if stamp:
                day=trend_day(stamp); trend.setdefault(day,{'date':day,'sales':0,'collections':0})['sales']+=float(invoice.get('grand_total',0))
        for receipt in receipts:
            stamp=receipt.get('created_at')
            if stamp:
                day=trend_day(stamp); trend.setdefault(day,{'date':day,'sales':0,'collections':0})['collections']+=float(receipt.get('amount',0))
        outstanding=sum(float(x.get('balance',0)) for x in db.invoices.find(scope({'balance':{'$gt':0}})))
        low=0; out=0
        for stock in db.inventory.find(scope()):
            try: product=db.products.find_one(scope({'_id':ObjectId(stock['product_id'])})) if stock.get('product_id') else None
            except InvalidId: product=None
            pbox=max(1,int(float((product or {}).get('pieces_per_box',1) or 1)))
            total=int(stock.get('quantity_boxes',0))*pbox+int(stock.get('quantity_pieces',0)); threshold=int(stock.get('min_stock',(product or {}).get('min_stock',0)) or 0)
            if total<=0: out+=1
            if total<=threshold: low+=1
        return Response({'today_sales':sum(float(x.get('grand_total',0)) for x in today_invoices),'today_collections':sum(float(x.get('amount',0)) for x in today_receipts),'today_invoices':len(today_invoices),'last_7_days_sales':sum(float(x.get('grand_total',0)) for x in invoices),'last_7_days_collections':sum(float(x.get('amount',0)) for x in receipts),'invoice_count':len(invoices),'total_outstanding':outstanding,'due_collections':outstanding,'period_sales':sum(float(x.get('grand_total',0)) for x in invoices),'period_collections':sum(float(x.get('amount',0)) for x in receipts),'low_stock_items':low,'out_of_stock_items':out,'trend':[trend[k] for k in sorted(trend)],'range_from':start.isoformat(),'range_to':end.isoformat()})
    return _resource_router(request, resource, item_id, action)
