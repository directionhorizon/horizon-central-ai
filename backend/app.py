"""HORIZON CENTRAL AI — API du cœur : sessions et capacités locales, sans faux modèle IA."""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from horizon import attachments as attachments_mod
from horizon import build_info
from horizon import channels as channels_repo
from horizon import conversation
from horizon import google_workspace
from horizon import llm as llm_adapter
from horizon import mayela_feed
from horizon import mcp_client
from horizon import native_engine
from horizon import payment_providers
from horizon import reconcile_worker
from horizon import scheduler
from horizon import sync_worker
from horizon import tool_runtime
from horizon.auth import auth_enabled
from horizon.repositories import integrations as integrations_repo
from horizon.repositories import llm as llm_repo
from horizon.repositories import operations as operations_repo
from horizon.routers import core as core_router
from horizon.routers import (
    approvals,
    agents, assistant as assistant_router, auth as auth_router, channels as channels_router,
    diagnostics, documents,
    legal,
    events as events_router, integrations, llm_models, mcp as mcp_router,
    mayela, missions, oauth as oauth_router, operations, orchestrators, payment_webhooks, payments,
    projects, skills, sync, system, telegram as telegram_router, tools,
)
from horizon.schema import run_migrations

load_dotenv()
log = logging.getLogger("horizon.app")
DB_PATH = Path(os.getenv("HORIZON_DATABASE_PATH", "./data/horizon.db")).expanduser()
ORIGINS = [x.strip() for x in os.getenv(
    "HORIZON_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",") if x.strip()]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db() -> None:
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
            content TEXT NOT NULL, created_at TEXT NOT NULL
        )""")
    # Bouches autorisées (app web, bot Telegram…) : décrites en base, jamais figées dans
    # le code — on peut en changer l'état ou l'accès sans redéployer.
    with connect() as db:
        channels_repo.ensure_table(db)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    run_migrations()
    # Alignement du catalogue sur la réalité : une main branchée (gestionnaire
    # présent) n'est plus affichée « planned » mais « ready ». Idempotent.
    with connect() as db:
        tool_runtime.sync_catalog_status(db)
        # Chaque adaptateur de paiement est inscrit au registre des connexions
        # (fiche stable, idempotente). Aucun secret n'y est écrit.
        payment_providers.sync_registry(db)
        # MAYELA reste proprietaire de ses donnees : HORIZON s'y inscrit comme
        # simple lecteur (fiche stable, idempotente, sans secret).
        mayela_feed.sync_registry(db)
        # Nettoyage idempotent : une seule fiche par fournisseur OAuth (les doublons
        # hérités sont archivés — suppression logique, rien n'est purgé).
        integrations_repo.dedupe_oauth(db)
        # Bouches autorisées : amorçage unique (les réglages en base ne sont jamais écrasés).
        channels_repo.seed(db)
    # Couche Google Workspace INTERNE : contrôle NON bloquant. Le serveur démarre
    # même si la brique Google n'est pas encore activée (mode simulation). Aucun
    # secret n'est journalisé — seulement un état lisible, une fois au démarrage.
    for avertissement in google_workspace.validate_config()["avertissements"]:
        log.warning("google-workspace : %s", avertissement)
    # Synchronisation automatique : inactif par défaut (HORIZON_SYNC_AUTO=1
    # pour l'activer). Le démarrage n'est jamais bloqué par le réseau.
    worker = asyncio.create_task(sync_worker.run_loop())
    planner = asyncio.create_task(scheduler.run_loop())
    reconciler = asyncio.create_task(reconcile_worker.run_loop())
    try:
        yield
    finally:
        for task in (worker, planner, reconciler):
            task.cancel()
        for task in (worker, planner, reconciler):
            try:
                await task
            except asyncio.CancelledError:
                pass
        # Fermeture propre des sessions MCP persistantes (navigateur, etc.) :
        # aucun processus externe ne doit survivre à l'arrêt de l'application.
        mcp_client.close_all()
        # Client HTTP partagé du LLM : connexions/TLS réutilisées → réponses plus rapides.
        await llm_adapter.close_clients()


app = FastAPI(title="HORIZON CENTRAL AI — Core API", version="0.4.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=ORIGINS, allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "X-Horizon-Token",
        "Idempotency-Key",
        "Stripe-Signature",
    ],
)

# --- Garde-fou réseau et en-têtes de sécurité ---------------------------------
# L'application a été conçue pour un poste unique : sans authentification, elle
# ne doit jamais être joignable depuis un autre hôte. Si un nom d'hôte non local
# arrive (proxy, tunnel, domaine public) et qu'aucune authentification n'est
# configurée, l'API refuse de répondre au lieu d'exposer les données.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "style-src 'self' 'unsafe-inline'",
    "script-src 'self'",
    "worker-src 'self' blob:",
    "connect-src 'self' " + " ".join(ORIGINS),
])


def _host_name(request: Request) -> str:
    """Nom d'hôte demandé, sans port ni crochets IPv6."""
    raw = request.headers.get("host", "")
    if raw.startswith("["):
        return raw[1:].split("]", 1)[0].strip().lower()
    return raw.split(":", 1)[0].strip().lower()


def _is_local_host(host: str) -> bool:
    return host in LOCAL_HOSTS or host.endswith(".localhost")


@app.middleware("http")
async def harden(request: Request, call_next):
    host = _host_name(request)
    path = request.url.path
    if (
        not _is_local_host(host)
        and not auth_enabled()
        and path.startswith("/api/")
        and path != "/api/v1/health"
    ):
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "Accès distant refusé : aucune authentification n'est configurée. "
                    "Définir HORIZON_ADMIN_TOKEN (ou l'authentification Google) avant "
                    "d'exposer l'application hors de cette machine."
                ),
                "code": "auth_required_for_remote_access",
            },
        )

    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    forwarded = request.headers.get("x-forwarded-proto", request.url.scheme)
    if forwarded.split(",", 1)[0].strip().lower() == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response

