import urllib.request, json, urllib.error, time

BASE = 'http://127.0.0.1:8000'

def post(path, payload, token=None):
    data = json.dumps(payload).encode()
    headers = {'Content-Type': 'application/json'}
    if token: headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(BASE+path, data=data, headers=headers, method='POST')
    try:
        res = urllib.request.urlopen(req)
        return res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def get(path, token=None):
    headers = {}
    if token: headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(BASE+path, headers=headers)
    try:
        res = urllib.request.urlopen(req)
        return res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def put(path, payload, token=None):
    data = json.dumps(payload).encode()
    headers = {'Content-Type': 'application/json'}
    if token: headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(BASE+path, data=data, headers=headers, method='PUT')
    try:
        res = urllib.request.urlopen(req)
        return res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def check(label, cond):
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {label}")
    return cond

ts = int(time.time())
errors = []

print("\n=== 1. Setup: Register owner & create business ===")
s, body = post('/api/auth/register', {
    'business_name': f'TestBiz {ts}', 'owner_name': 'Test Owner',
    'username': f'owner_{ts}', 'password': 'ownerpass'
})
if not check(f"Register owner HTTP 200 (got {s})", s == 200): errors.append("register_owner")
OWNER_TOKEN = body.get('token')
s, _ = post('/api/onboarding', {'business_name': f'TestBiz {ts}', 'owner_name': 'Test Owner', 'business_type': 'General Shop', 'currency': 'UGX'}, OWNER_TOKEN)
check(f"Onboarding HTTP 200 (got {s})", s == 200)

print("\n=== 2. Setup: Create product & staff member ===")
s, prod = post('/api/products', {'name': 'Test Item', 'buying_price': 10000, 'selling_price': 15000, 'stock_quantity': 20, 'low_stock_threshold': 3}, OWNER_TOKEN)
if not check(f"Add product HTTP 200 (got {s})", s == 200): errors.append("add_product_owner")
PROD_ID = prod.get('id')

s, staff = post('/api/staff', {'name': 'Jane Staff', 'username': f'staff_{ts}', 'password': 'staffpass'}, OWNER_TOKEN)
if not check(f"Add staff HTTP 200 (got {s})", s == 200): errors.append("add_staff")
STAFF_ID = staff.get('id')

s, login = post('/api/auth/login', {'username': f'staff_{ts}', 'password': 'staffpass'})
check(f"Staff login HTTP 200 (got {s})", s == 200)
STAFF_TOKEN = login.get('token')

print("\n=== 3. Default staff: NO extra permissions ===")
s, _ = get('/api/expenses', STAFF_TOKEN)
check(f"Staff GET expenses without view_reports → 403 (got {s})", s == 403)

s, _ = post('/api/expenses', {'description': 'Test', 'amount': 5000, 'category': 'Others'}, STAFF_TOKEN)
check(f"Staff POST expense without log_expenses → 403 (got {s})", s == 403)

s, _ = post('/api/products', {'name': 'New Item', 'buying_price': 5000, 'selling_price': 8000, 'stock_quantity': 10, 'low_stock_threshold': 2}, STAFF_TOKEN)
check(f"Staff POST product without add_stock → 403 (got {s})", s == 403)

s, prods = get('/api/products', STAFF_TOKEN)
has_buying = any('buying_price' in p for p in prods) if isinstance(prods, list) else False
check(f"Staff GET products → no buying_price exposed (has={has_buying})", not has_buying)

print("\n=== 4. Grant log_expenses permission to staff ===")
s, r = post(f'/api/staff/{STAFF_ID}/permissions', {'permissions': ['log_expenses']}, OWNER_TOKEN)
check(f"Set log_expenses permission HTTP 200 (got {s})", s == 200)

s, exp = post('/api/expenses', {'description': 'Staff expense test', 'amount': 8000, 'category': 'Utilities'}, STAFF_TOKEN)
check(f"Staff POST expense WITH log_expenses → 200 (got {s})", s == 200)

s, _ = get('/api/expenses', STAFF_TOKEN)
check(f"Staff GET expenses without view_reports still → 403 (got {s})", s == 403)

print("\n=== 5. Grant add_stock permission to staff ===")
s, _ = post(f'/api/staff/{STAFF_ID}/permissions', {'permissions': ['log_expenses', 'add_stock']}, OWNER_TOKEN)
check(f"Grant add_stock alongside log_expenses → 200 (got {s})", s == 200)

s, _ = post('/api/products', {'name': 'Staff New Item', 'buying_price': 6000, 'selling_price': 9000, 'stock_quantity': 5, 'low_stock_threshold': 2}, STAFF_TOKEN)
check(f"Staff POST product WITH add_stock → 200 (got {s})", s == 200)

print("\n=== 6. Grant view_reports permission to staff ===")
s, _ = post(f'/api/staff/{STAFF_ID}/permissions', {'permissions': ['log_expenses', 'add_stock', 'view_reports']}, OWNER_TOKEN)
check(f"Grant view_reports → 200 (got {s})", s == 200)

s, exps = get('/api/expenses', STAFF_TOKEN)
check(f"Staff GET expenses WITH view_reports → 200 (got {s})", s == 200)

s, prods2 = get('/api/products', STAFF_TOKEN)
has_buying2 = any('buying_price' in p for p in prods2) if isinstance(prods2, list) else False
check(f"Staff GET products WITH view_reports → buying_price visible (has={has_buying2})", has_buying2)

print("\n=== 7. Verify staff activity log ===")
s, activities = get('/api/staff/activities', OWNER_TOKEN)
check(f"Owner GET staff/activities → 200 (got {s})", s == 200)
check(f"Staff activities logged (count={len(activities) if isinstance(activities, list) else 0})", isinstance(activities, list) and len(activities) > 0)

s, _ = get('/api/staff/activities', STAFF_TOKEN)
check(f"Staff GET staff/activities → 403 (got {s})", s == 403)

print("\n=== 8. Staff cannot grant permissions to themselves ===")
s, _ = post(f'/api/staff/{STAFF_ID}/permissions', {'permissions': ['add_stock']}, STAFF_TOKEN)
check(f"Staff setting own permissions → 403 (got {s})", s == 403)

print("\n=== 9. Owner always has full access ===")
s, _ = get('/api/expenses', OWNER_TOKEN)
check(f"Owner GET expenses → 200 (got {s})", s == 200)
s, _ = get('/api/dashboard', OWNER_TOKEN)
check(f"Owner GET dashboard → 200 (got {s})", s == 200)

print("\n=== 10. Revoke all permissions ===")
s, _ = post(f'/api/staff/{STAFF_ID}/permissions', {'permissions': []}, OWNER_TOKEN)
check(f"Revoke all permissions → 200 (got {s})", s == 200)

s, _ = post('/api/expenses', {'description': 'After revoke', 'amount': 1000, 'category': 'Others'}, STAFF_TOKEN)
check(f"Staff POST expense after revoke → 403 (got {s})", s == 403)

print(f"\n{'='*40}")
print(f"Done. Errors: {errors if errors else 'None'}")
