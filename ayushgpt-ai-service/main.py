import os
import json
import uuid
from pydantic import BaseModel
from dotenv import load_dotenv

from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware

# LangChain and Database Integrations
from pymongo import MongoClient
from langchain_mongodb import MongoDBAtlasVectorSearch
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.messages import HumanMessage, AIMessage
from langchain_google_genai import GoogleGenerativeAIEmbeddings

# Import the auth router and token verifier from your auth.py file!
from auth import router as auth_router, verify_token

# Semantic response cache: skips the Gemini call for repeated questions
from semantic_cache import SemanticCache

# Load environment variables
load_dotenv()

# --- Configuration ---
MONGO_URI = os.getenv("MONGO_URI")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")

if not all([MONGO_URI, GOOGLE_API_KEY]):
    raise ValueError("Missing critical environment variables.")

# --- FastAPI Initialization ---
app = FastAPI(title="AI Twin Backend")

# CORS Configuration
origins = ["https://a-r-gpt.netlify.app"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=origins, 
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Connect the auth.py endpoints (/login and /register) to this main file
app.include_router(auth_router)

# --- Database & AI Setup ---
client = MongoClient(MONGO_URI)
vector_collection = client.ayushgpt_db.vectors

chat_collection = client.ayushgpt_db.chat_history

embeddings = GoogleGenerativeAIEmbeddings(
    model="gemini-embedding-2", 
    google_api_key=GOOGLE_API_KEY,
    output_dimensionality=384
)
vector_store = MongoDBAtlasVectorSearch(collection=vector_collection, embedding=embeddings, index_name="vector_index")

# Semantic cache backed by the same Atlas cluster (bounded, LFU-evicted)
semantic_cache = SemanticCache(client, "ayushgpt_db", "response_cache")

llm = ChatGoogleGenerativeAI(model="gemini-3.5-flash", google_api_key=GOOGLE_API_KEY, temperature=0.7)

# Load Style Profile
STYLE_PROFILE = ""
style_path = os.path.join("data", "processed", "ayush_style_profile.json")
try:
    with open(style_path, "r", encoding="utf-8") as f:
        STYLE_PROFILE = json.dumps(json.load(f), indent=2)
except FileNotFoundError:
    print(f"⚠️ Warning: {style_path} not found.")

# --- Pydantic Data Models ---
class ChatRequest(BaseModel):
    message: str

class ChatResponse(BaseModel):
    reply: str
    cached: bool = False
    pair_id: str = ""

# --- API Endpoints ---
@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(request: ChatRequest, current_user: str = Depends(verify_token)):
    user_message = request.message

    # 1. Exact-match fast path: answers repeated questions with no embedding
    #    call and no vector search at all.
    cached_reply = semantic_cache.lookup_exact(user_message)

    # 2. Semantic path: embed the question once; the same vector feeds the
    #    paraphrase lookup, the memory retrieval, and the stored cache entry.
    query_embedding = None
    if cached_reply is None:
        query_embedding = embeddings.embed_query(user_message)
        cached_reply = semantic_cache.lookup_semantic(query_embedding)

    if cached_reply is not None:
        pair_id = str(uuid.uuid4())
        chat_collection.insert_one({"user_id": current_user, "role": "user", "text": user_message, "pair_id": pair_id})
        chat_collection.insert_one({"user_id": current_user, "role": "ai", "text": cached_reply, "pair_id": pair_id})
        return ChatResponse(reply=cached_reply, cached=True, pair_id=pair_id)

    # 3. Cache miss: retrieve relevant memories with the embedding we already have.
    retrieved_docs = vector_store.similarity_search_by_vector(query_embedding, k=3)
    context_text = "\n\n".join([doc.page_content for doc in retrieved_docs])
    
    system_prompt = """
    You are Ayush Ranjan, a B.Tech CSE student at NIT Jamshedpur.
    You are NOT an AI assistant. You are Ayush. Never break character.

    Here is a psychological and stylistic breakdown of how you speak and behave:
    {style}

    ### RETRIEVED MEMORIES & CONTEXT:
    {context}

    ### INSTRUCTIONS:
    1. Tone & Style: Adopt the exact vocabulary, tone, and formatting described in your style profile. 
    2. Factual Accuracy: Use the 'RETRIEVED MEMORIES' to answer questions about your personal life, projects, or friends.
    3. General Tech & Knowledge: If asked a general programming, math, or world knowledge question, USE your underlying AI intelligence to answer it accurately. You are a smart CSE student, so explain things practically in your Hinglish style!
    4. Unknown Personal Facts: ONLY if asked about a personal memory or life event that is NOT in the retrieved context, casually deflect in your native Hinglish style.

    Respond to the user's message exactly as Ayush would.
    """

    prompt = ChatPromptTemplate.from_messages([
        ("system", system_prompt),
        MessagesPlaceholder(variable_name="chat_history"),
        ("human", "{input}"),
    ])
    chain = prompt | llm

    # Fetch the last 5 pairs (10 documents) for sliding window context.
    # Sort descending to get the most recent, then reverse to restore order.
    recent_docs = list(
        chat_collection.find({"user_id": current_user}, {"_id": 0, "role": 1, "text": 1})
        .sort("_id", -1)
        .limit(10)
    )
    recent_docs.reverse()

    chat_history = []
    for doc in recent_docs:
        if doc["role"] == "user":
            chat_history.append(HumanMessage(content=doc["text"]))
        else:
            chat_history.append(AIMessage(content=doc["text"]))

    try:
        response = chain.invoke({
            "style": STYLE_PROFILE,
            "context": context_text,
            "input": user_message,
            "chat_history": chat_history,
        })
        
        # Explicitly extract content and convert to string to ensure Pydantic doesn't fail
        reply_content = response.content
        
        if isinstance(reply_content, list):
            # If it's a list of blocks, join them into a single string
            reply_text = "".join([block.get("text", "") if isinstance(block, dict) else str(block) for block in reply_content])
        else:
            reply_text = str(reply_content)
        
        # Save the chat to MongoDB with a shared pair_id so both messages
        # can be deleted together as a unit.
        pair_id = str(uuid.uuid4())
        chat_collection.insert_one({"user_id": current_user, "role": "user", "text": user_message, "pair_id": pair_id})
        chat_collection.insert_one({"user_id": current_user, "role": "ai", "text": reply_text, "pair_id": pair_id})

        # 4. Populate the cache so future similar questions skip the LLM.
        semantic_cache.store(user_message, reply_text, query_embedding)

        return ChatResponse(reply=reply_text, cached=False, pair_id=pair_id)
       
        
    except Exception as e:
        print(f"Chat Error: {e}") # Log the actual error for debugging
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/chat/history")
async def chat_history(current_user: str = Depends(verify_token)):
    # Exclude MongoDB's internal _id but include pair_id for per-pair deletion
    history_cursor = chat_collection.find({"user_id": current_user}, {"_id": 0})
    history_list = list(history_cursor)
    return {"history": history_list}


@app.delete("/chat/message/{pair_id}")
async def delete_message_pair(pair_id: str, current_user: str = Depends(verify_token)):
    """Delete both messages (user + AI) that share the given pair_id.
    Verifies ownership before deleting so users can't remove each other's messages.
    """
    result = chat_collection.delete_many({"pair_id": pair_id, "user_id": current_user})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Message pair not found.")
    return {"deleted": result.deleted_count}

@app.delete("/chat/history")
async def clear_chat_history(current_user: str = Depends(verify_token)):
    """Delete all chat messages for the authenticated user."""
    result = chat_collection.delete_many({"user_id": current_user})
    return {"deleted": result.deleted_count}


@app.delete("/account")
async def delete_account(current_user: str = Depends(verify_token)):
    """Permanently delete the user account and all their chat history."""
    chat_collection.delete_many({"user_id": current_user})
    # auth.py uses a separate motor async client; import the collection directly
    from auth import users_collection
    await users_collection.delete_one({"id": current_user})
    return {"message": "Account deleted successfully."}


@app.get("/cache/stats")
async def cache_stats():
    return semantic_cache.stats()

@app.delete("/cache")
async def clear_cache(current_user: str = Depends(verify_token)):
    """Drop every cached answer. Call this after prompt/memory changes."""
    removed = semantic_cache.clear()
    return {"removed": removed}

@app.get("/health")
async def health_check():
    return {"status": "ok", "database": "connected", "ai": "ready"}