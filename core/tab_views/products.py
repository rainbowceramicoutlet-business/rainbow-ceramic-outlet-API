import re
from django.conf import settings
from rest_framework.response import Response
from ..db import get_db, scope
from ..security import now
from ..views import _resource_router, audit


PRICE_FIELDS = ('purchase_cost', 'selling_price', 'purchase_cost_per_piece', 'selling_price_per_piece')
COUNT_FIELDS = ('pieces_per_box', 'quantity_boxes', 'quantity_pieces', 'min_stock', 'min_stock_pieces')


def _normalized(value):
    """Normalize a product identity string for safe duplicate comparisons."""
    return str(value or '').strip().casefold()


def _number(value, field, row_number, integer=False, required=False):
    """Validate an imported numeric value and return its numeric representation."""
    text = str(value if value is not None else '').strip()
    if not text and not required:
        return 0
    pattern = r'^\d+$' if integer else r'^\d+(?:\.\d{1,2})?$'
    if not re.fullmatch(pattern, text):
        kind = 'whole number' if integer else 'number with up to 2 decimal places'
        raise ValueError(f'Row {row_number}: {field.replace("_", " ")} must be a {kind}.')
    result = int(text) if integer else round(float(text), 2)
    if result < 0:
        raise ValueError(f'Row {row_number}: {field.replace("_", " ")} cannot be negative.')
    return result


def _identity(product):
    """Return product name, product ID and barcode in comparison order."""
    return tuple(_normalized(product.get(key)) for key in ('name', 'product_code', 'barcode'))


def _find_identity_collision(db, row):
    """Find a saved product that collides on any supplied identity field."""
    clauses = []
    for key in ('name', 'product_code', 'barcode'):
        value = _normalized(row.get(key))
        if value:
            clauses.append({key: {'$regex': f'^{re.escape(str(row.get(key)).strip())}$', '$options': 'i'}})
    return db.products.find_one(scope({'$or': clauses})) if clauses else None


def _prepare_import_rows(db, rows):
    """Validate all CSV rows and classify safe updates before changing data."""
    prepared = []
    conflicts = []
    seen = []
    for row_number, source in enumerate(rows, start=2):
        row = dict(source)
        row['name'] = str(row.get('name') or '').strip()
        row['product_code'] = str(row.get('product_code') or '').strip()
        row['unit_type'] = str(row.get('unit_type') or 'box').strip().lower()
        row['alias'] = str(row.get('alias') or '').strip()
        row['barcode'] = str(row.get('barcode') or '').strip()
        row['category'] = str(row.get('category') or '').strip()
        row['description'] = str(row.get('description') or '').strip()
        if not row['name']:
            raise ValueError(f'Row {row_number}: product name is required.')
        if not row['product_code']:
            raise ValueError(f'Row {row_number}: product ID is required.')
        if row['unit_type'] not in ('box', 'piece'):
            raise ValueError(f'Row {row_number}: unit type must be Box or Piece.')

        row['pieces_per_box'] = _number(row.get('pieces_per_box'), 'pieces per box', row_number, integer=True, required=row['unit_type'] == 'box')
        if row['unit_type'] == 'box' and row['pieces_per_box'] < 1:
            raise ValueError(f'Row {row_number}: pieces per box must be at least 1.')
        row['quantity_boxes'] = _number(row.get('quantity_boxes'), 'boxes in stock', row_number, integer=True)
        if row['unit_type'] == 'piece' and row['quantity_boxes'] > 0:
            raise ValueError(f'Row {row_number}: piece products must use piece quantity, not boxes.')
        row['quantity_pieces'] = _number(row.get('quantity_pieces'), 'pieces in stock', row_number, integer=True)
        row['min_stock'] = _number(row.get('min_stock'), 'minimum stock', row_number, integer=True)
        row['min_stock_pieces'] = _number(row.get('min_stock_pieces'), 'minimum loose pieces warning', row_number, integer=True)
        required_prices = PRICE_FIELDS if row['unit_type'] == 'box' else ('purchase_cost_per_piece', 'selling_price_per_piece')
        for field in PRICE_FIELDS:
            row[field] = _number(row.get(field), field, row_number, required=field in required_prices)
        row['gst_rate'] = _number(row.get('gst_rate'), 'GST rate', row_number)
        if row['gst_rate'] > 100:
            raise ValueError(f'Row {row_number}: GST rate cannot exceed 100.')

        if row['unit_type'] == 'piece':
            row['pieces_per_box'] = max(1, row['pieces_per_box'])
            row['purchase_cost'] = row['purchase_cost_per_piece']
            row['selling_price'] = row['selling_price_per_piece']
            row['quantity_boxes'] = 0
        row['min_stock_unit'] = row['unit_type']
        row['system_min_stock'] = row['min_stock'] * row['pieces_per_box'] if row['unit_type'] == 'box' else row['min_stock']

        identity = _identity(row)
        duplicate_row = next((item for item in seen if any(identity[index] and identity[index] == item['identity'][index] for index in range(3))), None)
        if duplicate_row:
            conflicts.append({'row': row_number, 'message': f'Identity conflicts with CSV row {duplicate_row["row"]}.'})
        seen.append({'row': row_number, 'identity': identity})

        existing = _find_identity_collision(db, row)
        if existing and _identity(existing) != identity:
            conflicts.append({'row': row_number, 'message': f'Name, product ID or barcode already belongs to “{existing.get("name", "another product")}”.'} )
        elif existing:
            if not row.get('update_existing'):
                conflicts.append({'row': row_number, 'message': 'This product already exists. Review it and choose update in the preview.'})
            else:
                stock = db.inventory.find_one(scope({'product_id': str(existing['_id'])})) or {}
                previous_pieces = int(stock.get('quantity_boxes', 0)) * max(1, int(existing.get('pieces_per_box', 1))) + int(stock.get('quantity_pieces', 0))
                incoming_pieces = row['quantity_boxes'] * row['pieces_per_box'] + row['quantity_pieces']
                if incoming_pieces > previous_pieces and not row.get('confirm_stock'):
                    conflicts.append({'row': row_number, 'message': 'Confirm the stock increase before updating this product.'})
                row['_existing'] = existing
                row['_stock_before'] = stock
                row['_stock_after_pieces'] = incoming_pieces
        prepared.append(row)

    if conflicts:
        details = '; '.join(f'Row {item["row"]}: {item["message"]}' for item in conflicts)
        raise ValueError(details)
    return prepared