# Modules métier (monolithe modulaire) : projets, orchestrateurs, missions,
# fournisseurs LLM, journal, supervision et moteur de planification.
for module in (
    approvals,
    assistant_router,
    auth_router,
    projects,
    orchestrators,
    agents,
    tools,
    mcp_router,
    missions,
    payments,
    payment_webhooks,
    documents,
    llm_models,
    integrations,
    mayela,
    oauth_router,
    operations,
    skills,
    sync,
    system,
    telegram_router,
    channels_router,
    diagnostics,
    core_router,
    events_router,
    legal,
):
    app.include_router(module.router)


class SessionCreate(BaseModel):
    title: str = Field(default="Nouvelle session", min_length=1, max_length=160)


class AttachmentInput(BaseModel):
    """Pièce jointe d'un message : métadonnées + **texte extrait côté navigateur**.

    Le serveur ne devine rien : le texte vient du client (`File.text()`). Un
    fichier binaire arrive sans texte, et l'interface le dit alors honnêtement.
    """

    name: str = Field(min_length=1, max_length=300)
    mime: str = Field(default="", max_length=160)
    size: int = Field(default=0, ge=0)
    content: str = Field(default="", max_length=200000)
    #: Contenu binaire en base64 (data-URL acceptée). C'est le SERVEUR qui en
    #: extrait le texte : pypdf pour un PDF, OCR du modèle pour une image.
    data: str = Field(default="", max_length=12_000_000)


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=12000)
    attachments: list[AttachmentInput] = Field(default_factory=list)


