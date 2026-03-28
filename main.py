"""
HeyCommerce OS — Backend FastAPI
Servidor central que protege as chaves de API e serve dados ao frontend.
"""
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

# ── Configuração ───────────────────────────────────────────────
SUPABASE_URL        = os.getenv("SUPABASE_URL")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY")   # chave secreta (service_role)

# Inicializa o cliente Supabase (se as variáveis estiverem configuradas)
# O servidor sobe normalmente mesmo sem elas — os endpoints retornam erro 503
supabase: Client | None = None
if SUPABASE_URL and SUPABASE_SECRET_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)

def get_db() -> Client:
    """Retorna o cliente Supabase ou lança erro se não configurado."""
    if not supabase:
        raise HTTPException(
            status_code=503,
            detail="Banco de dados não configurado. Adicione SUPABASE_URL e SUPABASE_SECRET_KEY nas variáveis de ambiente."
        )
    return supabase

# ── App ────────────────────────────────────────────────────────
app = FastAPI(title="HeyCommerce OS API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # em produção trocar pelo domínio do frontend
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Autenticação via token Supabase ────────────────────────────
async def get_current_user(authorization: str = Header(None)):
    """
    O frontend faz login pelo Supabase (JS SDK) e recebe um JWT.
    Cada request envia esse JWT no header Authorization: Bearer <token>.
    Aqui verificamos se é válido.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Token não fornecido")
    token = authorization.split(" ")[1]
    try:
        result = get_db().auth.get_user(token)
        return result.user
    except Exception:
        raise HTTPException(status_code=401, detail="Token inválido ou expirado")


# ── Health check ───────────────────────────────────────────────
@app.get("/")
def root():
    return {"status": "ok", "app": "HeyCommerce OS", "version": "1.0.0"}

@app.get("/health")
def health():
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}


# ══════════════════════════════════════════════════════════════
# CONFIGURAÇÕES DO USUÁRIO
# Guarda windsor_key e anthropic_key no banco (não mais no browser)
# ══════════════════════════════════════════════════════════════
@app.get("/settings")
async def get_settings(user=Depends(get_current_user)):
    result = get_db().table("user_settings").select("*").eq("user_id", str(user.id)).execute()
    if result.data:
        # Nunca retorna as chaves completas — só confirma se existem
        s = result.data[0]
        return {
            "name": s.get("name", ""),
            "has_windsor_key": bool(s.get("windsor_key")),
            "has_anthropic_key": bool(s.get("anthropic_key")),
        }
    return {"name": "", "has_windsor_key": False, "has_anthropic_key": False}


@app.put("/settings")
async def update_settings(body: dict, user=Depends(get_current_user)):
    """Salva/atualiza configurações. Aceita: name, windsor_key, anthropic_key"""
    existing = get_db().table("user_settings").select("id").eq("user_id", str(user.id)).execute()
    data = {k: v for k, v in body.items() if k in ("name", "windsor_key", "anthropic_key")}

    if existing.data:
        get_db().table("user_settings").update(data).eq("user_id", str(user.id)).execute()
    else:
        get_db().table("user_settings").insert({**data, "user_id": str(user.id)}).execute()

    return {"ok": True}


# ══════════════════════════════════════════════════════════════
# CLIENTES
# ══════════════════════════════════════════════════════════════
@app.get("/clients")
async def list_clients(user=Depends(get_current_user)):
    result = (
        get_db().table("clients")
        .select("*, client_accounts(*)")
        .eq("user_id", str(user.id))
        .order("created_at")
        .execute()
    )
    return result.data


@app.post("/clients")
async def create_client(body: dict, user=Depends(get_current_user)):
    accounts = body.pop("accounts", {})  # {facebook: [...], google_ads: [...]}
    data = {**body, "user_id": str(user.id)}
    client_result = get_db().table("clients").insert(data).execute()
    client = client_result.data[0]

    # Salva contas Meta
    for acc_id in accounts.get("facebook", []):
        get_db().table("client_accounts").insert({
            "client_id": client["id"], "platform": "facebook", "account_id": str(acc_id)
        }).execute()

    # Salva contas Google
    for acc_id in accounts.get("google_ads", []):
        get_db().table("client_accounts").insert({
            "client_id": client["id"], "platform": "google_ads", "account_id": str(acc_id)
        }).execute()

    return client


@app.put("/clients/{client_id}")
async def update_client(client_id: str, body: dict, user=Depends(get_current_user)):
    accounts = body.pop("accounts", None)
    result = (
        get_db().table("clients")
        .update(body)
        .eq("id", client_id)
        .eq("user_id", str(user.id))
        .execute()
    )
    if accounts:
        # Recria as contas
        get_db().table("client_accounts").delete().eq("client_id", client_id).execute()
        for acc_id in accounts.get("facebook", []):
            get_db().table("client_accounts").insert({
                "client_id": client_id, "platform": "facebook", "account_id": str(acc_id)
            }).execute()
        for acc_id in accounts.get("google_ads", []):
            get_db().table("client_accounts").insert({
                "client_id": client_id, "platform": "google_ads", "account_id": str(acc_id)
            }).execute()

    return result.data[0] if result.data else {"ok": True}


@app.delete("/clients/{client_id}")
async def delete_client(client_id: str, user=Depends(get_current_user)):
    get_db().table("clients").delete().eq("id", client_id).eq("user_id", str(user.id)).execute()
    return {"ok": True}


# ══════════════════════════════════════════════════════════════
# DADOS DE CAMPANHAS (Windsor → Banco → Frontend)
# ══════════════════════════════════════════════════════════════
def _get_windsor_key(user_id: str) -> str:
    result = get_db().table("user_settings").select("windsor_key").eq("user_id", user_id).execute()
    if not result.data or not result.data[0].get("windsor_key"):
        raise HTTPException(status_code=400, detail="Windsor API key não configurada. Vá em Configurações.")
    return result.data[0]["windsor_key"]


def _get_client_accounts(client_id: str, platform: str) -> list[str]:
    result = (
        get_db().table("client_accounts")
        .select("account_id")
        .eq("client_id", client_id)
        .eq("platform", platform)
        .execute()
    )
    return [a["account_id"] for a in result.data]


@app.get("/data/{client_id}")
async def get_data(
    client_id: str,
    date_from: str,
    date_to: str,
    platform: str = "facebook",
    force_refresh: bool = False,
    user=Depends(get_current_user),
):
    """
    Retorna dados de campanhas para o período.
    1º tenta o banco (rápido, sem custo de API)
    2º se não existir ou force_refresh=true, busca no Windsor e salva
    """
    if not force_refresh:
        cached = (
            get_db().table("campaign_snapshots")
            .select("*")
            .eq("client_id", client_id)
            .eq("platform", platform)
            .gte("snapshot_date", date_from)
            .lte("snapshot_date", date_to)
            .execute()
        )
        if cached.data:
            return {"source": "cache", "rows": len(cached.data), "data": cached.data}

    # Busca no Windsor
    windsor_key = _get_windsor_key(str(user.id))
    accounts = _get_client_accounts(client_id, platform)
    if not accounts:
        return {"source": "windsor", "rows": 0, "data": []}

    if platform == "facebook":
        fields = "date,account_id,campaign_name,adset_name,ad_name,spend,impressions,clicks,ctr,cpm,cpc,frequency,reach,actions_purchase,action_values_purchase,actions_add_to_cart,actions_initiate_checkout,actions_lead"
    else:
        fields = "date,account_id,customer_id,campaign,ad_group_name,ad_name,spend,impressions,clicks,ctr,cpc,conversions,cost_per_conversion"

    url = (
        f"https://connectors.windsor.ai/{platform}"
        f"?api_key={windsor_key}"
        f"&date_from={date_from}&date_to={date_to}"
        f"&fields={fields}"
        f"&accounts={','.join(accounts)}"
    )

    async with httpx.AsyncClient(timeout=60) as http:
        resp = await http.get(url)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Windsor retornou erro {resp.status_code}")
        raw = resp.json()

    rows = raw.get("result") or raw.get("data") or (raw if isinstance(raw, list) else [])

    snapshots = []
    for r in rows:
        snapshots.append({
            "client_id": client_id,
            "platform": platform,
            "snapshot_date": r.get("date"),
            "account_id": str(r.get("account_id") or r.get("customer_id") or ""),
            "campaign_name": r.get("campaign_name") or r.get("campaign") or "",
            "adset_name": r.get("adset_name") or r.get("ad_group_name") or "",
            "ad_name": r.get("ad_name") or "",
            "spend": float(r.get("spend") or 0),
            "impressions": int(r.get("impressions") or 0),
            "clicks": int(r.get("clicks") or 0),
            "ctr": float(r.get("ctr") or 0),
            "cpm": float(r.get("cpm") or 0),
            "cpc": float(r.get("cpc") or 0),
            "frequency": float(r.get("frequency") or 0),
            "reach": int(r.get("reach") or 0),
            "purchases": float(r.get("actions_purchase") or r.get("conversions") or 0),
            "purchase_value": float(r.get("action_values_purchase") or 0),
            "add_to_cart": int(r.get("actions_add_to_cart") or 0),
            "initiate_checkout": int(r.get("actions_initiate_checkout") or 0),
            "lead": int(r.get("actions_lead") or 0),
        })

    if snapshots:
        get_db().table("campaign_snapshots").upsert(
            snapshots,
            on_conflict="client_id,platform,snapshot_date,account_id,campaign_name,adset_name,ad_name"
        ).execute()

    return {"source": "windsor", "rows": len(snapshots), "data": snapshots}


# ══════════════════════════════════════════════════════════════
# ANÁLISES — Cérebro Gestor
# ══════════════════════════════════════════════════════════════
@app.post("/analyses/{client_id}")
async def create_analysis(client_id: str, body: dict, user=Depends(get_current_user)):
    """
    Chama Claude com o prompt do Cérebro Gestor e salva a análise no banco.
    O frontend monta o prompt com os dados e envia aqui.
    """
    settings = get_db().table("user_settings").select("anthropic_key").eq("user_id", str(user.id)).execute()
    anthropic_key = settings.data[0].get("anthropic_key") if settings.data else None

    if not anthropic_key:
        raise HTTPException(status_code=400, detail="Claude API key não configurada. Vá em Configurações.")

    claude = Anthropic(api_key=anthropic_key)
    prompt = body.get("prompt", "")
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt não fornecido")

    message = claude.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    content = message.content[0].text

    saved = get_db().table("analyses").insert({
        "client_id": client_id,
        "analysis_type": body.get("type", "cerebro"),
        "date_from": body.get("date_from"),
        "date_to": body.get("date_to"),
        "content": content,
        "model": "claude-sonnet-4-6",
        "triggered_by": body.get("triggered_by", "manual"),
    }).execute()

    return {"id": saved.data[0]["id"], "analysis": content}


@app.get("/analyses/{client_id}")
async def list_analyses(client_id: str, limit: int = 20, user=Depends(get_current_user)):
    """Lista histórico de análises (sem o conteúdo completo — só resumo)."""
    result = (
        get_db().table("analyses")
        .select("id,analysis_type,date_from,date_to,created_at,triggered_by,model")
        .eq("client_id", client_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return result.data


@app.post("/invite-user")
async def invite_user(body: dict, user=Depends(get_current_user)):
    """
    Admin convida um novo usuário viewer via e-mail.
    Supabase envia o e-mail com link de definição de senha.
    O usuário convidado recebe role='viewer' nos metadados.
    """
    email = body.get("email", "").strip()
    name  = body.get("name", email)
    role  = body.get("role", "viewer")

    if not email:
        raise HTTPException(status_code=400, detail="E-mail é obrigatório")

    try:
        # Usa a Admin API do Supabase (requer service_role key)
        result = get_db().auth.admin.invite_user_by_email(
            email,
            options={
                "data": {
                    "name": name,
                    "role": role,
                    "invited_by": str(user.id),
                }
            }
        )
        return {"ok": True, "user_id": str(result.user.id)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Erro ao convidar usuário: {str(e)}")


@app.get("/analyses/{client_id}/{analysis_id}")
async def get_analysis(client_id: str, analysis_id: str, user=Depends(get_current_user)):
    """Retorna análise completa pelo ID."""
    result = (
        get_db().table("analyses")
        .select("*")
        .eq("id", analysis_id)
        .eq("client_id", client_id)
        .execute()
    )
    if not result.data:
        raise HTTPException(status_code=404, detail="Análise não encontrada")
    return result.data[0]
