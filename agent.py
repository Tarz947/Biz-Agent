"""
agent.py — BizAgent AI Layer
Handles all Gemini AI interactions for the BizAgent system.

Architecture:
- Pending task state is persisted to DB so multi-turn conversations
  survive page changes and server restarts.
- Chat history is windowed to the last 60 minutes to prevent old
  conversations from polluting new requests.
- Product lookups go through shared helpers (find_product, find_variant)
  with fuzzy matching — no duplicated lookup logic.
- Tools are atomic and focused. Gemini selects them based on intent.
"""

import os
import re

from dotenv import load_dotenv
from google import genai
from google.genai import types
import database

load_dotenv()


# ─────────────────────────────────────────────────────────────────────────────
# FUZZY MATCHING HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _normalise(text: str) -> str:
    """Strips punctuation/spaces and lowercases for fuzzy comparison."""
    return re.sub(r"[\s\-_/]+", "", text.lower().strip())


def _fuzzy_match(query: str, name: str) -> bool:
    """Returns True if query matches name using several strategies."""
    q = _normalise(query)
    n = _normalise(name)
    return q == n or q in n or n in q


def find_product(business_id: int, name: str) -> dict | None:
    """Finds a parent product by name using exact then fuzzy matching.
    Returns the product dict or None. Never invents a match."""
    products = database.get_products(business_id)
    parents = [p for p in products if not p.get("parent_id")]

    # 1. Exact match
    for p in parents:
        if p["name"].lower().strip() == name.lower().strip():
            return p

    # 2. Fuzzy match
    for p in parents:
        if _fuzzy_match(name, p["name"]):
            return p

    return None


def find_variant(business_id: int, parent_id: int, variant_name: str) -> dict | None:
    """Finds a variant of a specific parent product. Returns dict or None."""
    products = database.get_products(business_id)
    variants = [p for p in products if p.get("parent_id") == parent_id]

    for v in variants:
        label = v.get("variant") or ""
        if label.lower().strip() == variant_name.lower().strip():
            return v
        if _fuzzy_match(variant_name, label):
            return v

    return None


def get_product_variants(business_id: int, parent_id: int) -> list:
    """Returns all variants for a given parent product."""
    products = database.get_products(business_id)
    return [p for p in products if p.get("parent_id") == parent_id]


# ─────────────────────────────────────────────────────────────────────────────
# INVENTORY CONTEXT BUILDER
# Injected into every AI call so Gemini reasons from real data.
# ─────────────────────────────────────────────────────────────────────────────

def build_inventory_context(business_id: int) -> str:
    """Returns a plain-text snapshot of the current inventory."""
    try:
        products = database.get_products_grouped(business_id)
        if not products:
            return "INVENTORY: Empty. No products have been added yet."

        lines = ["CURRENT INVENTORY:"]
        for p in products:
            variants = p.get("variants") or []
            if variants:
                total = sum(v["stock_quantity"] for v in variants)
                lines.append(f'  [{p["id"]}] {p["name"]} — {len(variants)} variant(s), total stock: {total}')
                for v in variants:
                    flag = " [LOW]" if v["stock_quantity"] <= v["low_stock_threshold"] else ""
                    lines.append(f'       variant "{v["variant"]}" (id:{v["id"]}) stock:{v["stock_quantity"]} price:{v["selling_price"]:,.0f}{flag}')
            else:
                flag = " [LOW]" if p["stock_quantity"] <= p["low_stock_threshold"] else ""
                lines.append(f'  [{p["id"]}] {p["name"]} — stock:{p["stock_quantity"]} sell:{p["selling_price"]:,.0f}{flag}')
        return "\n".join(lines)
    except Exception:
        return "INVENTORY: Could not load."


# ─────────────────────────────────────────────────────────────────────────────
# PENDING TASK CONTEXT BUILDER
# If there is an unfinished task, remind Gemini what it was doing.
# ─────────────────────────────────────────────────────────────────────────────