@app.get("/api/v1/health")
def health():
    """État du service — inclut l'empreinte de l'interface réellement publiée.

    `build_id` change à chaque déploiement du frontend : l'interface peut ainsi
    détecter qu'une version plus récente existe et proposer un rechargement, sans
    que l'utilisateur ait à vider son cache (il n'a aucun moyen de le savoir).
    """
    return {
        "status": "ok",
        "service": "horizon-core",
        "version": app.version,
        "build_id": build_info.build_id(),
        "timestamp": now(),
    }


@app.get("/api/v1/capabilities")
def capabilities():
    with connect() as db:
        providers = llm_repo.list_providers(db)
        available = [item for item in providers if item.get("status") == "available"]
        orchestrator_count = db.execute(
            "SELECT COUNT(*) AS n FROM orchestrators WHERE status='active'"
        ).fetchone()["n"]
        project_count = db.execute(
            "SELECT COUNT(*) AS n FROM projects WHERE status<>'archived'"
        ).fetchone()["n"]
        mission_count = db.execute("SELECT COUNT(*) AS n FROM missions").fetchone()["n"]

    # État RÉEL de la couche Google Workspace Interne (aucun secret exposé) : ainsi
    # l'interface dit la vérité au lieu d'afficher un état figé dans le code.
    etat_google = google_workspace.config_status()
    if etat_google["active"]:
        detail_google = f"Mode {etat_google['mode']}"
        if etat_google["domaine"]:
            detail_google += f", domaine {etat_google['domaine']}"
        if etat_google["utilisateur_incarne"]:
            detail_google += f", incarnation {etat_google['utilisateur_incarne']}"
        detail_google += "."
    else:
        detail_google = "Non configuré (mode simulation) — docs/google-workspace-integration.md."

    if available:
        llm_status, llm_detail = "available", f"{len(available)} fournisseur(s) vérifié(s)."
        llm_verified = available[0].get("last_checked_at")
    elif providers:
        llm_status, llm_detail, llm_verified = "unverified", f"{len(providers)} fournisseur(s) non vérifié(s).", None
    else:
        llm_status, llm_detail, llm_verified = "not_configured", "Aucun fournisseur enregistré.", None

    return {
        "schema_version": "1.1", "generated_at": now(),
        "capabilities": [
            {"id": "core.sessions", "status": "available", "verified_at": now(), "detail": "Sessions SQLite locales."},
            {"id": "core.projects", "status": "available", "verified_at": now(), "detail": f"{project_count} projet(s) actif(s)."},
            {"id": "core.orchestrators", "status": "available" if orchestrator_count else "not_configured", "verified_at": now(), "detail": f"{orchestrator_count} orchestrateur(s) actif(s)."},
            {"id": "core.missions", "status": "available", "verified_at": now(), "detail": f"{mission_count} mission(s) enregistrée(s)."},
            {"id": "llm.default", "status": llm_status, "verified_at": llm_verified, "detail": llm_detail},
            {
                "id": "memory.google_drive",
                "status": "available" if etat_google["active"] else "not_configured",
                "verified_at": now() if etat_google["active"] else None,
                "detail": detail_google,
            },
            {"id": "repository.github", "status": "not_configured", "verified_at": None, "detail": "Synchronisation non raccordée."},
            {"id": "system.metrics", "status": "available", "verified_at": now(), "detail": "Sonde Windows réelle (ctypes + shutil)."},
        ]
    }


@app.post("/api/v1/sessions", status_code=201)
def create_session(payload: SessionCreate):
    sid, stamp = str(uuid.uuid4()), now()
    with connect() as db:
        db.execute("INSERT INTO sessions(id,title,created_at,updated_at) VALUES(?,?,?,?)", (sid, payload.title, stamp, stamp))
    return {"id": sid, "title": payload.title, "created_at": stamp, "updated_at": stamp}


@app.get("/api/v1/sessions")
def list_sessions(limit: int = 30):
    with connect() as db:
        rows = db.execute("SELECT id,title,created_at,updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?", (max(1, min(limit, 100)),)).fetchall()
    return {"items": [dict(row) for row in rows]}


