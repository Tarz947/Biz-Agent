import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional, List
import jwt
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, status, Header, Query
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# Load environment variables from .env file
load_dotenv()

import database
import agent

# Configuration
JWT_SECRET = os.environ.get("JWT_SECRET", "bizagent-uganda-secure-jwt-key-2026")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_HOURS = 24

@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    os.makedirs("static", exist_ok=True)
    os.makedirs("static/css", exist_ok=True)
    os.makedirs("static/js", exist_ok=True)
    yield

app = FastAPI(title="BizAgent API", description="AI-powered Business Management System for Uganda", lifespan=lifespan)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)



# Pydantic Schemas
class RegisterSchema(BaseModel):
    business_name: str = Field(..., min_length=2)
    owner_name: str = Field(..., min_length=2)
    username: str = Field(..., min_length=3)
    password: str = Field(..., min_length=4)

class LoginSchema(BaseModel):
    username: str
    password: str

class OnboardingSchema(BaseModel):
    business_name: str
    owner_name: str
    business_type: str
    currency: Optional[str] = "UGX"

class ProductCreateSchema(BaseModel):
    name: str
    variant: Optional[str] = None
    buying_price: float
    selling_price: float
    stock_quantity: int
    low_stock_threshold: int = Field(5, ge=1)
    category: Optional[str] = None
    description: Optional[str] = None

class ProductEditSchema(BaseModel):
    name: str
    buying_price: float
    selling_price: float
    low_stock_threshold: int = Field(5, ge=1)
    category: Optional[str] = None
    description: Optional[str] = None
    stock_quantity: Optional[int] = None  # Only used if product has no variants

class VariantCreateSchema(BaseModel):
    variant_name: str
    stock_quantity: int
    buying_price: Optional[float] = None   # Inherits parent price if omitted
    selling_price: Optional[float] = None  # Inherits parent price if omitted

class VariantEditSchema(BaseModel):
    variant_name: str
    stock_quantity: int
    buying_price: Optional[float] = None
    selling_price: Optional[float] = None

class SaleCreateSchema(BaseModel):
    product_id: int
    quantity: int
    actual_price: Optional[float] = None  # If null, backend uses product selling price

class ExpenseCreateSchema(BaseModel):
    description: str
    amount: float
    category: str

class StaffCreateSchema(BaseModel):
    name: str
    username: str
    password: str

class StaffPermissionsSchema(BaseModel):
    permissions: List[str]

class ChatSchema(BaseModel):
    message: str

# Helper Functions
def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)
    return encoded_jwt

def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication token"
        )
    
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id: int = payload.get("id")
        business_id: int = payload.get("business_id")
        role: str = payload.get("role")
        username: str = payload.get("username")
        
        if not user_id or not business_id or not role:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token is missing required claims"
            )
            
        return {
            "id": user_id,
            "business_id": business_id,
            "role": role,
            "username": username
        }
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is expired or invalid"
        )

# API Endpoints

# 1. Auth Register
@app.post("/api/auth/register")
def api_register(data: RegisterSchema):
    try:
        user_info = database.register_owner(
            business_name=data.business_name,
            owner_name=data.owner_name,
            username=data.username,
            password_raw=data.password
        )
        token = create_access_token(user_info)
        return {
            "token": token,
            "role": user_info["role"],
            "username": user_info["username"],
            "business_id": user_info["business_id"]
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

# 2. Auth Login
@app.post("/api/auth/login")
def api_login(data: LoginSchema):
    user_info = database.authenticate_user(data.username, data.password)
    if not user_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password"
        )
    
    biz = database.get_business(user_info["business_id"])
    pending = (biz["type"] == "Pending") if biz else False
    
    token = create_access_token(user_info)
    return {
        "token": token,
        "role": user_info["role"],
        "username": user_info["username"],
        "name": user_info["name"],
        "business_id": user_info["business_id"],
        "pending_onboarding": pending,
	"permissions": database.get_user_permissions(user_info["id"]) if user_info["role"] == "staff" else []
    }