def build_task_context(business_id: int, user_id: int) -> str:
    """Returns a description of any pending task so Gemini can resume it."""
    task = database.get_agent_task(business_id, user_id)
    if not task:
        return ""

    collected = task["collected_data"]
    missing = task["missing_fields"]

    lines = [
        "PENDING TASK (you were in the middle of this — resume it):",
        f"  Task type: {task['task_type']}",
    ]
    if collected:
        lines.append(f"  Already collected: {collected}")
    if missing:
        lines.append(f"  Still need: {missing}")
    lines.append("  The user's current message is a reply to your last question about this task.")
    lines.append("  Do NOT start a new task. Continue and complete this one first.")
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# MAIN AGENT
# ─────────────────────────────────────────────────────────────────────────────

def run_agent_chat(message: str, user_id: int, business_id: int, role: str) -> str:
    print("=== NEW AGENT RUNNING ===")
    print("Message:", message)
    """Entry point. Processes a user message and returns the AI response."""

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return "Error: GEMINI_API_KEY is not set."

    biz = database.get_business(business_id)
    currency = biz["currency"] if biz else "UGX"

    can_add_stock    = database.has_permission(user_id, "add_stock")
    can_view_reports = database.has_permission(user_id, "view_reports")
    can_log_expenses = database.has_permission(user_id, "log_expenses")
    is_owner         = (role == "owner")


    # ─────────────────────────────────────────────────────────────────────────
    # TOOLS
    # Each tool does exactly one thing. Gemini selects based on intent.
    # Shared helpers (find_product, find_variant) prevent duplicated logic.
    # ─────────────────────────────────────────────────────────────────────────

    def search_products(query: str = None) -> str:
        """Search the inventory. Call this before any action to verify a product exists.
        Returns all products if query is empty, or filtered results if a name is given.

        Args:
            query: Product name or keyword to search for. Leave empty for full list.
        """
        try:
            products = database.get_products_grouped(business_id)
            if not products:
                return "Inventory is empty. No products yet."

            if query:
                q = query.lower().strip()
                products = [
                    p for p in products
                    if _fuzzy_match(q, p["name"])
                    or any(_fuzzy_match(q, v.get("variant") or "") for v in p.get("variants") or [])
                ]
                if not products:
                    return f"No products matching '{query}' found."

            lines = []
            for p in products:
                variants = p.get("variants") or []
                if variants:
                    total = sum(v["stock_quantity"] for v in variants)
                    lines.append(f'{p["name"]} — {len(variants)} variant(s), total stock: {total}')
                    for v in variants:
                        flag = " (low)" if v["stock_quantity"] <= v["low_stock_threshold"] else ""
                        lines.append(f'  - {v["variant"]}: stock {v["stock_quantity"]}, price {currency} {v["selling_price"]:,.0f}{flag}')
                else:
                    flag = " (low)" if p["stock_quantity"] <= p["low_stock_threshold"] else ""
                    lines.append(f'{p["name"]}: stock {p["stock_quantity"]}, price {currency} {p["selling_price"]:,.0f}{flag}')
            return "\n".join(lines)
        except Exception as e:
            return f"Error searching products: {e}"


    def create_product(name: str, selling_price: float, stock_quantity: int,
                       buying_price: float = 0, low_stock_threshold: int = 5,
                       category: str = None) -> str:
        """Creates a new standalone product with no variants.
        Use add_variant after this if the product needs variants.
        Do NOT call this if the product already exists — check with search_products first.

        Args:
            name: Product name.
            selling_price: Price the product is sold at.
            stock_quantity: Starting stock count.
            buying_price: Cost price (default 0 if not known).
            low_stock_threshold: Alert level (default 5).
            category: Optional category label.
        """
        if not can_add_stock:
            return "You don't have permission to add products."
        try:
            existing = find_product(business_id, name)
            if existing:
                return f"'{existing['name']}' already exists. Use add_variant to add variants, or increase_stock to restock."

            database.add_product(
                business_id=business_id, name=name, buying_price=buying_price,
                selling_price=selling_price, stock_quantity=stock_quantity,
                low_stock_threshold=low_stock_threshold, variant=None
            )
            database.clear_agent_task(business_id, user_id)
            if not is_owner:
                database.log_staff_activity(business_id, user_id, f"Added product '{name}' stock:{stock_quantity}")
            return f"Done. '{name}' added. Stock: {stock_quantity}, price: {currency} {selling_price:,.0f}."
        except Exception as e:
            return f"Error creating product: {e}"


    def update_product_info(product_name: str, selling_price: float = None,
                            buying_price: float = None, low_stock_threshold: int = None,
                            new_name: str = None, category: str = None) -> str:
        """Updates product-level details: name, prices, category, or alert level.
        Does NOT update stock — use increase_stock or set_stock for that.

        Args:
            product_name: Current name of the product to update.
            selling_price: New selling price (optional).
            buying_price: New buying price / cost price (optional).
            low_stock_threshold: New low-stock alert level (optional).
            new_name: Rename the product (optional).
            category: New category label (optional).
        """
        if not can_add_stock:
            return "You don't have permission to update products."
        try:
            match = find_product(business_id, product_name)
            if not match:
                return f"No product called '{product_name}' found."

            database.update_product(
                business_id=business_id, product_id=match["id"],
                name=new_name or match["name"],
                buying_price=buying_price if buying_price is not None else match["buying_price"],
                selling_price=selling_price if selling_price is not None else match["selling_price"],
                stock_quantity=match["stock_quantity"],
                low_stock_threshold=low_stock_threshold if low_stock_threshold is not None else match["low_stock_threshold"],
                category=category or match.get("category"),
                description=match.get("description")
            )
            database.clear_agent_task(business_id, user_id)
            return f"Done. '{match['name']}' updated."
        except Exception as e:
            return f"Error: {e}"


    def delete_product(product_name: str) -> str:
        """Permanently deletes a product and all its variants. Owner only.

        Args:
            product_name: Name of the product to delete.
        """
        if not is_owner:
            return "Only the owner can delete products."
        try:
            match = find_product(business_id, product_name)
            if not match:
                return f"No product called '{product_name}' found."
            database.delete_product(business_id, match["id"])
            database.clear_agent_task(business_id, user_id)
            return f"'{match['name']}' deleted."
        except Exception as e:
            return f"Error: {e}"


    def add_variant(product_name: str, variant_name: str, stock_quantity: int,
                    selling_price: float = None, buying_price: float = None) -> str:
        """Adds a variant to an existing product (e.g. size, colour, code).
        The variant inherits the parent product's prices unless overridden.
        Call this once per variant — not all at once.

        Args:
            product_name: Name of the parent product.
            variant_name: Label for this variant (e.g. 'Large', 'Red', 'B2').
            stock_quantity: Initial stock for this variant.
            selling_price: Override selling price (optional — inherits parent if blank).
            buying_price: Override cost price (optional — inherits parent if blank).
        """
        if not can_add_stock:
            return "You don't have permission to add variants."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found. Create it first."

            database.add_variant(
                business_id=business_id, parent_id=parent["id"],
                variant_name=variant_name, stock_quantity=stock_quantity,
                buying_price=buying_price, selling_price=selling_price
            )
            sp = selling_price or parent["selling_price"]
            if not is_owner:
                database.log_staff_activity(business_id, user_id, f"Added variant '{variant_name}' to '{parent['name']}' stock:{stock_quantity}")
            return f"Added variant '{variant_name}' to '{parent['name']}'. Stock: {stock_quantity}, price: {currency} {sp:,.0f}."
        except Exception as e:
            return f"Error: {e}"


    def update_variant_info(product_name: str, variant_name: str,
                             new_variant_name: str = None, selling_price: float = None,
                             buying_price: float = None) -> str:
        """Updates a variant's label or price. Does not change stock.

        Args:
            product_name: Name of the parent product.
            variant_name: Current label of the variant.
            new_variant_name: New label (optional).
            selling_price: New selling price (optional).
            buying_price: New cost price (optional).
        """
        if not can_add_stock:
            return "You don't have permission to update variants."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found."
            variant = find_variant(business_id, parent["id"], variant_name)
            if not variant:
                return f"Variant '{variant_name}' not found under '{parent['name']}'."

            database.update_variant(
                business_id=business_id, variant_id=variant["id"],
                variant_name=new_variant_name or variant["variant"],
                stock_quantity=variant["stock_quantity"],
                buying_price=buying_price, selling_price=selling_price
            )
            database.clear_agent_task(business_id, user_id)
            return f"Done. Variant '{variant_name}' updated."
        except Exception as e:
            return f"Error: {e}"


    def delete_variant(product_name: str, variant_name: str) -> str:
        """Deletes a specific variant from a product. Owner only.

        Args:
            product_name: Name of the parent product.
            variant_name: Label of the variant to delete.
        """
        if not is_owner:
            return "Only the owner can delete variants."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found."
            variant = find_variant(business_id, parent["id"], variant_name)
            if not variant:
                return f"Variant '{variant_name}' not found under '{parent['name']}'."
            database.delete_product(business_id, variant["id"])
            database.clear_agent_task(business_id, user_id)
            return f"Variant '{variant_name}' deleted from '{parent['name']}'."
        except Exception as e:
            return f"Error: {e}"


    def increase_stock(product_name: str, quantity: int, variant_name: str = None) -> str:
        """Adds stock to a product or variant. Use when new stock arrives.
        If the product has variants and no variant is specified, ask which one.

        Args:
            product_name: Name of the product.
            quantity: Number of units to add.
            variant_name: Specific variant label (required if product has variants).
        """
        if not can_add_stock:
            return "You don't have permission to update stock."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found."

            variants = get_product_variants(business_id, parent["id"])

            if variants and not variant_name:
                names = ", ".join(v["variant"] for v in variants)
                return f"'{parent['name']}' has variants: {names}. Which one are you restocking?"

            if variants:
                v = find_variant(business_id, parent["id"], variant_name)
                if not v:
                    names = ", ".join(x["variant"] for x in variants)
                    return f"Variant '{variant_name}' not found. Options: {names}."
                new_stock = v["stock_quantity"] + quantity
                database.update_variant(business_id=business_id, variant_id=v["id"],
                                        variant_name=v["variant"], stock_quantity=new_stock)
                if not is_owner:
                    database.log_staff_activity(business_id, user_id, f"Restocked '{parent['name']}' ({variant_name}) +{quantity}")
                database.clear_agent_task(business_id, user_id)
                return f"Done. '{parent['name']} — {v['variant']}': new stock {new_stock}."
            else:
                new_stock = parent["stock_quantity"] + quantity
                database.update_product(business_id=business_id, product_id=parent["id"],
                                        name=parent["name"], buying_price=parent["buying_price"],
                                        selling_price=parent["selling_price"], stock_quantity=new_stock,
                                        low_stock_threshold=parent["low_stock_threshold"])
                if not is_owner:
                    database.log_staff_activity(business_id, user_id, f"Restocked '{parent['name']}' +{quantity}")
                database.clear_agent_task(business_id, user_id)
                return f"Done. '{parent['name']}': new stock {new_stock}."
        except Exception as e:
            return f"Error: {e}"


    def set_stock(product_name: str, quantity: int, variant_name: str = None) -> str:
        """Sets stock to an exact number. Use for stock-takes or corrections only.
        Not for recording sales. If the product has variants, variant must be specified.

        Args:
            product_name: Name of the product.
            quantity: Exact stock count to set.
            variant_name: Variant label (required if product has variants).
        """
        if not can_add_stock:
            return "You don't have permission to set stock."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found."

            variants = get_product_variants(business_id, parent["id"])

            if variants and not variant_name:
                names = ", ".join(v["variant"] for v in variants)
                return f"'{parent['name']}' has variants: {names}. Which one?"

            if variants:
                v = find_variant(business_id, parent["id"], variant_name)
                if not v:
                    return f"Variant '{variant_name}' not found."
                database.update_variant(business_id=business_id, variant_id=v["id"],
                                        variant_name=v["variant"], stock_quantity=quantity)
                database.clear_agent_task(business_id, user_id)
                return f"Done. '{parent['name']} — {v['variant']}' stock set to {quantity}."
            else:
                database.update_product(business_id=business_id, product_id=parent["id"],
                                        name=parent["name"], buying_price=parent["buying_price"],
                                        selling_price=parent["selling_price"], stock_quantity=quantity,
                                        low_stock_threshold=parent["low_stock_threshold"])
                database.clear_agent_task(business_id, user_id)
                return f"Done. '{parent['name']}' stock set to {quantity}."
        except Exception as e:
            return f"Error: {e}"


    def record_sale(product_name: str, quantity: int, variant_name: str = None,
                    actual_price_per_unit: float = None) -> str:
        """Records a completed sale and reduces stock automatically.
        If the product has variants, variant must be specified.
        Never guess or invent a product — verify with search_products first if unsure.

        Args:
            product_name: Name of the product sold.
            quantity: Number of units sold.
            variant_name: Variant label (required if product has variants).
            actual_price_per_unit: Price per unit (uses listed price if not given).
        """
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found in inventory."

            variants = get_product_variants(business_id, parent["id"])

            if variants and not variant_name:
                names = ", ".join(v["variant"] for v in variants)
                return f"'{parent['name']}' has variants: {names}. Which one was sold?"

            if variants:
                v = find_variant(business_id, parent["id"], variant_name)
                if not v:
                    names = ", ".join(x["variant"] for x in variants)
                    return f"Variant '{variant_name}' not found. Options: {names}."
                target_id = v["id"]
                listed_price = v["selling_price"]
            else:
                target_id = parent["id"]
                listed_price = parent["selling_price"]

            price = actual_price_per_unit if actual_price_per_unit is not None else listed_price
            total = price * quantity

            result = database.record_sale(business_id=business_id, product_id=target_id,
                                          quantity=quantity, actual_price=total, recorded_by=user_id)

            variant_label = f" ({variant_name})" if variant_name else ""
            msg = f"Recorded. {quantity}x '{parent['name']}{variant_label}' at {currency} {price:,.0f}. Total: {currency} {total:,.0f}. Stock left: {result['new_stock']}."
            if result["new_stock"] <= result["low_stock_threshold"]:
                msg += f" ⚠ Only {result['new_stock']} left."
            if not is_owner:
                database.log_staff_activity(business_id, user_id,
                    f"Sale: {quantity}x '{parent['name']}{variant_label}' at {currency} {price:,.0f}")
            database.clear_agent_task(business_id, user_id)
            return msg
        except Exception as e:
            return f"Error recording sale: {e}"


    def record_expense(description: str, amount: float, category: str = "Others") -> str:
        """Logs a business expense and deducts it from profit calculations.

        Args:
            description: What the expense was for.
            amount: Total amount spent.
            category: Category label (e.g. rent, transport, utilities, stock, marketing).
        """
        if not can_log_expenses:
            return "You don't have permission to log expenses."
        try:
            database.log_expense(business_id=business_id, description=description,
                                 amount=amount, category=category.title(), recorded_by=user_id)
            if not is_owner:
                database.log_staff_activity(business_id, user_id,
                    f"Expense {currency} {amount:,.0f} — {description}")
            database.clear_agent_task(business_id, user_id)
            return f"Done. {currency} {amount:,.0f} logged under '{category.title()}': {description}."
        except Exception as e:
            return f"Error: {e}"


    def get_report(report_type: str, period: str = "today") -> str:
        """Generates a business report in plain language.
        Use for ANY financial question, inventory summary, or performance question.
        The report_type is flexible — infer it from natural language.

        Supported report_type values (not exhaustive):
          sales, profit, revenue       — sales and profit summary
          expenses                     — breakdown of expenses
          best_sellers, top_products   — most sold products
          slow_movers, unsold          — products with no sales
          stock_value, inventory_value — value of stock on hand
          low_stock, stock_alerts      — products below alert level
          inventory, all_stock         — full inventory list

        Supported period values:
          today, this_week, this_month, last_month

        Args:
            report_type: Type of report to generate.
            period: Time range for the report.
        """
        if not can_view_reports:
            return "You don't have permission to view reports."
        try:
            conn = database.get_db_connection()
            cursor = conn.cursor()

            period_map = {
                "today":      "date(created_at) = date('now')",
                "this_week":  "date(created_at) >= date('now', '-7 days')",
                "this_month": "strftime('%Y-%m', created_at) = strftime('%Y-%m', 'now')",
                "last_month": "strftime('%Y-%m', created_at) = strftime('%Y-%m', 'now', '-1 month')",
            }
            label_map = {
                "today": "Today", "this_week": "This week",
                "this_month": "This month", "last_month": "Last month"
            }
            period_sql = period_map.get(period, period_map["today"])
            period_label = label_map.get(period, period.replace("_", " ").title())

            rt = report_type.lower().strip()

            # ── Sales / Profit
            if any(k in rt for k in ("sale", "profit", "revenue", "earn", "make", "money")):
                cursor.execute(
                    f"""SELECT COUNT(s.id) as cnt, SUM(s.actual_price) as revenue,
                               SUM(p.buying_price * s.quantity) as cogs
                        FROM sales s JOIN products p ON s.product_id = p.id
                        WHERE s.business_id = ? AND {period_sql}""", (business_id,))
                row = cursor.fetchone()
                revenue = row["revenue"] or 0
                cogs = row["cogs"] or 0
                count = row["cnt"] or 0
                cursor.execute(
                    f"SELECT SUM(amount) as total FROM expenses WHERE business_id = ? AND {period_sql}",
                    (business_id,))
                expenses = cursor.fetchone()["total"] or 0
                profit = revenue - cogs - expenses
                conn.close()
                return (f"{period_label}:\n"
                        f"- Sales: {count} transactions, {currency} {revenue:,.0f}\n"
                        f"- Expenses: {currency} {expenses:,.0f}\n"
                        f"- Estimated profit: {currency} {profit:,.0f}")

            # ── Expenses
            elif any(k in rt for k in ("expense", "spent", "spend", "cost")):
                cursor.execute(
                    f"""SELECT category, SUM(amount) as total, COUNT(*) as cnt
                        FROM expenses WHERE business_id = ? AND {period_sql}
                        GROUP BY category ORDER BY total DESC""", (business_id,))
                rows = cursor.fetchall()
                conn.close()
                if not rows:
                    return f"No expenses recorded {period_label.lower()}."
                lines = [f"{period_label} expenses:"]
                grand = 0
                for r in rows:
                    lines.append(f"  {r['category']}: {currency} {r['total']:,.0f} ({r['cnt']} entries)")
                    grand += r["total"]
                lines.append(f"  Total: {currency} {grand:,.0f}")
                return "\n".join(lines)

            # ── Best sellers
            elif any(k in rt for k in ("best", "top", "most", "popular", "fast")):
                cursor.execute(
                    f"""SELECT p.name, SUM(s.quantity) as units, SUM(s.actual_price) as revenue
                        FROM sales s JOIN products p ON s.product_id = p.id
                        WHERE s.business_id = ? AND {period_sql}
                        GROUP BY p.name ORDER BY units DESC LIMIT 10""", (business_id,))
                rows = cursor.fetchall()
                conn.close()
                if not rows:
                    return f"No sales recorded {period_label.lower()}."
                lines = [f"Best sellers {period_label.lower()}:"]
                for i, r in enumerate(rows, 1):
                    lines.append(f"  {i}. {r['name']}: {r['units']} units, {currency} {r['revenue']:,.0f}")
                return "\n".join(lines)

            # ── Slow movers
            elif any(k in rt for k in ("slow", "unsold", "not sell", "move")):
                cursor.execute(
                    f"""SELECT p.name FROM products p
                        WHERE p.business_id = ? AND (p.parent_id IS NULL OR p.parent_id = 0)
                        AND p.id NOT IN (
                            SELECT DISTINCT product_id FROM sales
                            WHERE business_id = ? AND {period_sql})""",
                    (business_id, business_id))
                rows = cursor.fetchall()
                conn.close()
                if not rows:
                    return f"All products had at least one sale {period_label.lower()}."
                return f"Products with no sales {period_label.lower()}:\n" + "\n".join(f"  - {r['name']}" for r in rows)

            # ── Stock value
            elif any(k in rt for k in ("stock_value", "inventory_value", "tied", "worth", "value")):
                cursor.execute(
                    "SELECT stock_quantity, buying_price, selling_price FROM products WHERE business_id = ?",
                    (business_id,))
                rows = cursor.fetchall()
                conn.close()
                cost = sum(r["stock_quantity"] * r["buying_price"] for r in rows)
                sell = sum(r["stock_quantity"] * r["selling_price"] for r in rows)
                return (f"Stock value:\n"
                        f"- At buying price: {currency} {cost:,.0f}\n"
                        f"- At selling price: {currency} {sell:,.0f}\n"
                        f"- Potential profit if all sold: {currency} {sell - cost:,.0f}")

            # ── Low stock
            elif any(k in rt for k in ("low", "alert", "running out", "reorder")):
                cursor.execute(
                    """SELECT name, stock_quantity, low_stock_threshold FROM products
                       WHERE business_id = ? AND stock_quantity <= low_stock_threshold""",
                    (business_id,))
                rows = cursor.fetchall()
                conn.close()
                if not rows:
                    return "All products are well stocked."
                lines = ["Products running low:"]
                for r in rows:
                    lines.append(f"  - {r['name']}: {r['stock_quantity']} left (alert at {r['low_stock_threshold']})")
                return "\n".join(lines)

            # ── Inventory / default
            else:
                conn.close()
                return search_products()

        except Exception as e:
            try:
                conn.close()
            except Exception:
                pass
            return f"Error generating report: {e}"


    def set_price(product_name: str, selling_price: float = None,
                  buying_price: float = None, variant_name: str = None) -> str:
        """Updates the selling or buying price of a product or a specific variant.

        Args:
            product_name: Name of the product.
            selling_price: New selling price (optional).
            buying_price: New buying price / cost (optional).
            variant_name: Specific variant to update (optional — updates parent if blank).
        """
        if not can_add_stock:
            return "You don't have permission to update prices."
        try:
            parent = find_product(business_id, product_name)
            if not parent:
                return f"No product called '{product_name}' found."

            if variant_name:
                v = find_variant(business_id, parent["id"], variant_name)
                if not v:
                    return f"Variant '{variant_name}' not found under '{parent['name']}'."
                database.update_variant(business_id=business_id, variant_id=v["id"],
                                        variant_name=v["variant"], stock_quantity=v["stock_quantity"],
                                        buying_price=buying_price, selling_price=selling_price)
                database.clear_agent_task(business_id, user_id)
                return f"Done. Price updated for '{parent['name']} — {v['variant']}'."
            else:
                database.update_product(
                    business_id=business_id, product_id=parent["id"], name=parent["name"],
                    buying_price=buying_price if buying_price is not None else parent["buying_price"],
                    selling_price=selling_price if selling_price is not None else parent["selling_price"],
                    stock_quantity=parent["stock_quantity"],
                    low_stock_threshold=parent["low_stock_threshold"])
                database.clear_agent_task(business_id, user_id)
                return f"Done. Price updated for '{parent['name']}'."
        except Exception as e:
            return f"Error: {e}"


    def save_task_progress(task_type: str, collected_data: dict, missing_fields: list[str]) -> str:
        """Saves the current state of a multi-step task so it can be resumed.
        Call this when you have asked the user a question and are waiting for their reply.
        Do NOT call this after a task is completed.

        Args:
            task_type: Short description of the task (e.g. 'create_product', 'add_variants').
            collected_data: Dict of information already gathered from the user.
            missing_fields: List of field names still needed from the user.
        """
        try:
            database.save_agent_task(business_id, user_id, task_type, collected_data, missing_fields)
            return "Task progress saved."
        except Exception as e:
            return f"Could not save task progress: {e}"


    # ── BUILD TOOL LIST ────────────────────────────────────────────────────────

    allowed_tools = [record_sale, search_products, get_report]

    if can_add_stock:
        allowed_tools += [create_product, update_product_info, add_variant,
                          update_variant_info, increase_stock, set_stock, set_price,
                          save_task_progress]
    if is_owner:
        allowed_tools += [delete_product, delete_variant]
    if can_log_expenses:
        allowed_tools.append(record_expense)


    # ── SYSTEM PROMPT ──────────────────────────────────────────────────────────

    inventory_context = build_inventory_context(business_id)
    task_context      = build_task_context(business_id, user_id)

    if is_owner:
        role_context = "OWNER — full access to all features."
    else:
        perms = []
        if can_add_stock:    perms.append("add/restock products and variants")
        if can_log_expenses: perms.append("log expenses")
        if can_view_reports: perms.append("view reports")
        perm_str = ", ".join(perms) if perms else "record sales only"
        role_context = f"STAFF — allowed: {perm_str}. Refuse anything outside this."

    system_instruction = f"""You are BizAgent, an AI assistant for a small business.

ROLE: {role_context}
CURRENCY: {currency}

{inventory_context}

{task_context}

---
RULES:

RESPONSE LENGTH: Maximum 1-3 sentences. No greetings, no intros, no sign-offs.

CONVERSATION STATE:
- The most recently mentioned product in the conversation is the "active product".
- Pronouns like "them", "those", "it" refer to the active product only.
- If the chat history shows only ONE product was discussed, apply follow-up messages to that product.
- If multiple different products were discussed and the pronoun is ambiguous, ask: "Which product do you mean?"
- Never guess. Never apply an action to a product not explicitly confirmed in context.
- After every successful tool call, the active product resets.

MULTI-STEP TASKS:
- Ask for ONE piece of missing information at a time.
- Call save_task_progress after asking, with what you collected and what is still missing.
- When the user replies, check PENDING TASK above and continue — do NOT restart.

TOOL SELECTION:
- Product not in inventory → create_product
- Adding variants → add_variant (one call per variant)
- Sale → record_sale
- Restocking → increase_stock
- Check stock/prices → search_products
- Profit/sales/expenses/performance → get_report
- Change price → set_price
- Correct stock number → set_stock

PRODUCT MATCHING:
- Use fuzzy matching. Confirm close matches before acting.
- If no match, say so. Never invent a product.

STYLE: Direct. No corporate language.
Good: "Done." / "Which variant?" / "Only 3 left." / "That product isn't in your inventory. Add it?"
Bad: "I'd be happy to help you with that! Here is what I found..."
---"""

    # ── CHAT HISTORY ───────────────────────────────────────────────────────────
    # Use windowed history to prevent old conversations bleeding into new ones.

    history_rows = database.get_recent_chat_history(
        business_id, user_id, limit=12, within_minutes=60
    )
    contents = []
    for row in history_rows:
        rm = "user" if row["role"] == "user" else "model"
        contents.append(types.Content(role=rm, parts=[types.Part.from_text(text=row["message"])]))
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=message)]))

    # ── CALL GEMINI ─────────────────────────────────────────────────────────────

    try:
        client = genai.Client(api_key=api_key)
        print("TOOLS:")
        for i, tool in enumerate(allowed_tools):
            print(i, tool.__name__)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=allowed_tools,
                temperature=0.1  # Lower = more deterministic, less hallucination
            )
        )
        reply = response.text
        if not reply:
            reply = "Done."
        return reply
    
    except Exception as e:
        import traceback
        traceback.print_exc()

        err = str(e).lower()

        if (
            "429" in err
            or "quota" in err
            or "resource_exhausted" in err
            or "rate limit" in err
        ):
            return (
                "The AI assistant is temporarily unavailable because the daily AI limit has been reached. "
                "You can continue using the manual Sales, Products and Expenses pages."
            )

        return f"ERROR: {e}"