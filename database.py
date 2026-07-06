import sqlite3
import bcrypt
from datetime import datetime
import os

DB_FILE = "bizagent.db"

def get_db_connection():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')

def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))
    except Exception:
        return False

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # 1. businesses table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS businesses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        type TEXT NOT NULL,
        currency TEXT DEFAULT 'UGX',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)
    
    # 2. users table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER,
        name TEXT NOT NULL,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('owner', 'staff')),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE
    )
    """)
    
    # 3. products table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        variant TEXT DEFAULT NULL,
        parent_id INTEGER DEFAULT NULL,
        category TEXT DEFAULT NULL,
        description TEXT DEFAULT NULL,
        buying_price REAL NOT NULL,
        selling_price REAL NOT NULL,
        stock_quantity INTEGER NOT NULL,
        low_stock_threshold INTEGER DEFAULT 5,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (parent_id) REFERENCES products (id) ON DELETE CASCADE
    )
    """)
    
    # Safe migrations for existing databases
    for migration in [
        "ALTER TABLE products ADD COLUMN variant TEXT DEFAULT NULL",
        "ALTER TABLE products ADD COLUMN parent_id INTEGER DEFAULT NULL",
        "ALTER TABLE products ADD COLUMN category TEXT DEFAULT NULL",
        "ALTER TABLE products ADD COLUMN description TEXT DEFAULT NULL",
    ]:
        try:
            cursor.execute(migration)
            conn.commit()
        except Exception:
            pass  # Column already exists
    
    # 4. sales table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        product_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL,
        listed_price REAL NOT NULL,
        actual_price REAL NOT NULL,
        recorded_by INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products (id) ON DELETE CASCADE,
        FOREIGN KEY (recorded_by) REFERENCES users (id)
    )
    """)
    
    # 5. expenses table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        description TEXT NOT NULL,
        amount REAL NOT NULL,
        category TEXT NOT NULL,
        recorded_by INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (recorded_by) REFERENCES users (id)
    )
    """)
    
    # 6. chat_messages table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('user', 'model')),
        message TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
    )
    """)
    
    # 7. user_permissions table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS user_permissions (
        user_id INTEGER NOT NULL,
        permission TEXT NOT NULL,
        PRIMARY KEY (user_id, permission),
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
    )
    """)

    # 8. staff_activities table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS staff_activities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
    )
    """)

    # 9. agent_tasks table — persists pending AI task state between conversation turns.
    # Allows the AI to resume multi-step tasks after page changes or server restarts.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS agent_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        task_type TEXT NOT NULL,
        collected_data TEXT NOT NULL DEFAULT \'{}\',
        missing_fields TEXT NOT NULL DEFAULT \'[]\',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (business_id) REFERENCES businesses (id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
    )
    """)

    conn.commit()
    conn.close()