@app.get("/api/v1/sessions/{session_id}")
def read_session(session_id: str):
    with connect() as db:
        session = db.execute("SELECT id,title,created_at,updated_at FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not session:
            raise HTTPException(404, "Session introuvable.")
        rows = db.execute(
            "SELECT id,role,content,created_at,attachments FROM messages WHERE session_id=? "
            "ORDER BY created_at,id",
            (session_id,),
        ).fetchall()
    # Les pièces jointes sont relues depuis la colonne JSON : une valeur abîmée donne une
    # liste vide — l'historique ne casse jamais à cause d'une ligne incomplète.
    messages = []
    for row in rows:
        item = dict(row)
        item["attachments"] = attachments_mod.parse(item.pop("attachments", "[]"))
        messages.append(item)
    return {**dict(session), "messages": messages}


@app.post("/api/v1/sessions/{session_id}/messages", status_code=202)
async def add_message(session_id: str, payload: MessageCreate, background: BackgroundTasks):
    """Répond via le MÊME moteur que Telegram (agent HORIZON ASSISTANT, avec outils).

    Un seul cerveau et une seule mémoire : historique et résumé durable proviennent de
    la **conversation partagée** — peu importe la plateforme, on commande le même HORIZON.

    Pièces jointes : le texte extrait côté navigateur est (1) **transmis au moteur**
    (sans quoi le modèle ne verrait que le NOM du fichier) et (2) **versé dans la
    mémoire documentaire** (`documents`), donc durable et recherchable.
    """
    stamp, mid = now(), str(uuid.uuid4())
    pieces = attachments_mod.normalize(payload.attachments)
    texte = (payload.content or "").strip()
    if not texte and not pieces:
        raise HTTPException(400, "Message vide : saisissez un texte ou joignez un fichier.")
    # Ce qui est AFFICHÉ reste ce que l'utilisateur a écrit ; ce qui est TRANSMIS au
    # moteur contient en plus le texte des fichiers joints.
    affiche = texte or attachments_mod.FALLBACK_TEXT
    with connect() as db:
        exists = db.execute("SELECT id FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Session introuvable.")
        # Historique + mémoire lus AVANT d'enregistrer le message courant (sinon doublon).
        # FIL SÉPARÉ : l'app garde SA propre discussion ; la mémoire durable (profil
        # partagé entre plateformes + résumé de ce fil) est ajoutée à part.
        history = conversation.history(db, session_id)
        memory = conversation.memory_for(db, session_id)
        provider, model = llm_repo.resolve_for_use(db)
        # Extraction du TEXTE des pièces jointes (PDF via pypdf, images via OCR) :
        # c'est ICI que le fichier devient lisible. Un échec d'extraction ne bloque
        # jamais le message — il devient un motif lisible sur la pièce jointe.
        pieces = await attachments_mod.extract_all(db, pieces)
        references = attachments_mod.store_documents(db, session_id, pieces)
        conversation.record(db, session_id, "user", affiche, references)
    # Le prompt est construit APRÈS l'extraction : il porte donc le texte réel.
    prompt = attachments_mod.enrich(texte, pieces)
    # Aucun modèle vérifié : statut honnête conservé, aucune réponse inventée.
    if provider is None or not model:
        return {
            "session_id": session_id,
            "message": {"id": mid, "role": "user", "content": affiche, "created_at": stamp, "attachments": references},
            "execution": {"status": "accepted_no_model", "provider_id": None, "model_id": None, "fallback_used": False},
            "warnings": ["Message enregistré. Aucun modèle IA vérifié n'est disponible : aucune réponse assistant n'a été générée."],
        }

    try:
        with connect() as db:
            result = await native_engine.run_assistant(
                db, prompt, history=history, memory=memory
            )
    except native_engine.NativeEngineError as error:
        with connect() as db:
            operations_repo.log(
                db, actor="local-admin", action="message.llm", target_type="session",
                target_id=session_id, result="failed", detail=str(error),
            )
        return {
            "session_id": session_id,
            "message": {"id": mid, "role": "user", "content": affiche, "created_at": stamp, "attachments": references},
            "execution": {"status": "failed", "provider_id": provider.get("id"), "model_id": model, "fallback_used": False},
            "warnings": [f"Le fournisseur a échoué : {error}"],
        }

    output = str(result.get("output") or "").strip()
    runtime = result.get("runtime") or {}
    with connect() as db:
        aid, astamp = str(uuid.uuid4()), now()
        conversation.record(db, session_id, "assistant", output)
        operations_repo.log(
            db, actor="local-admin", action="message.llm", target_type="session",
            target_id=session_id, result="success",
            detail=f"Réponse générée par {provider.get('id')} ({runtime.get('model') or model}).",
        )
    # Mémoire durable : APRÈS la réponse (aucune latence ajoutée), on condense le fil
    # et on met à jour le profil partagé (faits connus de l'app ET de Telegram).
    # On mémorise le texte AFFICHÉ (le contenu des fichiers vit déjà dans `documents`).
    background.add_task(_remember, session_id, affiche, output)
    return {
        "session_id": session_id,
        "message": {"id": aid, "role": "assistant", "content": output, "created_at": astamp},
        "execution": {
            "status": "completed",
            "provider_id": provider.get("id"),
            "model_id": runtime.get("model") or model,
            "fallback_used": False,
            "tools": runtime.get("tools") or [],
        },
        "citations": [],
        "warnings": [],
    }


async def _remember(session_id: str, user_text: str, assistant_text: str) -> None:
    """Mémoire durable, en tâche de fond : résumé du fil + profil partagé.

    Jamais bloquant : un échec de synthèse ne doit pas remonter à l'utilisateur.
    """
    try:
        with connect() as db:
            await conversation.maybe_summarize(db, session_id)
            await conversation.remember_exchange(db, user_text, assistant_text)
    except Exception:  # noqa: BLE001
        pass


@app.post("/api/v1/sessions/{session_id}/reset")
def reset_session(session_id: str):
    stamp = now()
    with connect() as db:
        exists = db.execute("SELECT id FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Session introuvable.")
        db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (stamp, session_id))
    return {"session_id": session_id, "status": "reset", "updated_at": stamp}


