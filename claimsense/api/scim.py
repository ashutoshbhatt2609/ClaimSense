"""SCIM 2.0 provisioning: the company directory (Entra, Okta) adds, updates and deactivates employees by itself.

Base URL: <PUBLIC_URL>/scim/v2, with SCIM_TOKEN as the bearer token (per company: TENANT_<SLUG>_SCIM_TOKEN).

    userName (or the work email)                     sign-in address
    displayName / name                               name
    enterprise extension: department, employeeNumber department, employee code
    addresses[work].locality, or our extension: city city (decides the city tier)
    our extension: grade                             grade (decides limits)
    active                                           false signs the person out everywhere and blocks sign-in

Our extension is urn:claimsense:params:scim:schemas:extension:2.0:User with `grade` and `city`. SCIM never makes
anyone an HR admin, and it cannot deactivate the last active admin. DELETE deactivates instead of erasing, so HR keeps
its records. Groups are not used.
"""
from __future__ import annotations

import hmac
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import audit
from ..db import utcnow
from ..models import AuthSession, User
from .deps import client_ip, get_db, services

CORE = "urn:ietf:params:scim:schemas:core:2.0:User"
ENTERPRISE = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User"
OURS = "urn:claimsense:params:scim:schemas:extension:2.0:User"
LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_FILTER = re.compile(r'^\s*(userName|externalId|id|emails\.value|emails\[type eq "work"\]\.value)\s+eq\s+"([^"]{0,300})"\s*$', re.I)
LIMITS = {"email": 254, "name": 120, "department": 80, "employee_code": 40, "city": 80, "grade": 16, "external_id": 200}
PATHS = {
    "active": "active", "username": "email", "externalid": "external_id", "displayname": "name", "name.formatted": "name",
    "name.givenname": "given", "name.familyname": "family",
    f"{ENTERPRISE}:department".lower(): "department", f"{ENTERPRISE}:employeenumber".lower(): "employee_code",
    f"{OURS}:grade".lower(): "grade", f"{OURS}:city".lower(): "city",
    'addresses[type eq "work"].locality': "city", "addresses.locality": "city",
}


class ScimResponse(JSONResponse):
    media_type = "application/scim+json"


def authorised(request: Request) -> None:
    svc = services(request)
    token = svc.settings.scim_token
    if not token:
        raise HTTPException(404, "SCIM provisioning is not set up")
    sent = request.headers.get("authorization", "")
    if not hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
        if not svc.limiter.allow(f"scim-bad:{client_ip(request)}", 30, 300):
            raise HTTPException(429, "Too many attempts")
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/scim/v2", tags=["scim"], dependencies=[Depends(authorised)], default_response_class=ScimResponse,
                   include_in_schema=False)


def _out(u: User, request: Request) -> dict:
    iso = lambda d: d.isoformat() + "Z"   # noqa: E731
    out = {"schemas": [CORE, ENTERPRISE, OURS], "id": str(u.id), "userName": u.email, "displayName": u.name,
           "name": {"formatted": u.name}, "active": u.is_active,
           "emails": [{"value": u.email, "type": "work", "primary": True}],
           ENTERPRISE: {"department": u.department, "employeeNumber": u.employee_code}, OURS: {"grade": u.grade, "city": u.city},
           "meta": {"resourceType": "User", "created": iso(u.created_at),
                    "location": f"{services(request).settings.public_url.rstrip('/')}/scim/v2/Users/{u.id}"}}
    if u.external_id:
        out["externalId"] = u.external_id
    return out