# Auth Functions
def register_owner(business_name: str, owner_name: str, username: str, password_raw: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Check if username exists
        cursor.execute("SELECT id FROM users WHERE username = ?", (username,))
        if cursor.fetchone():
            raise Exception("Username already exists")
            
        # Create temp business
        cursor.execute(
            "INSERT INTO businesses (name, type, currency) VALUES (?, ?, ?)",
            (business_name, "Pending", "UGX")
        )
        business_id = cursor.lastrowid
        
        # Create owner user
        pass_hash = hash_password(password_raw)
        cursor.execute(
            "INSERT INTO users (business_id, name, username, password_hash, role) VALUES (?, ?, ?, ?, ?)",
            (business_id, owner_name, username, pass_hash, "owner")
        )
        owner_id = cursor.lastrowid
        conn.commit()
        return {"id": owner_id, "business_id": business_id, "username": username, "role": "owner"}
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def authenticate_user(username: str, password_raw: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE username = ?", (username,))
    user = cursor.fetchone()
    conn.close()
    
    if user and verify_password(password_raw, user["password_hash"]):
        return {
            "id": user["id"],
            "business_id": user["business_id"],
            "name": user["name"],
            "username": user["username"],
            "role": user["role"]
        }
    return None

def complete_onboarding(business_id: int, owner_id: int, business_name: str, owner_name: str, business_type: str, currency: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE businesses SET name = ?, type = ?, currency = ? WHERE id = ?",
            (business_name, business_type, currency or "UGX", business_id)
        )
        cursor.execute(
            "UPDATE users SET name = ? WHERE id = ? AND role = 'owner'",
            (owner_name, owner_id)
        )
        conn.commit()
        return True
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def get_business(business_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM businesses WHERE id = ?", (business_id,))
    res = cursor.fetchone()
    conn.close()
    return dict(res) if res else None

# Product CRUD
def add_product(business_id: int, name: str, buying_price: float, selling_price: float, stock_quantity: int, low_stock_threshold: int = 5, variant: str = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO products (business_id, name, variant, buying_price, selling_price, stock_quantity, low_stock_threshold) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (business_id, name, variant, buying_price, selling_price, stock_quantity, low_stock_threshold)
        )
        pid = cursor.lastrowid
        conn.commit()
        return {"id": pid, "name": name, "variant": variant, "buying_price": buying_price, "selling_price": selling_price, "stock_quantity": stock_quantity, "low_stock_threshold": low_stock_threshold}
    finally:
        conn.close()

def get_products(business_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM products WHERE business_id = ? ORDER BY name ASC", (business_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_products_grouped(business_id: int):
    """Returns products structured as parent products with their variants nested inside."""
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Get all parent products (no parent_id set)
    cursor.execute(
        "SELECT * FROM products WHERE business_id = ? AND (parent_id IS NULL OR parent_id = 0) ORDER BY name ASC",
        (business_id,)
    )
    parents = [dict(row) for row in cursor.fetchall()]
    
    for parent in parents:
        # Get variants for this parent
        cursor.execute(
            "SELECT * FROM products WHERE business_id = ? AND parent_id = ? ORDER BY variant ASC",
            (business_id, parent["id"])
        )
        variants = [dict(row) for row in cursor.fetchall()]
        parent["variants"] = variants
        
        if variants:
            parent["total_stock"] = sum(v["stock_quantity"] for v in variants)
        else:
            parent["total_stock"] = parent["stock_quantity"]
    
    conn.close()
    return parents

def add_variant(business_id: int, parent_id: int, variant_name: str, stock_quantity: int, buying_price: float = None, selling_price: float = None):
    """Adds a variant row linked to a parent product. Inherits prices if not provided."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        parent = dict(cursor.execute(
            "SELECT * FROM products WHERE business_id = ? AND id = ?", (business_id, parent_id)
        ).fetchone())
        if not parent:
            raise Exception("Parent product not found")
        
        bp = buying_price if buying_price is not None else parent["buying_price"]
        sp = selling_price if selling_price is not None else parent["selling_price"]
        
        cursor.execute(
            "INSERT INTO products (business_id, name, variant, parent_id, buying_price, selling_price, stock_quantity, low_stock_threshold) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (business_id, parent["name"], variant_name, parent_id, bp, sp, stock_quantity, parent["low_stock_threshold"])
        )
        vid = cursor.lastrowid
        conn.commit()
        return {"id": vid, "parent_id": parent_id, "variant": variant_name, "stock_quantity": stock_quantity, "buying_price": bp, "selling_price": sp}
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def update_variant(business_id: int, variant_id: int, variant_name: str, stock_quantity: int, buying_price: float = None, selling_price: float = None):
    """Updates a variant row."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        variant = cursor.execute(
            "SELECT * FROM products WHERE business_id = ? AND id = ?", (business_id, variant_id)
        ).fetchone()
        if not variant:
            raise Exception("Variant not found")
        
        bp = buying_price if buying_price is not None else variant["buying_price"]
        sp = selling_price if selling_price is not None else variant["selling_price"]
        
        cursor.execute(
            "UPDATE products SET variant = ?, stock_quantity = ?, buying_price = ?, selling_price = ? WHERE business_id = ? AND id = ?",
            (variant_name, stock_quantity, bp, sp, business_id, variant_id)
        )
        conn.commit()
        return True
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def get_product(business_id: int, product_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM products WHERE business_id = ? AND id = ?", (business_id, product_id))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def update_product(business_id: int, product_id: int, name: str, buying_price: float, selling_price: float, stock_quantity: int, low_stock_threshold: int, variant: str = None, category: str = None, description: str = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE products SET name = ?, variant = ?, buying_price = ?, selling_price = ?, stock_quantity = ?, low_stock_threshold = ?, category = ?, description = ? WHERE business_id = ? AND id = ?",
            (name, variant, buying_price, selling_price, stock_quantity, low_stock_threshold, category, description, business_id, product_id)
        )
        conn.commit()
        return True
    finally:
        conn.close()


def merge_duplicate_products(business_id: int):
    """Finds products with identical names, merges their stock into one row, and deletes the duplicates."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Find names that appear more than once
        cursor.execute(
            "SELECT name FROM products WHERE business_id = ? GROUP BY name HAVING COUNT(*) > 1",
            (business_id,)
        )
        duplicate_names = [row["name"] for row in cursor.fetchall()]
        
        merged = []
        for name in duplicate_names:
            cursor.execute(
                "SELECT * FROM products WHERE business_id = ? AND name = ? ORDER BY id ASC",
                (business_id, name)
            )
            dupes = cursor.fetchall()
            
            # Keep the first row, sum all stock quantities
            keep = dupes[0]
            total_stock = sum(d["stock_quantity"] for d in dupes)
            dupe_ids = [d["id"] for d in dupes[1:]]
            
            # Update the keeper with combined stock
            cursor.execute(
                "UPDATE products SET stock_quantity = ? WHERE id = ?",
                (total_stock, keep["id"])
            )
            
            # Reassign any sales records from duplicate rows to the keeper
            for old_id in dupe_ids:
                cursor.execute(
                    "UPDATE sales SET product_id = ? WHERE product_id = ?",
                    (keep["id"], old_id)
                )
                cursor.execute("DELETE FROM products WHERE id = ?", (old_id,))
            
            merged.append({"name": name, "kept_id": keep["id"], "merged_stock": total_stock, "duplicates_removed": len(dupe_ids)})
        
        conn.commit()
        return merged
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def delete_product(business_id: int, product_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM products WHERE business_id = ? AND id = ?", (business_id, product_id))
        conn.commit()
        return True
    finally:
        conn.close()

# Sales CRUD
def record_sale(business_id: int, product_id: int, quantity: int, actual_price: float, recorded_by: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Check product info and stock
        cursor.execute("SELECT * FROM products WHERE business_id = ? AND id = ?", (business_id, product_id))
        product = cursor.fetchone()
        if not product:
            raise Exception("Product not found")
        
        if product["stock_quantity"] < quantity:
            raise Exception(f"Insufficient stock for {product['name']}. Current stock: {product['stock_quantity']}.")
        
        listed_price = product["selling_price"]
        
        # Record Sale
        cursor.execute(
            "INSERT INTO sales (business_id, product_id, quantity, listed_price, actual_price, recorded_by) VALUES (?, ?, ?, ?, ?, ?)",
            (business_id, product_id, quantity, listed_price, actual_price, recorded_by)
        )
        
        # Decrement Stock
        new_stock = product["stock_quantity"] - quantity
        cursor.execute(
            "UPDATE products SET stock_quantity = ? WHERE business_id = ? AND id = ?",
            (new_stock, business_id, product_id)
        )
        
        conn.commit()
        return {
            "sale_id": cursor.lastrowid,
            "product_name": product["name"],
            "quantity": quantity,
            "new_stock": new_stock,
            "low_stock_threshold": product["low_stock_threshold"],
            "actual_price": actual_price,
            "listed_price": listed_price
        }
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()

def get_sales(business_id: int, start_date: str = None, end_date: str = None, product_name: str = None, recorded_by: int = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    
    query = """
        SELECT s.*, p.name as product_name, u.name as recorder_name 
        FROM sales s 
        JOIN products p ON s.product_id = p.id 
        JOIN users u ON s.recorded_by = u.id 
        WHERE s.business_id = ?
    """
    params = [business_id]
    
    if start_date:
        query += " AND s.created_at >= ?"
        params.append(f"{start_date} 00:00:00")
    if end_date:
        query += " AND s.created_at <= ?"
        params.append(f"{end_date} 23:59:59")
    if product_name:
        query += " AND p.name LIKE ?"
        params.append(f"%{product_name}%")
    if recorded_by:
        query += " AND s.recorded_by = ?"
        params.append(recorded_by)
        
    query += " ORDER BY s.created_at DESC"
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

# Expenses CRUD
def log_expense(business_id: int, description: str, amount: float, category: str, recorded_by: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO expenses (business_id, description, amount, category, recorded_by) VALUES (?, ?, ?, ?, ?)",
            (business_id, description, amount, category, recorded_by)
        )
        eid = cursor.lastrowid
        conn.commit()
        return {"id": eid, "description": description, "amount": amount, "category": category}
    finally:
        conn.close()

def get_expenses(business_id: int, category: str = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    query = """
        SELECT e.*, u.name as recorder_name 
        FROM expenses e 
        JOIN users u ON e.recorded_by = u.id 
        WHERE e.business_id = ?
    """
    params = [business_id]
    if category:
        query += " AND e.category = ?"
        params.append(category)
        
    query += " ORDER BY e.created_at DESC"
    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

# Staff Operations
def add_staff(business_id: int, name: str, username: str, password_raw: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Check username uniqueness
        cursor.execute("SELECT id FROM users WHERE username = ?", (username,))
        if cursor.fetchone():
            raise Exception("Username already exists")
            
        pass_hash = hash_password(password_raw)
        cursor.execute(
            "INSERT INTO users (business_id, name, username, password_hash, role) VALUES (?, ?, ?, ?, ?)",
            (business_id, name, username, pass_hash, "staff")
        )
        sid = cursor.lastrowid
        conn.commit()
        return {"id": sid, "name": name, "username": username, "role": "staff"}
    finally:
        conn.close()

def delete_staff(business_id: int, staff_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM users WHERE business_id = ? AND id = ? AND role = 'staff'", (business_id, staff_id))
        conn.commit()
        return True
    finally:
        conn.close()

def reset_staff_password(business_id: int, staff_id: int, new_password_raw: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        pass_hash = hash_password(new_password_raw)
        cursor.execute(
            "UPDATE users SET password_hash = ? WHERE business_id = ? AND id = ? AND role = 'staff'",
            (pass_hash, business_id, staff_id)
        )
        conn.commit()
        return True
    finally:
        conn.close()

def get_staff_members(business_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, name, username, role, created_at FROM users WHERE business_id = ? AND role = 'staff' ORDER BY name ASC",
        (business_id,)
    )
    rows = cursor.fetchall()
    staff = [dict(row) for row in rows]
    for s in staff:
        cursor.execute("SELECT permission FROM user_permissions WHERE user_id = ?", (s["id"],))
        s["permissions"] = [r["permission"] for r in cursor.fetchall()]
    conn.close()
    return staff

# Chat History Operations
def save_chat_message(business_id: int, user_id: int, role: str, message: str):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO chat_messages (business_id, user_id, role, message) VALUES (?, ?, ?, ?)",
            (business_id, user_id, role, message)
        )
        conn.commit()
    finally:
        conn.close()

def get_chat_history(business_id: int, user_id: int, limit: int = 20):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT role, message FROM chat_messages WHERE business_id = ? AND user_id = ? ORDER BY id ASC LIMIT ?",
        (business_id, user_id, limit)
    )
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

# Dashboard Analytics
def get_dashboard_data(business_id: int, user_id: int = None, is_staff: bool = False):
    conn = get_db_connection()
    cursor = conn.cursor()
    
    today = datetime.now().strftime("%Y-%m-%d")
    
    # 1. Low stock alerts
    cursor.execute(
        "SELECT id, name, stock_quantity, low_stock_threshold FROM products WHERE business_id = ? AND stock_quantity <= low_stock_threshold",
        (business_id,)
    )
    low_stock = [dict(row) for row in cursor.fetchall()]
    
    if is_staff:
        # Restricted dashboard for staff
        # Show selling prices, stock levels, and their own sales today
        cursor.execute(
            "SELECT COUNT(id) as count, SUM(actual_price * quantity) as total FROM sales WHERE business_id = ? AND recorded_by = ? AND date(created_at) = date('now')",
            (business_id, user_id)
        )
        sales_data = cursor.fetchone()
        conn.close()
        return {
            "sales_count_today": sales_data["count"] or 0,
            "sales_total_today": sales_data["total"] or 0,
            "low_stock_alerts": low_stock,
            "recent_activity": []
        }
        
    # Owner dashboard logic
    # Today's Sales
    cursor.execute(
        "SELECT COUNT(s.id) as count, SUM(s.actual_price * s.quantity) as total_revenue, SUM(p.buying_price * s.quantity) as total_cogs FROM sales s JOIN products p ON s.product_id = p.id WHERE s.business_id = ? AND date(s.created_at) = date('now')",
        (business_id,)
    )
    sales_data = cursor.fetchone()
    sales_total = sales_data["total_revenue"] or 0.0
    cogs_total = sales_data["total_cogs"] or 0.0
    sales_count = sales_data["count"] or 0
    
    # Today's Expenses
    cursor.execute(
        "SELECT SUM(amount) as total FROM expenses WHERE business_id = ? AND date(created_at) = date('now')",
        (business_id,)
    )
    expenses_data = cursor.fetchone()
    expenses_total = expenses_data["total"] or 0.0
    
    # Profit calculation
    # Net Profit = Today's Sales - Cost of Goods Sold (buying price * qty) - Today's Expenses
    net_profit = sales_total - cogs_total - expenses_total
    
    # Recent activity log
    cursor.execute(
        """
        SELECT 'sale' as type, p.name as item, s.quantity as quantity, s.actual_price as amount, u.name as recorder, s.created_at as created_at
        FROM sales s
        JOIN products p ON s.product_id = p.id
        JOIN users u ON s.recorded_by = u.id
        WHERE s.business_id = ?
        UNION ALL
        SELECT 'expense' as type, e.description as item, 1 as quantity, e.amount as amount, u.name as recorder, e.created_at as created_at
        FROM expenses e
        JOIN users u ON e.recorded_by = u.id
        WHERE e.business_id = ?
        ORDER BY 6 DESC LIMIT 10
        """,
        (business_id, business_id)
    )
    recent_activity = [dict(row) for row in cursor.fetchall()]
    
    conn.close()
    return {
        "sales_count_today": sales_count,
        "sales_total_today": sales_total,
        "expenses_total_today": expenses_total,
        "net_profit_today": net_profit,
        "low_stock_alerts": low_stock,
        "recent_activity": recent_activity
    }

# Staff Permission & Activity Functions
def has_permission(user_id: int, permission: str) -> bool:
    """Checks if a user has a specific permission. Owners always have all permissions."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT role FROM users WHERE id = ?", (user_id,))
        user = cursor.fetchone()
        if not user:
            return False
        if user["role"] == "owner":
            return True
        cursor.execute(
            "SELECT 1 FROM user_permissions WHERE user_id = ? AND permission = ?",
            (user_id, permission)
        )
        return cursor.fetchone() is not None
    finally:
        conn.close()

def get_user_permissions(user_id: int) -> list:
    """Returns a list of all permissions granted to a staff member."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT permission FROM user_permissions WHERE user_id = ?", (user_id,))
        return [row["permission"] for row in cursor.fetchall()]
    finally:
        conn.close()

def set_user_permissions(user_id: int, permissions: list):
    """Sets/updates the permissions for a staff member."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Delete existing permissions
        cursor.execute("DELETE FROM user_permissions WHERE user_id = ?", (user_id,))
        # Insert new permissions
        for perm in permissions:
            cursor.execute(
                "INSERT OR IGNORE INTO user_permissions (user_id, permission) VALUES (?, ?)",
                (user_id, perm)
            )
        conn.commit()
    finally:
        conn.close()

def log_staff_activity(business_id: int, user_id: int, action: str):
    """Logs an action performed by a staff member."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO staff_activities (business_id, user_id, action) VALUES (?, ?, ?)",
            (business_id, user_id, action)
        )
        conn.commit()
    finally:
        conn.close()

def get_staff_activities(business_id: int, limit: int = 20) -> list:
    """Retrieves recent activities logged for staff members of a business."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT sa.id, sa.action, sa.created_at, u.name as staff_name, u.username as staff_username
            FROM staff_activities sa
            JOIN users u ON sa.user_id = u.id
            WHERE sa.business_id = ?
            ORDER BY sa.created_at DESC
            LIMIT ?
            """,
            (business_id, limit)
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()

# ─────────────────────────────────────────────────────────────────────────────
# Agent Task State — used by agent.py for multi-turn conversation memory
# ─────────────────────────────────────────────────────────────────────────────

import json as _json

def save_agent_task(business_id: int, user_id: int, task_type: str,
                    collected_data: dict, missing_fields: list):
    """Saves or replaces the current pending AI task for a user.
    Only one active task per user is kept at a time."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM agent_tasks WHERE business_id = ? AND user_id = ?",
            (business_id, user_id)
        )
        cursor.execute(
            """INSERT INTO agent_tasks
               (business_id, user_id, task_type, collected_data, missing_fields, updated_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
            (business_id, user_id, task_type,
             _json.dumps(collected_data), _json.dumps(missing_fields))
        )
        conn.commit()
    finally:
        conn.close()


def get_agent_task(business_id: int, user_id: int) -> dict | None:
    """Returns the current pending task for a user, or None if none exists."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """SELECT * FROM agent_tasks
               WHERE business_id = ? AND user_id = ?
               ORDER BY updated_at DESC LIMIT 1""",
            (business_id, user_id)
        )
        row = cursor.fetchone()
        if not row:
            return None
        task = dict(row)
        task["collected_data"] = _json.loads(task["collected_data"])
        task["missing_fields"] = _json.loads(task["missing_fields"])
        return task
    finally:
        conn.close()


def clear_agent_task(business_id: int, user_id: int):
    """Clears the pending task for a user after it is completed or cancelled."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "DELETE FROM agent_tasks WHERE business_id = ? AND user_id = ?",
            (business_id, user_id)
        )
        conn.commit()
    finally:
        conn.close()


def get_recent_chat_history(business_id: int, user_id: int,
                             limit: int = 12, within_minutes: int = 60) -> list:
    """Returns recent chat messages within a time window.

    Uses a time window (default 60 min) to prevent old conversations from
    bleeding into new ones. Falls back to the last 6 messages if nothing
    exists within the window, so continuity is preserved after long breaks.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """SELECT role, message FROM chat_messages
               WHERE business_id = ? AND user_id = ?
               AND created_at >= datetime('now', ? || ' minutes')
               ORDER BY id ASC LIMIT ?""",
            (business_id, user_id, f"-{within_minutes}", limit)
        )
        rows = cursor.fetchall()

        if not rows:
            # Nothing recent — fall back to last few messages for continuity
            cursor.execute(
                """SELECT role, message FROM chat_messages
                   WHERE business_id = ? AND user_id = ?
                   ORDER BY id DESC LIMIT 6""",
                (business_id, user_id)
            )
            rows = list(reversed(cursor.fetchall()))

        return [dict(row) for row in rows]
    finally:
        conn.close()
