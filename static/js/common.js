// Common Helper Script for BizAgent

const API_BASE = "";

// Authentication Helpers
function getAuthToken() {
    return localStorage.getItem("token");
}

function getUser() {
    const userStr = localStorage.getItem("user");
    return userStr ? JSON.parse(userStr) : null;
}

function isLoggedIn() {
    return getAuthToken() !== null;
}

function checkAuthAndRedirect() {
    const currentPath = window.location.pathname;
    
    // Pages that do not require auth
    if (currentPath === "/login" || currentPath === "/" || currentPath.endsWith("login.html")) {
        if (isLoggedIn()) {
            redirectBasedOnRole();
        }
        return;
    }
    
    if (!isLoggedIn()) {
        localStorage.clear();
        window.location.href = "/login";
        return;
    }
    
    // Route restriction based on role
    const user = getUser();
    if (user) {
        if (user.role === "staff") {
            const allowedPages = ["/staff-dashboard", "staff-dashboard.html"];
            const isAllowed = allowedPages.some(page => currentPath.endsWith(page));
            if (!isAllowed) {
                window.location.href = "/staff-dashboard";
            }
        } else if (user.role === "owner") {
            // Owner is restricted if onboarding is pending
            const isPendingOnboarding = localStorage.getItem("pending_onboarding") === "true";
            if (isPendingOnboarding && !currentPath.endsWith("onboarding") && !currentPath.endsWith("onboarding.html")) {
                window.location.href = "/onboarding";
            } else if (!isPendingOnboarding && currentPath.endsWith("onboarding")) {
                window.location.href = "/dashboard";
            }
        }
    }
}

function redirectBasedOnRole() {
    const user = getUser();
    if (!user) return;
    
    if (user.role === "owner") {
        if (localStorage.getItem("pending_onboarding") === "true") {
            window.location.href = "/onboarding";
        } else {
            window.location.href = "/dashboard";
        }
    } else if (user.role === "staff") {
        window.location.href = "/staff-dashboard";
    }
}

function logout() {
    localStorage.clear();
    window.location.href = "/login";
}

// Wrapper for Fetch API with authorization header and error handling
async function apiFetch(url, options = {}) {
    const token = getAuthToken();
    
    // Set headers
    if (!options.headers) {
        options.headers = {};
    }
    
    if (token) {
        options.headers["Authorization"] = `Bearer ${token}`;
    }
    
    if (!(options.body instanceof FormData) && typeof options.body === "object") {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(options.body);
    }
    
    try {
        const response = await fetch(url, options);
        
        if (response.status === 401) {
            // Unauthorized, token might be expired or invalid
            showToast("Session expired. Logging out...", "error");
            setTimeout(logout, 1500);
            return null;
        }
        
        if (!response.ok) {
            const errData = await response.json().catch(() => ({ detail: "An error occurred" }));
            throw new Error(errData.detail || "Request failed");
        }
        
        return await response.json();
    } catch (error) {
        showToast(error.message, "error");
        throw error;
    }
}

// Toast System
function showToast(message, type = "success") {
    let container = document.getElementById("toast-container");
    if (!container) {
        container = document.createElement("div");
        container.id = "toast-container";
        container.className = "toast-container";
        document.body.appendChild(container);
    }
    
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    
    let icon = "✓";
    if (type === "error") {
        icon = "✕";
    } else if (type === "warning") {
        icon = "⚠️";
    }
    
    toast.innerHTML = `<span>${icon}</span> ${message}`;
    container.appendChild(toast);
    
    // Remove after 4 seconds
    setTimeout(() => {
        toast.style.animation = "slideIn 0.3s cubic-bezier(0.16, 1, 0.3, 1) reverse forwards";
        setTimeout(() => {
            toast.remove();
        }, 300);
    }, 4000);
}

// Sidebar Renderer
function renderSidebar(activePage) {
    const sidebarEl = document.getElementById("sidebar-placeholder");
    if (!sidebarEl) return;
    
    const user = getUser();
    if (!user) return;
    
    let linksHTML = "";
    
    if (user.role === "owner") {
        linksHTML = `
            <a href="/dashboard" class="nav-item ${activePage === 'dashboard' ? 'active' : ''}">
                <span class="nav-item-icon">📊</span> Dashboard
            </a>
            <a href="/products" class="nav-item ${activePage === 'products' ? 'active' : ''}">
                <span class="nav-item-icon">📦</span> Products
            </a>
            <a href="/sales" class="nav-item ${activePage === 'sales' ? 'active' : ''}">
                <span class="nav-item-icon">💰</span> Sales History
            </a>
            <a href="/expenses" class="nav-item ${activePage === 'expenses' ? 'active' : ''}">
                <span class="nav-item-icon">💸</span> Expenses Log
            </a>
            <a href="/staff" class="nav-item ${activePage === 'staff' ? 'active' : ''}">
                <span class="nav-item-icon">👥</span> Staff Members
            </a>
        `;
    } else if (user.role === "staff") {
        linksHTML = `
            <a href="/staff-dashboard" class="nav-item ${activePage === 'staff-dashboard' ? 'active' : ''}">
                <span class="nav-item-icon">🛒</span> Staff Panel
            </a>
        `;
    }
    
    sidebarEl.innerHTML = `
        <div class="logo">
            Biz<span>Agent</span>
        </div>
        <nav class="nav-links">
            ${linksHTML}
        </nav>
        <div class="user-badge">
            <div class="name">${user.name || user.username}</div>
            <div class="role">${user.role}</div>
            <button onclick="logout()" class="logout-btn">Log Out</button>
        </div>
    `;
}

// AI Agent Floating Chat widget loader (Optional, if page needs it)
function initAIChat(chatMessagesId, chatInputId, sendBtnId) {
    const msgsContainer = document.getElementById(chatMessagesId);
    const inputField = document.getElementById(chatInputId);
    const sendBtn = document.getElementById(sendBtnId);
    
    if (!msgsContainer || !inputField || !sendBtn) return;
    
    async function sendMessage() {
        const text = inputField.value.trim();
        if (!text) return;
        
        // Append user bubble
        appendBubble(text, "user");
        inputField.value = "";
        
        // Append model thinking bubble
        const thinkingId = appendBubble("Thinking...", "model thinking");
        
        try {
            const data = await apiFetch("/api/chat", {
                method: "POST",
                body: { message: text }
            });
            
            // Remove thinking bubble
            document.getElementById(thinkingId).remove();
            
            if (data && data.reply) {
                appendBubble(data.reply, "model");
                // Trigger dashboard update if chatbot makes transaction
                if (typeof loadDashboardData === "function") {
                    loadDashboardData();
                } else if (typeof loadStaffDashboardData === "function") {
                    loadStaffDashboardData();
                }
            }
        } catch (error) {
            document.getElementById(thinkingId).remove();
            appendBubble("Sorry, I couldn't complete the request. Please try again.", "model");
        }
    }
    
    function appendBubble(text, role) {
        const bubble = document.createElement("div");
        const id = "msg-" + Date.now() + Math.random().toString(36).substr(2, 5);
        bubble.id = id;
        bubble.className = `msg-bubble ${role}`;
        
        // Formatting newlines
        bubble.innerHTML = text.replace(/\n/g, "<br>");
        msgsContainer.appendChild(bubble);
        msgsContainer.scrollTop = msgsContainer.scrollHeight;
        return id;
    }
    
    sendBtn.addEventListener("click", sendMessage);
    inputField.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            sendMessage();
        }
    });
}

// Automatic session check on load
document.addEventListener("DOMContentLoaded", checkAuthAndRedirect);
