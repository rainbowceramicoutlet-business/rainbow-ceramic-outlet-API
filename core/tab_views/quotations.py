"""Quotation creation, immutable revisions, retrieval, and invoice linking."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4
import re

from bson import ObjectId
from bson.errors import InvalidId
from django.conf import settings
from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError
from rest_framework.response import Response

from ..db import get_db, scope
from ..security import now
from ..views import audit, clean


def _money(value):
    """Round monetary values to cents using conventional half-up rounding."""
    return Decimal(str(value or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _group_documents(db, group_id):
    """Return a quotation's revisions in chronological revision order."""
    return list(db.quotations.find(scope({'quotation_group_id': group_id})).sort('revision_number', 1))


def _snapshot_and_price(db, data):
    """Validate customer, product and price data and calculate quote totals."""
    name = str(data.get('customer_name', '')).strip()
    mobile = str(data.get('customer_mobile', '')).strip()
    address = str(data.get('customer_address', '')).strip()
    if not name or not address or not re.fullmatch(r'\d{10}', mobile):
        raise ValueError('Enter a customer name, valid 10-digit mobile number and address.')
    items = data.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('Add at least one product to the quotation.')

    settings_doc = db.settings.find_one(scope(), sort=[('updated_at', DESCENDING)]) or {}
    if not settings_doc.get('allow_invoice_discount', True) and float(data.get('invoice_discount_amount', 0) or 0) > 0:
        raise ValueError('Invoice discounts are disabled by business settings.')
    if not settings_doc.get('allow_item_discount', True) and any(float(item.get('discount_percent', 0) or 0) > 0 for item in items):
        raise ValueError('Product discounts are disabled by business settings.')

    subtotal = Decimal('0.00')
    priced_items = []
    line_taxes = []
    for source in items:
        try:
            product_id = ObjectId(str(source.get('product_id', '')))
        except (InvalidId, TypeError):
            raise ValueError('Choose a valid product for every quotation line.')
        product = db.products.find_one(scope({'_id': product_id, 'active': {'$ne': False}}))
        if not product:
            raise ValueError('One of the selected products is no longer available.')
        unit = source.get('unit', 'piece')
        if unit not in ('box', 'piece'):
            raise ValueError('Choose Box or Piece for each product.')
        try:
            quantity = Decimal(str(source.get('quantity', 0)))
            selling = _money(source.get('selling_price', 0))
            cost = _money(source.get('purchase_cost', 0))
            discount_pct = Decimal(str(source.get('discount_percent', 0) or 0))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError('Check product quantity, price and discount values.')
        if quantity <= 0 or quantity != quantity.to_integral_value() or selling < 0:
            raise ValueError('Product quantities must be positive whole numbers and prices cannot be negative.')
        if discount_pct < 0 or discount_pct > 100:
            raise ValueError('Product discount must be between 0 and 100 percent.')
        box = unit == 'box'
        expected = _money(product.get('selling_price_per_box', product.get('box_selling_price', product.get('selling_price', 0))) if box else product.get('selling_price_per_piece', product.get('piece_selling_price', product.get('selling_price', 0))))
        purchase = _money(product.get('purchase_cost_per_box', product.get('box_purchase_cost', product.get('purchase_cost', 0))) if box else product.get('purchase_cost_per_piece', product.get('piece_purchase_cost', product.get('purchase_cost', 0))) )
        if not settings_doc.get('allow_price_edit', False) and abs(selling - expected) > Decimal('0.01'):
            raise ValueError(f'Price editing is disabled. Use the product price for {product.get("name", "this product")}.')
        if selling < purchase and not settings_doc.get('allow_below_cost', False):
            raise ValueError(f'{product.get("name", "A product")} is priced below purchase cost.')
        rate = Decimal(str(product.get('gst_rate', 0) or 0))
        line_gross = _money(quantity * selling)
        discount = _money(line_gross * discount_pct / Decimal('100'))
        line_subtotal = line_gross - discount
        pbox = max(1, int(float(product.get('pieces_per_box', 1) or 1)))
        line = {
            'product_id': str(product_id), 'name': product.get('name', ''), 'alias': product.get('alias', ''),
            'product_code': product.get('product_id', product.get('code', '')), 'barcode': product.get('barcode', ''),
            'unit': unit, 'quantity': int(quantity), 'quantity_pieces': int(quantity) * pbox if box else int(quantity),
            'pieces_per_box': pbox, 'selling_price': float(selling), 'purchase_cost': float(purchase),
            'gst_rate': float(rate), 'discount_percent': float(discount_pct), 'discount_amount': float(discount),
            'line_subtotal': float(line_subtotal), 'line_total': float(line_gross),
        }
        priced_items.append(line)
        subtotal += line_subtotal
        line_taxes.append((line_subtotal, rate))

    try:
        invoice_discount = _money(data.get('invoice_discount_amount', 0))
        gst_rate = Decimal(str(data.get('gst_rate', 0) or 0))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError('Check the discount and GST percentage.')
    if invoice_discount < 0 or invoice_discount > subtotal:
        raise ValueError('Invoice discount cannot exceed the discounted product subtotal.')
    mode = data.get('gst_mode', 'Non-GST')
    if mode not in ('GST', 'Non-GST'):
        raise ValueError('Choose GST or Non-GST.')
    if mode == 'GST' and not Decimal('1') <= gst_rate <= Decimal('100'):
        raise ValueError('GST percentage is required and must be between 1 and 100.')
    taxable = max(Decimal('0.00'), subtotal - invoice_discount)
    if mode == 'GST':
        if data.get('gst_type') == 'product':
            tax = sum((_money(max(Decimal('0'), line - invoice_discount * (line / subtotal if subtotal else 0)) * rate / Decimal('100')) for line, rate in line_taxes), Decimal('0.00'))
        else:
            tax = _money(taxable * gst_rate / Decimal('100'))
    else:
        tax = Decimal('0.00')
    total = taxable + tax
    customer_id = str(data.get('customer_id') or mobile)
    customer_snapshot = {
        'id': customer_id, 'name': name, 'mobile': mobile, 'address': address,
        'business_name': str(data.get('business_name', '')).strip(), 'gstin': str(data.get('gstin', '')).strip().upper(),
    }
    return {
        'customer_id': customer_id, 'customer_snapshot': customer_snapshot, 'products': priced_items,
        'pricing_details': {'subtotal': float(subtotal), 'discount_amount': float(sum((_money(item['discount_amount']) for item in priced_items), Decimal('0.00')) + invoice_discount), 'invoice_discount_amount': float(invoice_discount), 'taxable_value': float(taxable)},
        'gst_details': {'mode': mode, 'type': data.get('gst_type', 'overall'), 'rate': float(gst_rate), 'amount': float(tax)},
        'subtotal': float(subtotal), 'discount_amount': float(sum((_money(item['discount_amount']) for item in priced_items), Decimal('0.00')) + invoice_discount),
        'gst_amount': float(tax), 'grand_total': float(total), 'items': priced_items,
    }


