from pymongo import MongoClient, ASCENDING, DESCENDING
from django.conf import settings
_client = None

def get_db():
    global _client
    if not settings.MONGO_URI:
        raise RuntimeError('MONGO_URI is not configured. Copy .env.example to .env and set credentials.')
    if _client is None:
        _client = MongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=8000, appname='RainbowCeramic')
        _client.admin.command('ping')
    db = _client[settings.MONGO_DB_NAME]
    # First-use collection/index initialization creates the configured database automatically.
    db.customers.create_index([('business_id',ASCENDING),('mobile',ASCENDING)])
    db.invoices.create_index([('business_id',ASCENDING),('invoice_no',ASCENDING)],unique=True)
    # A quotation revision can create at most one invoice, even when two billers
    # submit the conversion at the same time.
    db.invoices.create_index([('business_id',ASCENDING),('quotation_source_revision_id',ASCENDING)],unique=True,partialFilterExpression={'quotation_source_revision_id':{'$type':'string'}})
    db.quotations.create_index([('business_id',ASCENDING),('quotation_group_id',ASCENDING),('revision_number',ASCENDING)],unique=True)
    db.quotations.create_index([('business_id',ASCENDING),('quotation_number',ASCENDING)])
    db.quotations.create_index([('business_id',ASCENDING),('customer_snapshot.mobile',ASCENDING)])
    db.quotations.create_index([('business_id',ASCENDING),('status',ASCENDING),('created_at',DESCENDING)])
    db.receipts.create_index([('business_id',ASCENDING),('invoice_id',ASCENDING),('sequence',ASCENDING)],unique=True)
    db.products.create_index([('business_id',ASCENDING),('name',ASCENDING)])
    db.audit_logs.create_index([('business_id',ASCENDING),('created_at',DESCENDING)])
    return db

def scope(query=None):
    q = dict(query or {})
    q['business_id'] = settings.BUSINESS_ID
    return q
