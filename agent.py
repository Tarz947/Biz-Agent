import os
import sqlite3
from dotenv import load_dotenv
from google import genai
from google.genai import types
import database

# Load environment variables from .env file
load_dotenv()

def find_product_match(business_id: int, name_query: str):
    """Finds the best product match in the database for the given query."""
    conn = database.get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM products WHERE business_id = ?", (business_id,))
        products = [dict(row) for row in cursor.fetchall()]
        
        if not products:
            return None, "No products found in database."
            
        name_query = name_query.lower().strip()
        
        # 1. Exact match
        for p in products:
            if p["name"].lower() == name_query:
                return p, None
                
        # 2. Substring match (product name contains query)
        matches = []
        for p in products:
            if name_query in p["name"].lower() or p["name"].lower() in name_query:
                matches.append(p)
                
        if len(matches) == 1:
            return matches[0], None
        elif len(matches) > 1:
            names = ", ".join([f"'{m['name']}'" for m in matches])
            return None, f"multiple_matches:{names}"
            
        return None, "not_found"
    finally:
        conn.close()


def run_agent_chat(message: str, user_id: int, business_id: int, role: str) -> str:
    """Runs the Gemini AI Agent to process the user's message and return a response."""
    
    # 1. Check API Key
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return "Error: GEMINI_API_KEY environment variable is not set. Please set it in your .env file."
        
    # Get business details for currency
    biz = database.get_business(business_id)
    currency = biz["currency"] if biz else "UGX"

    # 2. Determine user's permissions dynamically
    #    Owners always have all permissions (has_permission returns True for owner)
    can_add_stock    = database.has_permission(user_id, "add_stock")
    can_view_reports = database.has_permission(user_id, "view_reports")
    can_log_expenses = database.has_permission(user_id, "log_expenses")
    is_owner         = (role == "owner")

    # 3. Define tools inside a closure to capture business_id, user_id, and role
    def record_sale(product_name: str, quantity: int, actual_price_per_unit: float = None) -> str:
        """Records a sale of a product in the database.
        
        Args:
            product_name: The name of the product sold.
            quantity: The quantity of items sold.
            actual_price_per_unit: The actual selling price per unit. If not specified, the product's listed selling price will be used.
        """
        # Find product match
        product, err = find_product_match(business_id, product_name)
        if err:
            if err == "No products found in database.":
                return "You do not have any products in your inventory yet. Please add products first."
            elif err.startswith("multiple_matches:"):
                names = err.split(":", 1)[1]
                return f"I found multiple products matching your description: {names}. Which one did you mean?"
            else:
                return f"Could not find a product matching '{product_name}' in your inventory. Please check the spelling or add it first."
                
        # Determine actual price
        price_to_use = actual_price_per_unit if actual_price_per_unit is not None else product["selling_price"]
        total_price = price_to_use * quantity
        
        try:
            result = database.record_sale(
                business_id=business_id,
                product_id=product["id"],
                quantity=quantity,
                actual_price=total_price,
                recorded_by=user_id
            )
            
            response_msg = f"Recorded sale of {quantity} '{product['name']}' at {currency} {price_to_use:,.0f} each. Total: {currency} {total_price:,.0f}."
            
            # Stock alert check
            if result["new_stock"] <= result["low_stock_threshold"]:
                response_msg += f"\n⚠️ WARNING: '{product['name']}' is running low! Current stock: {result['new_stock']} (Threshold: {result['low_stock_threshold']})."
            else:
                response_msg += f" Stock left: {result['new_stock']}."
                
            return response_msg
        except Exception as e:
            return f"Error recording sale: {str(e)}"


    def record_expense(description: str, amount: float, category: str = "Others") -> str:
        """Logs an expense in the database.
        
        Args:
            description: What the money was spent on.
            amount: The total amount spent.
            category: The category of the expense (e.g. utilities, rent, stock, transport, others).
        """
        if not can_log_expenses:
            return "Webale, but you do not have the 'Log Expenses' permission. Please ask the business owner to grant you access."

        try:
            database.log_expense(
                business_id=business_id,
                description=description,
                amount=amount,
                category=category.title(),
                recorded_by=user_id
            )
            # Log the staff activity if this is a staff member
            if not is_owner:
                database.log_staff_activity(business_id, user_id, f"Logged expense of {currency} {amount:,.0f} for '{description}' under category '{category.title()}'")
            return f"Successfully logged expense of {currency} {amount:,.0f} for '{description}' under category '{category.title()}'."
        except Exception as e:
            return f"Error logging expense: {str(e)}"


    def get_profit_today() -> str:
        """Calculates today's net profit, total sales, and total expenses."""
        if not can_view_reports:
            return "Webale, but you do not have the 'View Reports' permission. Please ask the business owner to grant you access."
            
        try:
            stats = database.get_dashboard_data(business_id=business_id, user_id=user_id, is_staff=False)
            sales = stats["sales_total_today"]
            expenses = stats["expenses_total_today"]
            profit = stats["net_profit_today"]
            
            return (
                f"Today's Financial Summary:\n"
                f"- Total Sales: {currency} {sales:,.0f} ({stats['sales_count_today']} sales)\n"
                f"- Total Expenses: {currency} {expenses:,.0f}\n"
                f"- Net Profit: {currency} {profit:,.0f}"
            )
        except Exception as e:
            return f"Error calculating profit: {str(e)}"


    def get_low_stock_alerts() -> str:
        """Retrieves a list of all products that have low stock levels (below their threshold)."""
        try:
            stats = database.get_dashboard_data(business_id=business_id, user_id=user_id, is_staff=(role == "staff"))
            alerts = stats["low_stock_alerts"]
            
            if not alerts:
                return "Great news! No products are currently running low on stock."
                
            msg = "Here are the products running low on stock:\n"
            for item in alerts:
                msg += f"- {item['name']}: {item['stock_quantity']} units left (Threshold: {item['low_stock_threshold']})\n"
            return msg
        except Exception as e:
            return f"Error checking stock alerts: {str(e)}"


    def add_product(name: str, buying_price: float, selling_price: float, stock_quantity: int, low_stock_threshold: int = 5) -> str:
        """Adds a new product to the inventory or restocks an existing one.
        
        Args:
            name: The name of the product.
            buying_price: The wholesale or buying price of the product.
            selling_price: The retail or listed selling price of the product.
            stock_quantity: Number of units to add or initial stock quantity for new products.
            low_stock_threshold: Alert threshold when stock is low (default is 5).
        """
        if not can_add_stock:
            return "Webale, but you do not have the 'Add Stock' permission. Please ask the business owner to grant you access."
            
        try:
            # Check if product already exists for restock handling
            existing_products = database.get_products(business_id)
            existing_prod = None
            for ep in existing_products:
                if ep["name"].lower().strip() == name.lower().strip():
                    existing_prod = ep
                    break

            if existing_prod:
                new_stock = existing_prod["stock_quantity"] + stock_quantity
                database.update_product(
                    business_id=business_id,
                    product_id=existing_prod["id"],
                    name=existing_prod["name"],
                    buying_price=buying_price,
                    selling_price=selling_price,
                    stock_quantity=new_stock,
                    low_stock_threshold=low_stock_threshold
                )
                if not is_owner:
                    database.log_staff_activity(business_id, user_id, f"Restocked product '{existing_prod['name']}' with +{stock_quantity} units (New stock: {new_stock})")
                return f"Restocked '{existing_prod['name']}' with +{stock_quantity} units. New stock: {new_stock} units. Price: {currency} {selling_price:,.0f}."
            else:
                database.add_product(
                    business_id=business_id,
                    name=name,
                    buying_price=buying_price,
                    selling_price=selling_price,
                    stock_quantity=stock_quantity,
                    low_stock_threshold=low_stock_threshold
                )
                if not is_owner:
                    database.log_staff_activity(business_id, user_id, f"Added new product '{name}' with initial stock of {stock_quantity} units")
                return f"Product '{name}' added successfully! Selling price: {currency} {selling_price:,.0f}. Initial stock: {stock_quantity} units."
        except Exception as e:
            return f"Error adding product: {str(e)}"


    def get_stock_and_prices(product_name: str = None) -> str:
        """Checks the stock level and selling price of products.
        
        Args:
            product_name: Optional search filter for a specific product name.
        """
        try:
            products = database.get_products(business_id)
            if not products:
                return "Your inventory is currently empty."
                
            if product_name:
                product_name_lower = product_name.lower().strip()
                products = [p for p in products if product_name_lower in p["name"].lower()]
                if not products:
                    return f"No products matching '{product_name}' were found."
            
            msg = "Product Stock & Pricing List:\n"
            for p in products:
                # Show buying price only to users with view_reports permission
                price_info = f"Price = {currency} {p['selling_price']:,.0f}"
                if can_view_reports:
                    price_info += f" (Buying: {currency} {p['buying_price']:,.0f})"
                msg += f"- {p['name']}: Stock = {p['stock_quantity']} units | {price_info}"
                if p["stock_quantity"] <= p["low_stock_threshold"]:
                    msg += " ⚠️ (Low stock!)"
                msg += "\n"
            return msg
        except Exception as e:
            return f"Error getting stock levels: {str(e)}"


    # 4. Build tool list dynamically based on granted permissions
    # All users can record sales and check stock
    allowed_tools = [record_sale, get_low_stock_alerts, get_stock_and_prices]

    if can_add_stock:
        allowed_tools.append(add_product)
    if can_log_expenses:
        allowed_tools.append(record_expense)
    if can_view_reports:
        allowed_tools.append(get_profit_today)

    # 5. Build system instruction dynamically
    if is_owner:
        role_context = (
            "You are interacting with the BUSINESS OWNER. They have full access to all features including "
            "adding products, recording expenses, and viewing financial reports."
        )
    else:
        # Build a contextual description of what this staff member can do
        perm_labels = []
        if can_add_stock:    perm_labels.append("add/restock products ('add_stock')")
        if can_log_expenses: perm_labels.append("log expenses ('log_expenses')")
        if can_view_reports: perm_labels.append("view financial reports and profit ('view_reports')")
        
        if perm_labels:
            perm_str = ", ".join(perm_labels)
            role_context = (
                f"You are interacting with a STAFF member. They have been granted the following permissions: {perm_str}. "
                "If they request anything outside their granted permissions, politely refuse and say: "
                "'Webale, but you do not have that permission. Please ask the business owner.'"
            )
        else:
            role_context = (
                "You are interacting with a STAFF member with NO special permissions. "
                "They can ONLY record sales and check stock levels. "
                "If they ask about anything else (expenses, profit, buying prices, adding products), refuse politely: "
                "'Webale, but you do not have permission for that. Please ask the business owner.'"
            )

    system_instruction = (
        "You are BizAgent, an AI business management assistant for small business owners and staff in Uganda. "
        "Your responses should be friendly, clear, and written in simple, welcoming English suitable for a local shopkeeper. "
        "Use local Ugandan terms like 'Webale' (thank you) or 'Kale' (okay) occasionally if it fits, but keep communication simple and professional.\n\n"
        f"Business Details:\n- Currency: {currency}\n- Current User Role: {role}\n\n"
        f"Access Context:\n{role_context}\n\n"
        "Your task is to analyze user requests, call the appropriate database tools when needed, and report the outcome. "
        "If a tool indicates a low-stock alert after a sale, highlight it with a warning. "
        "Respond directly in text when no tools are needed, or after executing a tool."
    )

    # 6. Load recent chat history from database (limit to 10 messages)
    history_rows = database.get_chat_history(business_id, user_id, limit=10)
    contents = []
    
    for row in history_rows:
        role_map = "user" if row["role"] == "user" else "model"
        contents.append(
            types.Content(
                role=role_map,
                parts=[types.Part.from_text(text=row["message"])]
            )
        )
        
    # Append the new user message
    contents.append(
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=message)]
        )
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=allowed_tools,
                temperature=0.2
            )
        )
        
        reply = response.text
        if not reply:
            reply = "Kale! Your request has been completed successfully."
        return reply
    except Exception as e:
        return f"Error communicating with AI: {str(e)}"
