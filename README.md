# BizAgent 

### AI-powered business management for small businesses

BizAgent is an AI assistant that helps small businesses manage sales, inventory, expenses and staff through natural conversation. Instead of navigating complicated menus, users can simply tell the system what they want to do, and the assistant performs the action while keeping business records up to date.

The project was built during the Kaggle 5-Day AI Agents Intensive course with the goal of making business management simpler for non-technical users.

---

## Features

### AI Assistant
- Chat naturally with the system to manage your business.
- Record sales, restock inventory and log expenses through conversation.
- Understands follow-up messages using recent conversation history.
- Uses fuzzy product matching to recognize products even when names are typed imperfectly.
- Handles multi-step conversations by asking for missing information before completing an action.
- Uses real inventory data as context to reduce AI hallucinations.

### Inventory Management
- Product and variant management.
- Automatic stock updates after sales.
- Low-stock alerts.
- Inventory search through the AI assistant.

### Sales & Expenses
- Record sales.
- Track expenses.
- View profit and business performance.
- Business dashboard with real-time summaries.

### User Management
- Business owner and staff accounts.
- Role-based permissions.
- Staff activity logging.

###  Security
- JWT authentication.
- Password hashing.
- Permission-based access control.

---

## Tech Stack

| Component | Technology |
|-----------|------------|
| Backend | Python, FastAPI |
| Database | SQLite |
| AI | Google Gemini API (google-genai SDK) |
| Frontend | HTML, CSS, JavaScript |
| Authentication | JWT |

---

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/Tarz947/Biz-Agent.git
cd Biz-Agent
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Create a `.env` file (save it as All files and not a .txt file)

```env
GEMINI_API_KEY=your_api_key
JWT_SECRET=your_secret_key
```

### 4. Run the server

```bash
uvicorn app:app --reload
```

### 5. Open in your browser

```
http://127.0.0.1:8001
```

---

## Usage

1. Register your business.
2. Complete the onboarding process.
3. Start managing products, sales and expenses through conversation.
4. Add staff members and assign permissions.
5. View business insights from the dashboard.

---

## Project Highlights

One of the main goals of BizAgent was to make business management feel like chatting with a business assistant instead of filling in forms. The AI assistant now:

- Remembers the current conversation.
- Uses the real inventory as context.
- Searches products using fuzzy matching.
- Respects staff permissions.
- Asks follow-up questions when information is missing.
- Supports multi-step conversations with persistent task tracking.
- Resumes unfinished tasks even after refreshing the page.

---

## Current Limitations
- SQLite is used for simplicity and would be replaced with PostgreSQL for production deployment.
- Some conversational workflows are still being refined to reduce the number of AI requests required.

---

## Future Improvements

- Voice interaction.
- Image uploads
- Receipt and barcode scanning.
- Customer management.
- Sales forecasting.
- Cloud deployment.

---
## Architecture

User
   │
   ▼
Frontend (HTML/CSS/JavaScript)
   │
   ▼
FastAPI Backend
   │
   ▼
BizAgent AI Layer (Gemini)
   │
   ├── Sales Tools
   ├── Inventory Tools
   ├── Reports Tools
   ├── Expense Tools
   └── Staff Permission Checks
   │
   ▼
SQLite Database

## Author

**Taremwa Emmanuel**

Kaggle 5-Day AI Agents Intensive Capstone Project (2026)