# --- Service de l'interface (mode application de bureau, hors ligne) ---------
# Le backend sert lui-même le build de production : un seul processus suffit,
# aucune connexion Internet n'est nécessaire pour ouvrir l'application.
DIST_DIR = Path(__file__).resolve().parent.parent / "dist"


@app.get("/api/v1/system/desktop", include_in_schema=False)
def desktop_info():
    """Informations minimales de démarrage (aucun chemin ni détail d'infrastructure)."""
    return {
        "mode": "desktop_offline_first",
        "version": app.version,
        "ui_bundled": (DIST_DIR / "index.html").exists(),
    }


if (DIST_DIR / "index.html").exists():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    if (DIST_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

    # Le shell HTML n'est jamais mis en cache : apres un rebuild, une fenetre
    # deja ouverte ne peut donc pas rester bloquee sur un ancien bundle supprime.
    # Les fichiers /assets sont hachés par Vite : leur cache est sans risque.
    NO_STORE = {
        "Cache-Control": "no-store, no-cache, must-revalidate, private",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_ui(full_path: str):
        """Sert l'interface locale et renvoie index.html pour les routes SPA."""
        if full_path.startswith("api/"):
            raise HTTPException(404, "Route API inconnue.")
        candidate = (DIST_DIR / full_path).resolve()
        try:
            candidate.relative_to(DIST_DIR.resolve())
        except ValueError:
            return FileResponse(DIST_DIR / "index.html", headers=NO_STORE)
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(DIST_DIR / "index.html", headers=NO_STORE)
