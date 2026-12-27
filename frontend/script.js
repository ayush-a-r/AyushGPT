// --- DOM ELEMENTS ---
const loginScreen = document.getElementById('login-screen');
const chatApp = document.getElementById('chat-app');
const emailInput = document.getElementById('email-input');
const passwordInput = document.getElementById('password-input');
const loginBtn = document.getElementById('login-btn');
const registerBtn = document.getElementById('register-btn');
const logoutBtn = document.getElementById('logout-btn');
const clearChatBtn = document.getElementById('clear-chat-btn');
const deleteAccountBtn = document.getElementById('delete-account-btn');

const chatBox = document.getElementById('chat-box');
const userInput = document.getElementById('user-input');
const sendBtn = document.getElementById('send-btn');

const API_BASE_URL = 'https://ayushgpt1-hjkc.onrender.com';
let jwtToken = null;

// --- INITIALIZATION ---
window.onload = () => {
    const savedToken = localStorage.getItem('ayushgpt_token');
    if (savedToken) {
        jwtToken = savedToken;
        loadChatHistory(); 
    }
};

// --- AUTHENTICATION ---
registerBtn.addEventListener('click', async () => {
    const email = emailInput.value.trim();
    const password = passwordInput.value.trim();
    if (!email || !password) return alert("Enter email and password!");

    try {
        const res = await fetch(`${API_BASE_URL}/register`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email, password })
        });
        const data = await res.json();
        alert(data.message || data.detail);
    } catch (err) {
        alert("Server connection failed.");
    }
});