def _create_revision(db, request, data, group_id=None):
    """Create an immutable original quotation or a new revision snapshot."""
    if group_id:
        prior = _group_documents(db, group_id)
        if not prior:
            return Response({'message': 'Quotation was not found.'}, status=404)
        revision_number = max(int(doc.get('revision_number', 0)) for doc in prior) + 1
        quotation_number = prior[0]['quotation_number']
        quotation_group_id = group_id
        status_value = 'Revised'
        created_at = prior[0]['created_at']
    else:
        year = now().year
        counter = f'quotation_counter_{year}'
        value = db.counters.find_one_and_update({'_id': counter}, {'$inc': {'value': 1}}, upsert=True, return_document=True)['value']
        quotation_number = f'QT-{year}-{value:03d}'
        quotation_group_id = str(uuid4())
        revision_number = 0
        status_value = 'Created'
        created_at = now()
    try:
        snapshot = _snapshot_and_price(db, data)
    except ValueError as error:
        return Response({'message': str(error)}, status=400)
    profile = db.settings.find_one(scope(), sort=[('updated_at', DESCENDING), ('created_at', DESCENDING)]) or {}
    sample_id = profile.get('primary_invoice_sample', 'sample-classic')
    samples = {'sample-classic': ('Rainbow classic', 'classic'), 'sample-centered': ('Centered brand', 'centered'), 'sample-sidebar': ('Studio ledger', 'sidebar')}
    sample_name, sample_style = samples.get(sample_id, samples['sample-classic'])
    logo_id = profile.get('primary_invoice_logo', 'brand-transparent')
    uploaded = profile.get('invoice_logos', []) if isinstance(profile.get('invoice_logos', []), list) else []
    logo = next((entry for entry in uploaded if entry.get('id') == logo_id), None)
    assets = {'brand-horizontal': 'rainbow-ceramic-horizontal.jpeg', 'brand-symbol': 'rainbow-ceramic-symbol.jpeg', 'brand-transparent': 'rainbow-ceramic-transparent.png'}
    logo_snapshot = {'id': logo_id, 'name': logo.get('name', 'Invoice logo') if logo else 'Rainbow Ceramic logo'}
    if logo and logo.get('data_url'):
        logo_snapshot['data_url'] = logo['data_url']
    else:
        logo_snapshot['asset'] = assets.get(logo_id, assets['brand-transparent'])
    defaults = {'business_name': 'Rainbow Ceramic', 'legal_name': 'The Factory Outlet Pvt Ltd', 'email': 'rainbowceramicoutlet@gmail.com', 'address': 'Bendi Gate, Opp to HP Petrol Bunk, Srikakulam, 532221', 'mobile': '9876543210', 'mobile_2': '', 'mobile_3': '', 'gstin': ''}
    profile_snapshot = {key: profile.get(key) or defaults[key] for key in defaults}
    document = {
        **snapshot, 'business_id': settings.BUSINESS_ID, 'quotation_group_id': quotation_group_id,
        'quotation_number': quotation_number, 'revision_number': revision_number,
        'revision_label': 'Original' if revision_number == 0 else f'R{revision_number}',
        'status': status_value, 'pdf_reference': f'{quotation_group_id}/{revision_number}',
        'invoice_id': None, 'invoice_number': None, 'converted_at': None,
        'created_at': created_at, 'revision_created_at': now(), 'updated_at': now(),
        'created_by': request.auth.get('username'), 'updated_by': request.auth.get('username'),
        'template_snapshot': {'sample_id': sample_id, 'name': sample_name, 'version': 1, 'style': sample_style},
        'logo_snapshot': logo_snapshot, 'business_profile_snapshot': profile_snapshot,
    }
    try:
        revision_id = db.quotations.insert_one(document).inserted_id
    except DuplicateKeyError:
        return Response({'message': 'Quotation number was already used. Please retry.'}, status=409)
    audit(db, request, 'CREATE' if revision_number == 0 else 'REVISION_CREATE', 'quotation', revision_id,
          after={'quotation_number': quotation_number, 'revision': document['revision_label'], 'grand_total': document['grand_total']})
    return Response({'id': str(revision_id), 'quotation_group_id': quotation_group_id, 'quotation_number': quotation_number,
                     'revision_number': revision_number, 'revision_label': document['revision_label'], 'status': status_value,
                     'pdf_reference': document['pdf_reference'], 'template_snapshot': document['template_snapshot'],
                     'logo_snapshot': document['logo_snapshot'], 'business_profile_snapshot': document['business_profile_snapshot'],
                     'message': 'Quotation saved successfully.'}, status=201)


