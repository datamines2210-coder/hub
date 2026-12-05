from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.common.service_identity import login as identity_login, session as identity_session, logout as identity_logout, change_password as identity_change_password, list_users as identity_list_users, create_user as identity_create_user, update_access as identity_update_access, reset_password as identity_reset_password, delete_user as identity_delete_user
from .database import connect
from .database import (
    init_db, list_packages, get_package, create_package, update_package,
    delete_package, create_inquiry, list_inquiries,
)

router = APIRouter(prefix="/api/travel", tags=["Travel"])


def _bearer(request: Request):
    header=request.headers.get("Authorization", "")
    return header[7:] if header.startswith("Bearer ") else ""

def travel_user(request: Request):
    user=identity_session(connect,"travel",_bearer(request))
    if not user: raise HTTPException(401, "Travel login required")
    return user

def travel_admin(request: Request):
    user=travel_user(request)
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


class PackageIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    category: str = Field(default="Package", max_length=60)
    description: str = Field(default="", max_length=1000)
    price_note: str = Field(default="", max_length=120)
    duration: str = Field(default="", max_length=60)
    icon: str = Field(default="", max_length=10)
    featured: bool = False
    sort_order: int = 0


class InquiryIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=30)
    package_id: str = Field(default="", max_length=60)
    message: str = Field(default="", max_length=1000)


@router.post("/auth/login")
def auth_login(data: LoginIn, request: Request):
    token=identity_login(connect,"travel",data.email,data.password,request)
    if not token: raise HTTPException(401,"Invalid travel credentials")
    return {"token":token,"service":"travel"}

@router.get("/auth/me")
def auth_me(user=Depends(travel_user)):
    return user

@router.post("/auth/logout")
def auth_logout(request: Request):
    identity_logout(connect,"travel",_bearer(request)); return {"status":"logged_out"}

@router.post("/auth/password")
def auth_password(data: PasswordIn,user=Depends(travel_user)):
    if not identity_change_password(connect,"travel",user["id"],data.current_password,data.new_password): raise HTTPException(400,"Current password is incorrect")
    return {"status":"updated"}

@router.get("/admin/users")
def admin_users(_:dict=Depends(travel_admin)):
    return {"items":identity_list_users(connect,"travel")}

@router.post("/admin/users")
def admin_create_user(data:UserIn,_:dict=Depends(travel_admin)):
    try: uid=identity_create_user(connect,"travel",data.email,data.name,data.password,data.role)
    except Exception as exc: raise HTTPException(400,"Unable to create account") from exc
    return {"id":uid,"status":"created"}

@router.put("/admin/users/{user_id}/access")
def admin_access(user_id:str,data:AccessIn,_:dict=Depends(travel_admin)):
    if not identity_update_access(connect,"travel",user_id,data.role,data.blocked): raise HTTPException(404,"User not found")
    return {"status":"updated"}

@router.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(user_id:str,data:PasswordIn,_:dict=Depends(travel_admin)):
    if not identity_reset_password(connect,"travel",user_id,data.new_password): raise HTTPException(404,"User not found")
    return {"status":"reset","must_change_password":True}

@router.delete("/admin/users/{user_id}")
def admin_delete_user(user_id:str,_:dict=Depends(travel_admin)):
    if not identity_delete_user(connect,"travel",user_id): raise HTTPException(400,"User not found or administrator account cannot be deleted")
    return {"status":"deleted"}

@router.get("/health")
def health():
    return {"service": "travel", "status": "ok"}


@router.get("/packages")
def packages():
    return {"items": list_packages()}


@router.post("/packages")
def add_package(data: PackageIn, _: dict = Depends(travel_admin)):
    pid = create_package(data.model_dump())
    return {"id": pid, **get_package(pid)}


@router.put("/packages/{package_id}")
def edit_package(package_id: str, data: PackageIn, _: dict = Depends(travel_admin)):
    if not update_package(package_id, data.model_dump()):
        raise HTTPException(404, "Package not found")
    return get_package(package_id)


@router.delete("/packages/{package_id}")
def remove_package(package_id: str, _: dict = Depends(travel_admin)):
    if not delete_package(package_id):
        raise HTTPException(404, "Package not found")
    return {"status": "deleted"}


@router.post("/inquiries")
def add_inquiry(data: InquiryIn):
    iid = create_inquiry(data.model_dump())
    return {"id": iid, "status": "received"}


@router.get("/inquiries")
def get_inquiries(_: dict = Depends(travel_admin)):
    return {"items": list_inquiries()}