loginBtn.addEventListener('click', async () => {
    const email = emailInput.value.trim();
    const password = passwordInput.value.trim();
    if (!email || !password) return alert("Enter email and password!");

    try {
        const res = await fetch(`${API_BASE_URL}/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email, password })
        });
        const data = await res.json();

        if (res.ok) {
            localStorage.setItem('ayushgpt_token', data.token);
            jwtToken = data.token;
            loadChatHistory();
        } else {
            alert(data.detail || "Login failed");
        }
    } catch (err) {
        alert("Ensure FastAPI server is running!");
    }
});

logoutBtn.addEventListener('click', () => {
    localStorage.removeItem('ayushgpt_token');
    jwtToken = null;
    chatApp.classList.add('hidden');
    loginScreen.classList.remove('hidden');
    chatBox.innerHTML = ''; 
});

// --- CLEAR CHAT ---
clearChatBtn.addEventListener('click', async () => {
    if (!confirm('Clear your entire chat history? This cannot be undone.')) return;

    try {
        const res = await fetch(`${API_BASE_URL}/chat/history`, {
            method: 'DELETE',
            headers: { 'Authorization': `Bearer ${jwtToken}` }
        });

        if (res.ok) {
            chatBox.innerHTML = '';
            chatBox.appendChild(typingIndicator);
            addMessage("Chat history cleared. Fresh start!", "ai");
        } else {
            alert("Failed to clear chat. Try again.");
        }
    } catch (err) {
        alert("Server connection failed.");
    }
});

// --- DELETE ACCOUNT ---
deleteAccountBtn.addEventListener('click', async () => {
    if (!confirm('Delete your account? This will permanently remove your account and all chat history. This cannot be undone.')) return;
    // Second confirmation since this is irreversible
    if (!confirm('Are you sure? Your account will be gone forever.')) return;

    try {
        const res = await fetch(`${API_BASE_URL}/account`, {
            method: 'DELETE',
            headers: { 'Authorization': `Bearer ${jwtToken}` }
        });

        if (res.ok) {
            localStorage.removeItem('ayushgpt_token');
            jwtToken = null;
            chatBox.innerHTML = '';
            chatApp.classList.add('hidden');
            loginScreen.classList.remove('hidden');
            alert("Your account has been deleted.");
        } else {
            alert("Failed to delete account. Try again.");
        }
    } catch (err) {
        alert("Server connection failed.");
    }
});

// --- CHAT & MEMORY LOGIC ---
const typingIndicator = document.createElement('div');
typingIndicator.className = 'message ai-message typing-indicator';
typingIndicator.innerHTML = '<div class="message-content">Ayush is typing...</div>';

function addMessage(text, sender, pairId = null) {
    const messageDiv = document.createElement('div');
    messageDiv.className = `message ${sender}-message`;
    if (pairId) messageDiv.dataset.pairId = pairId;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';
    contentDiv.innerHTML = text.replace(/\n/g, '<br>');
    messageDiv.appendChild(contentDiv);

    // Show a delete button only on AI messages (deletes the whole pair)
    if (sender === 'ai' && pairId) {
        const deleteBtn = document.createElement('button');
        deleteBtn.className = 'delete-pair-btn';
        deleteBtn.title = 'Delete this exchange';
        deleteBtn.innerHTML = '<i class="fa-solid fa-xmark"></i>';
        deleteBtn.addEventListener('click', () => deleteMessagePair(pairId));
        messageDiv.appendChild(deleteBtn);
    }

    chatBox.insertBefore(messageDiv, typingIndicator);
    chatBox.scrollTop = chatBox.scrollHeight;
}

async function deleteMessagePair(pairId) {
    try {
        const res = await fetch(`${API_BASE_URL}/chat/message/${pairId}`, {
            method: 'DELETE',
            headers: { 'Authorization': `Bearer ${jwtToken}` }
        });
        if (res.ok) {
            // Remove both bubbles that share this pair_id from the DOM
            document.querySelectorAll(`[data-pair-id="${pairId}"]`).forEach(el => el.remove());
        } else {
            alert("Failed to delete message. Try again.");
        }
    } catch (err) {
        alert("Server connection failed.");
    }
}

async function loadChatHistory() {
    // Safely grab the token directly from storage to prevent 401 errors
    const token = localStorage.getItem("ayushgpt_token") || jwtToken;

    try {
        const res = await fetch(`${API_BASE_URL}/chat/history`, {
            headers: { 
                'Authorization': `Bearer ${token}`,
                'Content-Type': 'application/json'
            }
        });
        const data = await res.json();

        if (res.ok) {
            chatBox.innerHTML = ''; 
            chatBox.appendChild(typingIndicator); 

            if (data.history && data.history.length > 0) {
                data.history.forEach(msg => {
                    const sender = (msg.role === 'user' || msg.type === 'human') ? 'user' : 'ai';
                    const content = msg.text || (msg.data ? msg.data.content : "Error loading message");
                    addMessage(content, sender, msg.pair_id || null);
                });
            } else {
                addMessage("Hi, I am Ayush's AI Twin! How can I help you?", "ai");
            }

            loginScreen.classList.add('hidden');
            chatApp.classList.remove('hidden');
        } else {
            logoutBtn.click();
        }
    } catch (err) {
        console.error("Failed to fetch history:", err);
    }
}

async function sendMessage() {
    const text = userInput.value.trim();
    if (!text) return;

    addMessage(text, 'user');
    userInput.value = '';
    typingIndicator.style.display = 'flex';
    chatBox.scrollTop = chatBox.scrollHeight;

    try {
        const response = await fetch(`${API_BASE_URL}/chat`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${jwtToken}`
            },
            body: JSON.stringify({ message: text })
        });

        const data = await response.json();
        typingIndicator.style.display = 'none';
        
        // Fixed: The backend returns 'data.reply', not 'data.status'
        if (response.ok && data.reply) {
            addMessage(data.reply, 'ai', data.pair_id || null);
        } else {
            addMessage("❌ Error: " + (data.detail || "Something went wrong"), 'ai');
        }
    } catch (error) {
        typingIndicator.style.display = 'none';
        addMessage("❌ Connection error! Is your Python server running?", 'ai');
    }
}

sendBtn.addEventListener('click', sendMessage);
userInput.addEventListener('keypress', (e) => {
    if (e.key === 'Enter') sendMessage();
});