def _reconcile_conversion(db, revision):
    """Repair the quote status from an already persisted source-linked invoice."""
    if revision.get('status') == 'Converted':
        return revision
    invoice = db.invoices.find_one(scope({'quotation_source_revision_id': str(revision['_id'])}))
    if invoice:
        db.quotations.update_one({'_id': revision['_id'], 'business_id': settings.BUSINESS_ID}, {'$set': {
            'status': 'Converted', 'invoice_id': str(invoice['_id']), 'invoice_number': invoice.get('invoice_no'),
            'converted_at': invoice.get('issued_at') or now(), 'conversion_lock': None,
        }})
        revision = db.quotations.find_one({'_id': revision['_id']})
    return revision


def handle(request, resource, item_id=None, action=None):
    """Dispatch authenticated quotation collection, revision, PDF and conversion APIs."""
    db = get_db()
    collection = db.quotations
    collection.create_index([('business_id', 1), ('quotation_group_id', 1), ('revision_number', 1)], unique=True)
    collection.create_index([('business_id', 1), ('quotation_number', 1)])
    collection.create_index([('business_id', 1), ('customer_snapshot.mobile', 1)])
    collection.create_index([('business_id', 1), ('status', 1), ('created_at', DESCENDING)])

    if request.method == 'POST' and not item_id:
        return _create_revision(db, request, request.data.copy())
    if request.method == 'GET' and not item_id:
        query = scope()
        status_filter = request.query_params.get('status')
        search = request.query_params.get('search', '').strip()
        if search:
            query['$or'] = [{'quotation_number': {'$regex': re.escape(search), '$options': 'i'}},
                            {'customer_snapshot.name': {'$regex': re.escape(search), '$options': 'i'}},
                            {'customer_snapshot.mobile': {'$regex': re.escape(search), '$options': 'i'}}]
        try:
            if request.query_params.get('from'):
                query.setdefault('created_at', {})['$gte'] = datetime.fromisoformat(request.query_params['from']).replace(tzinfo=timezone.utc)
            if request.query_params.get('to'):
                query.setdefault('created_at', {})['$lte'] = datetime.fromisoformat(request.query_params['to']).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        except ValueError:
            return Response({'message': 'Choose a valid date range.'}, status=400)
        try:
            page = max(1, int(request.query_params.get('page', 1)))
            page_size = min(100, max(1, int(request.query_params.get('page_size', 25))))
        except ValueError:
            return Response({'message': 'Page values must be whole numbers.'}, status=400)
        # Resolve the newest revision for every quotation before applying status
        # and pagination, so revisions never inflate the list count or hide groups.
        docs = list(collection.find(query).sort([('created_at', DESCENDING), ('revision_number', DESCENDING)]))
        latest_by_group = {}
        for doc in docs:
            doc = _reconcile_conversion(db, doc)
            key = doc.get('quotation_group_id')
            if key not in latest_by_group or doc.get('revision_number', 0) > latest_by_group[key].get('revision_number', 0):
                latest_by_group[key] = doc
        latest = list(latest_by_group.values())
        if status_filter in ('Created', 'Revised', 'Converted'):
            latest = [doc for doc in latest if doc.get('status') == status_filter]
        def revision_sort_key(doc):
            """Provide a stable chronological key for Mongo UTC datetimes."""
            value = doc.get('created_at') or doc.get('revision_created_at')
            try:
                created = value.timestamp() if value else 0
            except (AttributeError, OSError, ValueError):
                created = 0
            return created, int(doc.get('revision_number', 0))

        latest.sort(key=revision_sort_key, reverse=True)
        total = len(latest)
        results = []
        for doc in latest[(page - 1) * page_size:page * page_size]:
            results.append(clean({'_id': doc['_id'], 'quotation_group_id': doc['quotation_group_id'], 'quotation_number': doc['quotation_number'],
                                  'revision_id': str(doc['_id']), 'revision_number': doc['revision_number'], 'revision_label': doc['revision_label'],
                                  'customer_snapshot': doc['customer_snapshot'], 'created_at': doc['created_at'], 'updated_at': doc['updated_at'],
                                  'grand_total': doc['grand_total'], 'status': doc['status'], 'invoice_number': doc.get('invoice_number')}))
        return Response({'results': results, 'count': total, 'page': page, 'page_size': page_size, 'pages': (total + page_size - 1) // page_size})

    if item_id and action == 'revisions' and request.method == 'POST':
        return _create_revision(db, request, request.data.copy(), item_id)
    if item_id and action == 'revisions' and request.method == 'GET':
        docs = _group_documents(db, item_id)
        if not docs:
            return Response({'message': 'Quotation was not found.'}, status=404)
        return Response({'results': [clean(_reconcile_conversion(db, doc)) for doc in docs], 'count': len(docs)})
    if item_id and action == 'pdf' and request.method == 'GET':
        try:
            revision = collection.find_one(scope({'_id': ObjectId(item_id)}))
        except InvalidId:
            revision = None
        if not revision:
            return Response({'message': 'Quotation revision was not found.'}, status=404)
        return Response({'revision': clean(_reconcile_conversion(db, revision)), 'pdf_reference': revision.get('pdf_reference')})
    if item_id and action == 'convert' and request.method == 'POST':
        # The New Invoice endpoint performs the real conversion after it saves the invoice.
        try:
            revision = collection.find_one(scope({'_id': ObjectId(item_id)}))
        except InvalidId:
            revision = None
        if not revision:
            return Response({'message': 'Quotation revision was not found.'}, status=404)
        revision = _reconcile_conversion(db, revision)
        if revision.get('status') != 'Converted' or revision.get('invoice_id') != str(request.data.get('invoice_id', '')):
            return Response({'message': 'Only the invoice workflow can confirm a saved quotation conversion.'}, status=409)
        return Response({'message': 'Quotation conversion confirmed.', 'invoice_number': revision.get('invoice_number')})

    if item_id and request.method == 'GET':
        try:
            revision = collection.find_one(scope({'_id': ObjectId(item_id)}))
        except InvalidId:
            revision = None
        if revision:
            return Response(clean(_reconcile_conversion(db, revision)))
        docs = _group_documents(db, item_id)
        if docs:
            return Response({'quotation_group_id': item_id, 'quotation_number': docs[0]['quotation_number'],
                             'revisions': [clean(_reconcile_conversion(db, doc)) for doc in docs]})
        return Response({'message': 'Quotation was not found.'}, status=404)
    return Response({'message': 'Unsupported quotation operation.'}, status=405)