def _save_import_rows(request, rows):
    """Insert new products or update exact identity matches and opening stock."""
    db = get_db()
    prepared = _prepare_import_rows(db, rows)
    updated = 0
    created = 0
    for row in prepared:
        product = {key: row.get(key, '') for key in ('name', 'product_code', 'alias', 'barcode', 'category', 'description')}
        product.update({key: row[key] for key in PRICE_FIELDS})
        product.update({'pieces_per_box': row['pieces_per_box'], 'gst_rate': row['gst_rate'], 'min_stock': row['system_min_stock'], 'min_stock_pieces': row['min_stock_pieces'] if row['unit_type'] == 'box' else 0, 'min_stock_unit': row['min_stock_unit'], 'unit_type': row['unit_type'], 'active': True})
        existing = row.get('_existing')
        stock = row.get('_stock_before') or {}
        if existing:
            product.update({'updated_at': now(), 'updated_by': request.auth.get('username')})
            db.products.update_one({'_id': existing['_id'], 'business_id': settings.BUSINESS_ID}, {'$set': product})
            product_id = str(existing['_id'])
            updated += 1
        else:
            product.update({'business_id': settings.BUSINESS_ID, 'created_at': now(), 'created_by': request.auth.get('username')})
            product_id = str(db.products.insert_one(product).inserted_id)
            created += 1

        stock_data = {'business_id': settings.BUSINESS_ID, 'product_id': product_id, 'quantity_boxes': row['quantity_boxes'], 'quantity_pieces': row['quantity_pieces'], 'min_stock': row['system_min_stock'], 'min_stock_pieces': row['min_stock_pieces'] if row['unit_type'] == 'box' else 0, 'reference': 'CSV bulk import', 'updated_at': now(), 'updated_by': request.auth.get('username')}
        if stock:
            db.inventory.update_one({'_id': stock['_id'], 'business_id': settings.BUSINESS_ID}, {'$set': stock_data})
            operation = 'IMPORT_UPDATE'
            before = {'boxes': stock.get('quantity_boxes', 0), 'pieces': stock.get('quantity_pieces', 0)}
        else:
            stock_data.update({'created_at': now(), 'created_by': request.auth.get('username')})
            db.inventory.insert_one(stock_data)
            operation = 'IMPORT'
            before = None
        db.stock_movements.insert_one({'business_id': settings.BUSINESS_ID, 'product_id': product_id, 'operation': operation, 'before': before, 'boxes': row['quantity_boxes'], 'pieces': row['quantity_pieces'], 'reference': 'CSV bulk import', 'actor': request.auth.get('username'), 'created_at': now()})
        audit(db, request, 'PRODUCT_IMPORT_UPDATE' if existing else 'PRODUCT_IMPORT', 'product', product_id, before=before, after={'name': row['name'], 'product_code': row['product_code'], 'boxes': row['quantity_boxes'], 'pieces': row['quantity_pieces']})
    return Response({'message': f'{created} products added; {updated} existing products updated.', 'created': created, 'updated': updated}, status=201)


def handle(request, resource, item_id=None, action=None):
    """Route product imports to the validated bulk flow and other requests to the resource API."""
    if resource == 'products' and item_id == 'import' and request.method == 'POST':
        rows = request.data.get('rows', [])
        if not isinstance(rows, list) or not rows:
            return Response({'message': 'Choose a CSV file with at least one product row.'}, status=400)
        try:
            return _save_import_rows(request, rows)
        except ValueError as error:
            return Response({'message': str(error)}, status=400)
        except Exception:
            return Response({'message': 'The product import could not be completed. No further rows were processed.'}, status=500)
    return _resource_router(request, resource, item_id, action)
