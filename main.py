from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from supabase import create_client, Client
from anthropic import Anthropic
import httpx
import os
from dotenv import load_dotenv
from typing import Optional
from datetime import datetime

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY")

supabase: Optional[Client] = None
supabase_error: Optional[str] = None

try:
    if SUPABASE_URL and SUPABASE_SECRET_KEY:
        supabase = create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)
    else:
        supabase_error = "SUPABASE_URL ou SUPABASE_SECRET_KEY ausentes"
except Exception as e:
    supabase_error = str(e)

app = FastAPI(title="HeyCommerce OS API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def root():
    return {"status": "ok", "app": "HeyCommerce OS", "version": "1.0.0"}

@app.get("/health")
def health():
    return {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
        "supabase_configured": bool(SUPABASE_URL and SUPABASE_SECRET_KEY),
        "supabase_ready": supabase is not None,
        "supabase_error": supabase_error,
    }