# 3. Onboarding Setup
@app.post("/api/onboarding")
def api_onboarding(data: OnboardingSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only business owners can complete onboarding"
        )
        
    try:
        database.complete_onboarding(
            business_id=current_user["business_id"],
            owner_id=current_user["id"],
            business_name=data.business_name,
            owner_name=data.owner_name,
            business_type=data.business_type,
            currency=data.currency
        )
        return {"status": "success", "message": "Onboarding completed"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

# 4. Dashboard Stats
@app.get("/api/dashboard")
def api_dashboard(current_user: dict = Depends(get_current_user)):
    is_staff = current_user["role"] == "staff"
    if is_staff and database.has_permission(current_user["id"], "view_reports"):
        is_staff = False
    try:
        data = database.get_dashboard_data(
            business_id=current_user["business_id"],
            user_id=current_user["id"],
            is_staff=is_staff
        )
        return data
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

# 5. Products List (grouped)
@app.get("/api/products")
def api_get_products(current_user: dict = Depends(get_current_user)):
    products = database.get_products_grouped(current_user["business_id"])
    
    # Security filter: strip buying price for staff without view_reports permission
    if current_user["role"] == "staff" and not database.has_permission(current_user["id"], "view_reports"):
        for p in products:
            p.pop("buying_price", None)
            for v in p.get("variants", []):
                v.pop("buying_price", None)
            
    return products

# 6. Add Product
@app.post("/api/products")
def api_add_product(data: ProductCreateSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "add_stock"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You do not have permission to manage products"
        )
    try:
        # Check if product already exists to handle restocking
        existing_products = database.get_products(current_user["business_id"])
        existing_prod = None
        for ep in existing_products:
            if ep["name"].lower().strip() == data.name.lower().strip():
                existing_prod = ep
                break
        
        if existing_prod:
            new_stock = existing_prod["stock_quantity"] + data.stock_quantity
            database.update_product(
                business_id=current_user["business_id"],
                product_id=existing_prod["id"],
                name=existing_prod["name"],
                variant=data.variant,
                buying_price=data.buying_price,
                selling_price=data.selling_price,
                stock_quantity=new_stock,
                low_stock_threshold=data.low_stock_threshold
            )
            if current_user["role"] == "staff":
                database.log_staff_activity(current_user["business_id"], current_user["id"], f"Restocked product '{existing_prod['name']}' with +{data.stock_quantity} units (New stock: {new_stock})")
            return existing_prod
        else:
            prod = database.add_product(
                business_id=current_user["business_id"],
                name=data.name,
                variant=data.variant,
                buying_price=data.buying_price,
                selling_price=data.selling_price,
                stock_quantity=data.stock_quantity,
                low_stock_threshold=data.low_stock_threshold
            )
            if current_user["role"] == "staff":
                database.log_staff_activity(current_user["business_id"], current_user["id"], f"Added new product '{data.name}' with initial stock of {data.stock_quantity}")
            return prod
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 7. Edit Product (parent-level fields only)
@app.put("/api/products/{product_id}")
def api_update_product(product_id: int, data: ProductEditSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "add_stock"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    prod = database.get_product(current_user["business_id"], product_id)
    if not prod:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    try:
        # Only update stock if product has no variants
        stock = data.stock_quantity if data.stock_quantity is not None else prod["stock_quantity"]
        database.update_product(
            business_id=current_user["business_id"],
            product_id=product_id,
            name=data.name,
            variant=prod.get("variant"),
            buying_price=data.buying_price,
            selling_price=data.selling_price,
            stock_quantity=stock,
            low_stock_threshold=data.low_stock_threshold,
            category=data.category,
            description=data.description
        )
        if current_user["role"] == "staff":
            database.log_staff_activity(current_user["business_id"], current_user["id"], f"Updated product '{data.name}'")
        return {"status": "success", "message": "Product updated"}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 7b. Add Variant to a Product
@app.post("/api/products/{product_id}/variants")
def api_add_variant(product_id: int, data: VariantCreateSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "add_stock"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    try:
        variant = database.add_variant(
            business_id=current_user["business_id"],
            parent_id=product_id,
            variant_name=data.variant_name,
            stock_quantity=data.stock_quantity,
            buying_price=data.buying_price,
            selling_price=data.selling_price
        )
        if current_user["role"] == "staff":
            database.log_staff_activity(current_user["business_id"], current_user["id"], f"Added variant '{data.variant_name}' with stock {data.stock_quantity}")
        return variant
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 7c. Edit a Variant
@app.put("/api/products/variants/{variant_id}")
def api_update_variant(variant_id: int, data: VariantEditSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "add_stock"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")
    try:
        database.update_variant(
            business_id=current_user["business_id"],
            variant_id=variant_id,
            variant_name=data.variant_name,
            stock_quantity=data.stock_quantity,
            buying_price=data.buying_price,
            selling_price=data.selling_price
        )
        if current_user["role"] == "staff":
            database.log_staff_activity(current_user["business_id"], current_user["id"], f"Updated variant stock to {data.stock_quantity}")
        return {"status": "success", "message": "Variant updated"}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 8. Delete Product
@app.delete("/api/products/{product_id}")
def api_delete_product(product_id: int, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners can delete products"
        )
    # Check if exists
    prod = database.get_product(current_user["business_id"], product_id)
    if not prod:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
        
    database.delete_product(current_user["business_id"], product_id)
    return {"status": "success", "message": "Product deleted"}

# 8b. Merge duplicate products
@app.post("/api/products/merge-duplicates")
def api_merge_duplicates(current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owners can merge duplicate products"
        )
    try:
        merged = database.merge_duplicate_products(current_user["business_id"])
        return {"status": "success", "merged": merged, "count": len(merged)}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 9. Sales list with filters
@app.get("/api/sales")
def api_get_sales(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    product_name: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user)
):
    # Staff can only see their own sales recorded today unless they have view_reports
    recorded_by = None
    if current_user["role"] == "staff":
        if not database.has_permission(current_user["id"], "view_reports"):
            recorded_by = current_user["id"]
            # Force filters to be today
            today = datetime.now().strftime("%Y-%m-%d")
            start_date = today
            end_date = today
        
    sales = database.get_sales(
        business_id=current_user["business_id"],
        start_date=start_date,
        end_date=end_date,
        product_name=product_name,
        recorded_by=recorded_by
    )
    return sales

# 10. Record new sale
@app.post("/api/sales")
def api_post_sale(data: SaleCreateSchema, current_user: dict = Depends(get_current_user)):
    # Retrieve product info for default price
    prod = database.get_product(current_user["business_id"], data.product_id)
    if not prod:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
        
    price_per_unit = data.actual_price if data.actual_price is not None else prod["selling_price"]
    total_actual_price = price_per_unit * data.quantity
    
    try:
        sale_result = database.record_sale(
            business_id=current_user["business_id"],
            product_id=data.product_id,
            quantity=data.quantity,
            actual_price=total_actual_price,
            recorded_by=current_user["id"]
        )
        return sale_result
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 11. Expenses History
@app.get("/api/expenses")
def api_get_expenses(category: Optional[str] = Query(None), current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "view_reports"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: View reports permission required"
        )
    return database.get_expenses(current_user["business_id"], category)

# 12. Log new expense
@app.post("/api/expenses")
def api_post_expense(data: ExpenseCreateSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner" and not database.has_permission(current_user["id"], "log_expenses"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Log expenses permission required"
        )
    try:
        exp = database.log_expense(
            business_id=current_user["business_id"],
            description=data.description,
            amount=data.amount,
            category=data.category,
            recorded_by=current_user["id"]
        )
        if current_user["role"] == "staff":
            database.log_staff_activity(current_user["business_id"], current_user["id"], f"Logged expense of {data.amount:,.0f} for '{data.description}' under category '{data.category}'")
        return exp
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 13. List Staff
@app.get("/api/staff")
def api_get_staff(current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    return database.get_staff_members(current_user["business_id"])

# 14. Add Staff
@app.post("/api/staff")
def api_post_staff(data: StaffCreateSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    try:
        new_s = database.add_staff(
            business_id=current_user["business_id"],
            name=data.name,
            username=data.username,
            password_raw=data.password
        )
        return new_s
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 15. Delete Staff
@app.delete("/api/staff/{staff_id}")
def api_delete_staff(staff_id: int, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    try:
        database.delete_staff(current_user["business_id"], staff_id)
        return {"status": "success", "message": "Staff member removed"}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 16. Reset Staff Password
class ResetPasswordSchema(BaseModel):
    new_password: str = Field(..., min_length=4)

@app.post("/api/staff/{staff_id}/reset-password")
def api_reset_staff_password(staff_id: int, data: ResetPasswordSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    try:
        database.reset_staff_password(current_user["business_id"], staff_id, data.new_password)
        return {"status": "success", "message": "Password reset successfully"}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 16b. Get Staff Permissions
@app.get("/api/staff/{staff_id}/permissions")
def api_get_staff_permissions(staff_id: int, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    return {"permissions": database.get_user_permissions(staff_id)}

# 16c. Set Staff Permissions
@app.post("/api/staff/{staff_id}/permissions")
def api_set_staff_permissions(staff_id: int, data: StaffPermissionsSchema, current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    try:
        # Validate permissions
        valid_permissions = {"add_stock", "view_reports", "log_expenses"}
        for p in data.permissions:
            if p not in valid_permissions:
                raise HTTPException(status_code=400, detail=f"Invalid permission: {p}")
        database.set_user_permissions(staff_id, data.permissions)
        return {"status": "success", "message": "Permissions updated successfully"}
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

# 16d. Get Staff Activities
@app.get("/api/staff/activities")
def api_get_staff_activities(current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Owner only"
        )
    return database.get_staff_activities(current_user["business_id"])

# 17. Chat with Agent
@app.post("/api/chat")
def api_chat(data: ChatSchema, current_user: dict = Depends(get_current_user)):
    # 1. Save user message to database
    print("API /api/chat endpoint reached")
    database.save_chat_message(
        business_id=current_user["business_id"],
        user_id=current_user["id"],
        role="user",
        message=data.message
    )
    
    # 2. Call the Agent
    reply = agent.run_agent_chat(
        message=data.message,
        user_id=current_user["id"],
        business_id=current_user["business_id"],
        role=current_user["role"]
    )
    
    # 3. Save assistant response to database
    database.save_chat_message(
        business_id=current_user["business_id"],
        user_id=current_user["id"],
        role="model",
        message=reply
    )
    
    return {"reply": reply}

# Front-End Routing Endpoint Redirects
@app.get("/")
def read_root():
    return FileResponse("static/login.html")

@app.get("/login")
def render_login():
    return FileResponse("static/login.html")

@app.get("/onboarding")
def render_onboarding():
    return FileResponse("static/onboarding.html")

@app.get("/dashboard")
def render_dashboard():
    return FileResponse("static/dashboard.html")

@app.get("/products")
def render_products():
    return FileResponse("static/products.html")

@app.get("/sales")
def render_sales():
    return FileResponse("static/sales.html")

@app.get("/expenses")
def render_expenses():
    return FileResponse("static/expenses.html")

@app.get("/staff")
def render_staff():
    return FileResponse("static/staff.html")

@app.get("/staff-dashboard")
def render_staff_dashboard():
    return FileResponse("static/staff-dashboard.html")

# Mount all other static files
app.mount("/static", StaticFiles(directory="static"), name="static")
