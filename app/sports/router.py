from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.common.service_identity import login as identity_login, session as identity_session, logout as identity_logout, change_password as identity_change_password, list_users as identity_list_users, create_user as identity_create_user, update_access as identity_update_access, reset_password as identity_reset_password, delete_user as identity_delete_user
from .database import connect
from .database import (
    init_db, list_communities, get_community, create_community, update_community,
    delete_community, list_posts, get_post, create_post, update_post, delete_post,
    create_inquiry, list_inquiries,
)

router = APIRouter(prefix="/api/sports", tags=["Sports"])


def _bearer(request: Request):
    header=request.headers.get("Authorization", "")
    return header[7:] if header.startswith("Bearer ") else ""

def sports_user(request: Request):
    user=identity_session(connect,"sports",_bearer(request))
    if not user: raise HTTPException(401, "Sports login required")
    return user

def sports_admin(request: Request):
    user=sports_user(request)
    if user.get("role") != "admin": raise HTTPException(403, "Administrator access required")
    return user

class LoginIn(BaseModel):
    email: str
    password: str

class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)

class UserIn(BaseModel):
    email: str
    name: str = ""
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(default="user", pattern=r"^(user|manager|admin)$")

class AccessIn(BaseModel):
    role: str = Field(pattern=r"^(user|manager|admin)$")
    blocked: bool = False


class CommunityIn(BaseModel):
    key: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=80)
    icon: str = Field(default="", max_length=10)
    tag: str = Field(default="", max_length=160)
    sort_order: int = 0


class PostIn(BaseModel):
    post_type: str = Field(default="event", pattern=r"^(event|blog|community)$")
    title: str = Field(min_length=2, max_length=160)
    body: str = Field(default="", max_length=1000)
    icon: str = Field(default="", max_length=10)
    sort_order: int = 0


class InquiryIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=30)
    sport: str = Field(default="", max_length=60)
    message: str = Field(default="", max_length=1000)


@router.post("/auth/login")
def auth_login(data: LoginIn, request: Request):
    token=identity_login(connect,"sports",data.email,data.password,request)
    if not token: raise HTTPException(401,"Invalid sports credentials")
    return {"token":token,"service":"sports"}

@router.get("/auth/me")
def auth_me(user=Depends(sports_user)):
    return user

@router.post("/auth/logout")
def auth_logout(request: Request):
    identity_logout(connect,"sports",_bearer(request)); return {"status":"logged_out"}

@router.post("/auth/password")
def auth_password(data: PasswordIn,user=Depends(sports_user)):
    if not identity_change_password(connect,"sports",user["id"],data.current_password,data.new_password): raise HTTPException(400,"Current password is incorrect")
    return {"status":"updated"}

@router.get("/admin/users")
def admin_users(_:dict=Depends(sports_admin)):
    return {"items":identity_list_users(connect,"sports")}

@router.post("/admin/users")
def admin_create_user(data:UserIn,_:dict=Depends(sports_admin)):
    try: uid=identity_create_user(connect,"sports",data.email,data.name,data.password,data.role)
    except Exception as exc: raise HTTPException(400,"Unable to create account") from exc
    return {"id":uid,"status":"created"}

@router.put("/admin/users/{user_id}/access")
def admin_access(user_id:str,data:AccessIn,_:dict=Depends(sports_admin)):
    if not identity_update_access(connect,"sports",user_id,data.role,data.blocked): raise HTTPException(404,"User not found")
    return {"status":"updated"}

@router.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(user_id:str,data:PasswordIn,_:dict=Depends(sports_admin)):
    if not identity_reset_password(connect,"sports",user_id,data.new_password): raise HTTPException(404,"User not found")
    return {"status":"reset","must_change_password":True}

@router.delete("/admin/users/{user_id}")
def admin_delete_user(user_id:str,_:dict=Depends(sports_admin)):
    if not identity_delete_user(connect,"sports",user_id): raise HTTPException(400,"User not found or administrator account cannot be deleted")
    return {"status":"deleted"}