def _bool(v) -> bool:
    """Entra sends booleans as the strings "True" and "False"."""
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    if isinstance(v, bool):
        return v
    raise HTTPException(400, "active must be true or false")


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _work(items, field: str):
    """The work (or primary, or first) entry's value from a list like emails or addresses."""
    items = [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []
    items.sort(key=lambda x: (x.get("type") != "work", not x.get("primary")))
    return next((x[field] for x in items if x.get(field)), None)


def _fields(r: dict) -> dict:
    """Our columns from a SCIM user (or a partial one). Only what was sent."""
    name, ent, ours = _dict(r.get("name")), _dict(r.get(ENTERPRISE)), _dict(r.get(OURS))
    out = {}
    if "userName" in r or "emails" in r:
        user_name = str(r.get("userName") or "")
        email = user_name if "@" in user_name else _work(r.get("emails"), "value")
        if email or "userName" in r:
            out["email"] = email
    full = r.get("displayName") or name.get("formatted") or \
        " ".join(str(name[k]) for k in ("givenName", "familyName") if name.get(k))
    if full:
        out["name"] = full
    for src, key, col in ((r, "externalId", "external_id"), (ent, "department", "department"),
                          (ent, "employeeNumber", "employee_code"), (ours, "grade", "grade"), (ours, "city", "city"),
                          (r, "active", "active")):
        if key in src:
            out[col] = src[key]
    if "city" not in out and "addresses" in r:
        out["city"] = _work(r["addresses"], "locality")
    return out


def _apply(u: User, fields: dict, request: Request, s: Session) -> dict:
    """Validate and set. Returns what changed, for the audit log."""
    svc = services(request)
    clean: dict = {}
    for k, v in fields.items():
        if k == "active":
            clean["is_active"] = _bool(v)
            continue
        if v is not None and not isinstance(v, (str, int, float)):
            raise HTTPException(400, f"{k} must be text")
        v = " ".join(str(v).split()) if v not in (None, "") else None
        if v and len(v) > LIMITS[k]:
            raise HTTPException(400, f"{k} is longer than {LIMITS[k]} characters")
        clean[k] = v
    if "email" in clean:
        clean["email"] = (clean["email"] or "").lower()
        if not _EMAIL.match(clean["email"]):
            raise HTTPException(400, "userName must be an email address, or include a work email")
        if s.scalar(select(User.id).where(User.email == clean["email"], User.id != (u.id or 0))):
            raise HTTPException(409, "Another account already uses this email")
    if "name" in clean and not clean["name"]:
        del clean["name"]                        # a name is required; keep the one we have
    if clean.get("city"):
        clean["city"] = clean["city"].title()
    if clean.get("grade"):
        params = svc.kb.current().params
        # A grade outside the policy's scheme is kept as it is and flagged to HR on the Employees page.
        clean["grade"] = params.canonical_grade(clean["grade"]) or params.find_grade(clean["grade"]) or clean["grade"]
    if clean.get("is_active") is False and u.id and u.is_active:
        others = s.scalar(select(func.count(User.id)).where(User.role == "admin", User.is_active, User.id != u.id))
        if u.role == "admin" and not others:
            raise HTTPException(400, "This is the last active HR admin; make someone else an admin first")
        s.execute(update(AuthSession).where(AuthSession.user_id == u.id, AuthSession.revoked_at.is_(None))
                  .values(revoked_at=utcnow()))
    changed = {k: v for k, v in clean.items() if getattr(u, k) != v}
    for k, v in changed.items():
        setattr(u, k, v)
    return changed


def _get(s: Session, user_id: str) -> User:
    u = s.get(User, int(user_id)) if user_id.isdigit() and len(user_id) < 10 else None
    if u is None:
        raise HTTPException(404, f"User {user_id[:40]} not found")
    return u


def _save(request: Request, s: Session, u: User, changed: dict) -> dict:
    if changed:
        audit.record(s, "user.scim_update", None, f"user:{u.id}", changed, ip=client_ip(request))
    s.commit()
    return _out(u, request)


@router.get("/Users")
def list_users(request: Request, filter: str | None = None, startIndex: int = 1, count: int = 100,
               s: Session = Depends(get_db)):
    q = select(User)
    if filter:
        m = _FILTER.match(filter)
        if not m:
            raise HTTPException(400, "Only 'eq' filters on userName, externalId, id or work email are supported")
        key, value = m.group(1).lower(), m.group(2)
        if key == "externalid":
            q = q.where(User.external_id == value)
        elif key == "id":
            q = q.where(User.id == (int(value) if value.isdigit() and len(value) < 10 else 0))
        else:
            q = q.where(User.email == value.lower())
    start, count = max(startIndex, 1), min(max(count, 0), 200)
    total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = s.scalars(q.order_by(User.id).offset(start - 1).limit(count)).all()
    return {"schemas": [LIST], "totalResults": total, "startIndex": start, "itemsPerPage": len(rows),
            "Resources": [_out(u, request) for u in rows]}


@router.post("/Users", status_code=201)
def create_user(request: Request, body: dict = Body(...), s: Session = Depends(get_db)):
    fields = _fields(body)
    if not fields.get("email"):
        raise HTTPException(400, "userName is required")
    fields.setdefault("name", str(fields["email"]).split("@")[0].replace(".", " ").title())
    u = User(email="", name="", role="employee", is_active=True)
    with s.no_autoflush:
        changed = _apply(u, fields, request, s)
    s.add(u)
    s.flush()
    audit.record(s, "user.scim_create", None, f"user:{u.id}", changed, ip=client_ip(request))
    s.commit()
    return _out(u, request)


@router.get("/Users/{user_id}")
def get_user(user_id: str, request: Request, s: Session = Depends(get_db)):
    return _out(_get(s, user_id), request)


@router.put("/Users/{user_id}")
def replace_user(user_id: str, request: Request, body: dict = Body(...), s: Session = Depends(get_db)):
    u = _get(s, user_id)
    # Fields the directory does not send are left alone: HR may be keeping grade or city by hand.
    return _save(request, s, u, _apply(u, _fields(body), request, s))


@router.patch("/Users/{user_id}")
def patch_user(user_id: str, request: Request, body: dict = Body(...), s: Session = Depends(get_db)):
    u = _get(s, user_id)
    fields: dict = {}
    ops = body.get("Operations")
    if not isinstance(ops, list) or len(ops) > 100:
        raise HTTPException(400, "Operations must be a list")
    for op in ops:
        op = _dict(op)
        kind, path, value = str(op.get("op", "")).lower(), str(op.get("path") or ""), op.get("value")
        if kind not in ("add", "replace", "remove"):
            raise HTTPException(400, f"Unsupported operation '{kind[:20]}'")
        if not path:                             # Okta style: {"op": "replace", "value": {"active": false}}
            value = _dict(value)
            fields.update(_fields(value))
            # Entra may send flat extension paths as keys of the value.
            fields.update({PATHS[k.lower()]: v for k, v in value.items() if k.lower() in PATHS and not isinstance(v, dict)})
            continue
        target = PATHS.get(path.lower())
        if target is None:
            continue                             # attributes we do not keep (phone numbers, titles, work email)
        fields[target] = None if kind == "remove" else value
    given, family = fields.pop("given", None), fields.pop("family", None)
    if (given or family) and "name" not in fields:
        first, _, rest = u.name.partition(" ")
        fields["name"] = f"{given or first} {family or rest}".strip()
    if "active" in fields and fields["active"] is None:
        del fields["active"]
    return _save(request, s, u, _apply(u, fields, request, s))


@router.delete("/Users/{user_id}", status_code=204)
def delete_user(user_id: str, request: Request, s: Session = Depends(get_db)):
    u = _get(s, user_id)
    _save(request, s, u, _apply(u, {"active": False}, request, s))
    return Response(status_code=204)


@router.get("/ServiceProviderConfig")
def provider_config():
    no = {"supported": False}
    return {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"], "patch": {"supported": True},
            "bulk": {**no, "maxOperations": 0, "maxPayloadSize": 0}, "filter": {"supported": True, "maxResults": 200},
            "changePassword": no, "sort": no, "etag": no,
            "authenticationSchemes": [{"type": "oauthbearertoken", "name": "Bearer token", "description": "SCIM_TOKEN"}]}


@router.get("/ResourceTypes")
def resource_types():
    return {"schemas": [LIST], "totalResults": 1, "startIndex": 1, "itemsPerPage": 1, "Resources": [{
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"], "id": "User", "name": "User", "endpoint": "/Users",
        "schema": CORE, "schemaExtensions": [{"schema": ENTERPRISE, "required": False}, {"schema": OURS, "required": False}]}]}


@router.get("/Schemas")
def schemas():
    def schema(urn: str, name: str, attrs: list[tuple[str, str]]) -> dict:
        return {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:Schema"], "id": urn, "name": name,
                "attributes": [{"name": n, "type": t, "multiValued": False, "required": n == "userName",
                                "mutability": "readWrite", "returned": "default"} for n, t in attrs]}
    found = [schema(CORE, "User", [("userName", "string"), ("displayName", "string"), ("active", "boolean"),
                                   ("externalId", "string")]),
             schema(ENTERPRISE, "Enterprise User", [("department", "string"), ("employeeNumber", "string")]),
             schema(OURS, "ClaimSense", [("grade", "string"), ("city", "string")])]
    return {"schemas": [LIST], "totalResults": len(found), "startIndex": 1, "itemsPerPage": len(found), "Resources": found}
