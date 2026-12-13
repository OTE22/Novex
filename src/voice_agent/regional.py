"""Opt-in regional service. A deployment and its secrets serve exactly one workspace."""
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Annotated, Literal

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import Depends, HTTPException, Request, Query
import jwt
from pydantic import BaseModel, ConfigDict, Field, model_validator

from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig, ModelConfig, public_origin, validate_endpoint

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]


class DeviceGrant(BaseModel):
    """Map a provider-registered device and subject to a workspace role."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    subject: str = Field(min_length=1, max_length=256)
    device: Identifier
    role: Literal["viewer", "member", "approver"]


class RegionalPolicy(BaseModel):
    """Pin regional identity, permitted destinations, membership, limits and worker capacity."""
    model_config = ConfigDict(extra="forbid")
    tenant: Identifier
    workspace: Identifier
    region: Identifier
    origin: str
    issuer: str
    audience: Identifier
    client_id: Identifier
    grants: list[DeviceGrant] = Field(min_length=1)
    endpoints: list[str] = Field(default_factory=list)
    user_commands: int = Field(default=200, ge=1)
    workspace_commands: int = Field(default=2000, ge=1)
    slots: int = Field(default=4, ge=1, le=64)
    agent: AgentConfig

    @model_validator(mode="after")
    def validate_boundary(self):
        if not public_origin(self.origin) or not validate_endpoint(self.issuer).startswith("https://"):
            raise ValueError("Configure the public HTTPS origin and issuer.")
        if len({g.device for g in self.grants}) != len(self.grants):
            raise ValueError("Each device must have a unique registration.")
        a = self.agent
        if (a.channels or a.schedules or a.user_skills or a.chat_file_browsing or a.embedding_model or
                a.skills_dir or a.everyday_tools or a.providers or a.opik_content):
            raise ValueError("Regional workers cannot use operator resources or export conversation content.")
        if not a.budget or not a.budget.session_tokens or not a.retention_days:
            raise ValueError("Configure retention and a session token budget.")
        targets = [a.model, *a.fallbacks]
        if any(not isinstance(m, ModelConfig) for m in targets):
            raise ValueError("Use explicit workspace model endpoints.")
        urls = [m.url for m in targets] + [s.url for s in a.servers.values()]
        if a.opik_endpoint:
            urls.append(a.opik_endpoint)
        if any(not url or validate_endpoint(url) not in self.endpoints for url in urls):
            raise ValueError("A destination is outside the approved regional endpoints.")
        return self

    @property
    def binding(self):
        namespace = json.dumps([self.tenant, self.workspace, self.region, self.issuer, self.audience])
        return sha256(namespace.encode()).hexdigest(), self.user_commands, self.workspace_commands


class RegionalAccess:
    """Validate short-lived signed access tokens and enforce device grants on each HTTP request."""

    def __init__(self, policy, public_key, store):
        self.policy = policy
        self.key = load_pem_public_key(public_key)
        if not isinstance(self.key, RSAPublicKey) or self.key.key_size < 2048:
            raise ValueError("Configure an RSA public key of at least 2048 bits.")
        self.store = store
        self.grants = {(g.subject, g.device): g.role for g in policy.grants}

    def authorize(self, request, header):
        p = self.policy
        scheme, _, token = (header or "").partition(" ")
        try:
            if scheme.lower() != "bearer" or len(token) > 16384:
                raise ValueError()
            signed = jwt.decode_complete(token, self.key, algorithms=["RS256"], issuer=p.issuer,
                                         audience=p.audience, options={"require": [
                                             "iss", "aud", "sub", "exp", "iat", "client_id", "jti", "device_id",
                                             "tenant_id", "workspace_id", "region"]})
            claims = signed["payload"]
            if (signed["header"].get("typ", "").lower() not in {"at+jwt", "application/at+jwt"}
                    or type(claims["iat"]) is not int or type(claims["exp"]) is not int
                    or not 0 < claims["exp"] - claims["iat"] <= 900):
                raise ValueError()
        except (jwt.PyJWTError, ValueError, AttributeError, TypeError, OverflowError):
            raise HTTPException(401, "Valid workspace access token required.") from None
        subject, device = claims["sub"], claims["device_id"]
        role = self.grants.get((subject, device)) if isinstance(device, str) else None
        if not role or (claims["client_id"], claims["tenant_id"], claims["workspace_id"], claims["region"]) != (
                p.client_id, p.tenant, p.workspace, p.region):
            raise HTTPException(403, "Workspace access denied.")
        owner = sha256(json.dumps([p.binding[0], subject]).encode()).hexdigest()
        route = request.scope["route"].path
        write = request.method != "GET"
        if ((write and role == "viewer" and route != "/auth/login")
                or (route.endswith("/decisions") and role != "approver")
                or route.startswith(("/configuration/", "/models/"))):
            raise HTTPException(403, "Operation outside the device grant.")
        if not self.store.coordination.authorize(owner, device, route if write else None):
            raise HTTPException(403, "Device access revoked.")
        request.state.device = device
        request.state.role = role
        request.state.expires = claims["exp"]
        request.state.remote = True
        return owner, role == "viewer"

    def install(self, app, dependency):
        policy = self.policy
        coord = self.store.coordination

        @app.get("/workspace")
        def identity(request: Request, actor: str = Depends(dependency)):
            return {"tenant": policy.tenant, "workspace": policy.workspace, "region": policy.region,
                    "device": request.state.device, "role": request.state.role}

        @app.delete("/devices/{device}")
        def revoke(device: str, request: Request, actor: str = Depends(dependency)):
            if request.state.role != "approver":
                raise HTTPException(403, "Approver required.")
            coord.revoke(actor, device)
            return {"revoked": device}

        @app.get("/sessions/{sid}/cursor")
        def cursor(sid: str, request: Request, actor: str = Depends(dependency)):
            return {"sequence": coord.cursor(actor, request.state.device, sid)}

        @app.put("/sessions/{sid}/cursor")
        def acknowledge(sid: str, request: Request, sequence: Annotated[int, Query(ge=0)],
                        actor: str = Depends(dependency)):
            return {"sequence": coord.cursor(actor, request.state.device, sid, sequence)}


def create_regional_service():
    """Build an isolated regional API and worker from deployment configuration."""
    from voice_agent.presentation.api import create_app
    policy = RegionalPolicy.model_validate_json(Path(os.environ["NOVEX_REGIONAL_POLICY"]).read_bytes())
    if os.environ["NOVEX_REGION"] != policy.region:
        raise ValueError("Workspace region mismatch.")
    database = os.environ["VOICE_AGENT_DATABASE_URL"]
    if not database.startswith(("postgresql://", "postgres://")):
        raise ValueError("Use a dedicated PostgreSQL database for regional deployments.")
    harness = build_agent(policy.agent, database=database, config_dir=Path.cwd(), regional_workspace=policy.binding)
    harness.retention_days = policy.agent.retention_days
    if policy.agent.opik_endpoint:
        from voice_agent.infrastructure.observability.opik import OpikExporter
        harness.exporter = OpikExporter(policy.agent.opik_endpoint, policy.agent.opik_project or policy.workspace, False)
        harness.exporter.versions = harness.release
        harness.store.on_command_committed = harness.exporter.submit
    access = RegionalAccess(policy, Path(os.environ["NOVEX_ISSUER_KEY"]).read_bytes(), harness.store)
    return create_app(harness, {}, public_url=policy.origin, restrict_hosts=True, regional=access)