@router.get("/health")
def health():
    return {"service": "sports", "status": "ok"}


@router.get("/communities")
def communities():
    return {"items": list_communities()}


@router.post("/communities")
def add_community(data: CommunityIn, _: dict = Depends(sports_admin)):
    cid = create_community(data.model_dump())
    return {"id": cid, **get_community(cid)}


@router.put("/communities/{community_id}")
def edit_community(community_id: str, data: CommunityIn, _: dict = Depends(sports_admin)):
    if not update_community(community_id, data.model_dump()):
        raise HTTPException(404, "Community not found")
    return get_community(community_id)


@router.delete("/communities/{community_id}")
def remove_community(community_id: str, _: dict = Depends(sports_admin)):
    if not delete_community(community_id):
        raise HTTPException(404, "Community not found")
    return {"status": "deleted"}


@router.get("/posts")
def posts(post_type: str | None = None):
    return {"items": list_posts(post_type)}


@router.post("/posts")
def add_post(data: PostIn, _: dict = Depends(sports_admin)):
    pid = create_post(data.model_dump())
    return {"id": pid, **get_post(pid)}


@router.put("/posts/{post_id}")
def edit_post(post_id: str, data: PostIn, _: dict = Depends(sports_admin)):
    if not update_post(post_id, data.model_dump()):
        raise HTTPException(404, "Post not found")
    return get_post(post_id)


@router.delete("/posts/{post_id}")
def remove_post(post_id: str, _: dict = Depends(sports_admin)):
    if not delete_post(post_id):
        raise HTTPException(404, "Post not found")
    return {"status": "deleted"}


@router.post("/inquiries")
def add_inquiry(data: InquiryIn):
    iid = create_inquiry(data.model_dump())
    return {"id": iid, "status": "received"}


@router.get("/inquiries")
def get_inquiries(_: dict = Depends(sports_admin)):
    return {"items": list_inquiries()}


# Public community creation: server-side validation, duplicate prevention and lightweight throttling.
import re as _re
import sqlite3 as _sqlite3
import time as _time
from threading import Lock as _Lock
_public_create_lock = _Lock()
_public_create_recent = {}

class PublicCommunityIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    category: str = Field(default="Other", max_length=30)
    icon: str = Field(default="🌟", max_length=10)
    tag: str = Field(min_length=2, max_length=160)

@router.post("/communities/public", status_code=201)
def public_create_community(data: PublicCommunityIn, request: Request):
    name = " ".join(data.name.split())
    if not _re.fullmatch(r"[\w][\w .&'()/-]{1,79}", name, flags=_re.UNICODE):
        raise HTTPException(422, "Community name contains unsupported characters")
    if data.category not in {"Sports", "Travel", "Learning", "Wellness", "Other"}:
        raise HTTPException(422, "Invalid category")
    key = _re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if len(key) < 2:
        raise HTTPException(422, "Name must contain at least two Latin letters or digits")
    tag = " ".join(data.tag.split())
    if len(tag) < 2:
        raise HTTPException(422, "Description is required")
    # Do not trust proxy-forwarded headers for identity; this is only a basic abuse guard.
    ip = request.client.host if request.client else "unknown"
    now = _time.monotonic()
    with _public_create_lock:
        if now - _public_create_recent.get(ip, -100000) < 60:
            raise HTTPException(429, "Please wait one minute before creating another community")
        with connect() as c:
            existing = c.execute("SELECT id FROM sports_communities WHERE lower(name)=lower(?) OR key=?", (name,key)).fetchone()
        if existing:
            raise HTTPException(409, "A community with this name already exists")
        try:
            cid = create_community({"key":key,"name":name,"icon":data.icon or "🌟","tag":tag,"sort_order":100})
        except _sqlite3.IntegrityError:
            raise HTTPException(409, "A community with this name already exists")
        _public_create_recent[ip] = now
    return {"id":cid, "key":key, "name":name, "category":data.category}
