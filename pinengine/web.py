import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlencode
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPBasic
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .config import ALGORITHMS, CAPABILITIES, PALETTES, Settings
from .engine import Engine
from .jobs import Jobs
from .store import Conflict, Store

HERE = Path(__file__).parent
NAV = {
    "overview": "Overview",
    "review": "Pending approval",
    "categories": "Categories",
    "schedule": "Schedules",
    "providers": "Providers",
    "history": "Published history",
    "analytics": "Analytics",
    "logs": "Error logs",
    "settings": "Settings",
}
GROUPS = {
    "categories": ("Category", "categories"),
    "schedule": ("Schedule", "schedules"),
    "providers": ("Provider", "providers"),
    "boards": ("Board", "boards"),
    "styles": ("Image style", "styles"),
    "resolutions": ("Master resolution", "resolutions"),
}
FIELDSETS = {
    "categories": [
        ("brief", "Creative brief", "textarea"),
        ("styles", "Style IDs, comma-separated", "list"),
        ("board", "Preferred board", "board"),
    ],
    "schedules": [
        ("job", "Trigger action", "job"),
        ("time", "Time in IST", "time"),
        ("days", "Weekdays · 0 Mon to 6 Sun", "days"),
    ],
    "providers": [
        ("kind", "Adapter", "kind"),
        ("priority", "Priority · lower runs first", "number"),
        ("key_env", "Key environment variable", "text"),
        ("endpoint", "HTTPS endpoint override", "url"),
        ("models", "Model IDs by capability · JSON", "json"),
        ("cost_microusd", "Maximum cost per attempt · micro-USD · JSON", "json"),
        ("image_options", "Model-specific image options · JSON", "json"),
        ("timeout", "Timeout in seconds", "number"),
        ("retries", "Connection and rate-limit retries", "number"),
    ],
    "boards": [("pinterest_id", "Pinterest board ID", "text")],
    "styles": [
        ("algorithm", "Composition", "algorithm"),
        ("palette", "Palette", "palette"),
    ],
    "resolutions": [
        ("width", "Width in pixels", "number"),
        ("height", "Height in pixels", "number"),
    ],
}
STARTERS = {
    "categories": {"styles": [], "board": "", "brief": ""},
    "schedules": {"job": "generate", "time": "08:00", "days": list(range(7))},
    "providers": {
        "kind": "custom",
        "priority": 50,
        "key_env": "",
        "endpoint": "",
        "models": {},
        "cost_microusd": {},
        "image_options": {},
        "timeout": 45,
        "retries": 1,
    },
    "styles": {"algorithm": "orbit", "palette": "ultraviolet"},
    "resolutions": {"width": 2560, "height": 3840},
    "boards": {"pinterest_id": ""},
}
REVIEW_STATES = ("pending", "approved", "rejected", "failed", "uncertain", "sending")
CSRF_COOKIE = "pin_csrf"


def messages(exc):
    if isinstance(exc, ValidationError):
        return " ".join(
            f"{'.'.join(map(str, e['loc'])) or 'Settings'}: invalid value."
            for e in exc.errors()[:4]
        )
    if isinstance(exc, Conflict):
        return str(exc)
    return "Check the entered values and try again."


def create_app(engine=None, job_key=None, admin_password=None):
    engine = engine or Engine(Store(os.getenv("PIN_DATA_DIR", "data")))
    job_key = os.getenv("PIN_JOB_TOKEN", "") if job_key is None else job_key
    admin_password = (
        os.getenv("PIN_ADMIN_PASSWORD", "")
        if admin_password is None
        else admin_password
    )
    production = os.getenv("PIN_HOST_MODE", "local") == "cloud"
    if production and (
        len(admin_password) < 16
        or len(job_key) < 24
        or compare_digest(admin_password, job_key)
    ):
        raise RuntimeError("Cloud mode needs distinct admin and job tokens")
    basic = HTTPBasic(auto_error=False)
    jobs = Jobs(engine)
    templates = Jinja2Templates(directory=HERE / "templates")

    @asynccontextmanager
    async def lifespan(app):
        jobs.start()
        try:
            yield
        finally:
            jobs.stop()

    app = FastAPI(
        title="Pin Studio",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def guard(request, call_next):
        path = request.url.path
        protected = path != "/healthz" and not path.startswith(("/jobs/", "/static/"))
        if protected and (production or admin_password):
            try:
                credentials = await basic(request)
            except HTTPException:
                credentials = None
            if (
                not credentials
                or credentials.username != "studio"
                or not compare_digest(
                    credentials.password.encode(), admin_password.encode()
                )
            ):
                from starlette.responses import PlainTextResponse

                return PlainTextResponse(
                    "Sign in to Pin Studio",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Pin Studio"'},
                )
        if (
            protected
            and not admin_password
            and request.url.hostname
            not in ("localhost", "127.0.0.1", "::1", "testserver")
        ):
            from starlette.responses import PlainTextResponse

            return PlainTextResponse(
                "Use a local address or configure dashboard authentication",
                status_code=403,
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        if protected or path.startswith("/jobs/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def job_auth(request):
        sent = request.headers.get("authorization", "").encode()
        if not job_key or not compare_digest(sent, f"Bearer {job_key}".encode()):
            raise HTTPException(401, "Job authorization required")

    async def submitted(request):
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or int(length) > 65_536):
            raise HTTPException(413, "Form is too large")
        form = await request.form(max_fields=35, max_files=0, max_part_size=65_536)
        sent = form.get("csrf", "")
        cookie = request.cookies.get(CSRF_COOKIE, "")
        if (
            not cookie
            or not isinstance(sent, str)
            or not compare_digest(sent.encode(), cookie.encode())
        ):
            raise HTTPException(403, "Open the dashboard and submit the form again")
        return form

    def redirect(page, notice, kind="success"):
        return RedirectResponse(
            ("/" if page == "overview" else f"/{page}")
            + "?"
            + urlencode({kind: notice}),
            status_code=303,
        )

    def render(request, page, **args):
        cfg = engine.store.config()
        csrf = request.cookies.get(CSRF_COOKIE) or token_urlsafe(32)
        ctx = {
            "nav": NAV,
            "page": page,
            "title": NAV.get(page, "Settings"),
            "cfg": cfg,
            "csrf": csrf,
            "today": engine.now().date().isoformat(),
            "counts": engine.store.counts(),
        }
        ctx.update(args)
        response = templates.TemplateResponse(
            request=request, name="studio.html", context=ctx
        )
        if CSRF_COOKIE not in request.cookies:
            response.set_cookie(
                CSRF_COOKIE,
                csrf,
                httponly=True,
                samesite="strict",
                secure=production or request.url.scheme == "https",
            )
        return response

    def decoration(rows):
        for row in rows:
            row["keywords"] = json.loads(row["keywords"])
            row["provenance"] = json.loads(row["provenance"])
        return rows

    @app.get("/healthz")
    def health():
        return {"status": "ready"}

    @app.post("/jobs/tick", status_code=202)
    @app.post("/jobs/run", status_code=202)
    def queue(request: Request, action: str = "tick", job_id: str | None = None):
        job_auth(request)
        if action not in ("tick", "generate", "publish") or (
            request.url.path.endswith("/tick") and action != "tick"
        ):
            raise HTTPException(400, "Unknown job action")
        try:
            return {"id": jobs.submit(action, job_id)}
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/jobs/status/{job_id}")
    def job_status(request: Request, job_id: UUID):
        job_auth(request)
        item = jobs.get(job_id.hex)
        if not item:
            raise HTTPException(404, "Job missing")
        return item

    @app.get("/media/{pin_id}/{variant}")
    def media(pin_id: UUID, variant: str):
        pin = engine.store.pin(pin_id.hex)
        if not pin or variant not in ("preview", "master", "original", "svg"):
            raise HTTPException(404)
        path = engine.store.media(pin_id.hex, variant)
        if not path.is_file():
            raise HTTPException(404)
        media_type = {
            "preview": "image/jpeg",
            "master": "image/png",
            "original": pin["variant"],
            "svg": "application/octet-stream",
        }[variant]
        download = {
            "svg": "design.svg",
            "master": "master.png",
            "original": "provider-original."
            + ("jpg" if media_type == "image/jpeg" else "png"),
        }.get(variant)
        return FileResponse(path, media_type=media_type, filename=download)

    @app.get("/")
    def index(request: Request):
        now = engine.now()
        return render(
            request,
            "overview",
            rows=decoration(engine.store.pins(("pending",), limit=3)),
            metrics=engine.store.metrics(now.date().isoformat()),
            jobs=jobs.recent(),
        )

    @app.get("/configure/{group}")
    def configure(request: Request, group: str, edit: str = ""):
        if group not in GROUPS:
            raise HTTPException(404)
        return config_page(request, group, edit)

    def config_page(request, group, edit="", draft=None, error="", health=None):
        name, collection = GROUPS[group]
        data, revision = engine.store.export_config()
        entries = data[collection]
        editing = next((item for item in entries if item["id"] == edit), None)
        if edit and editing is None:
            raise HTTPException(404, "Configuration entry missing")
        item = (
            draft
            if draft is not None
            else (
                editing
                or {"enabled": collection != "providers", **STARTERS[collection]}
            )
        )
        for field, label, kind in FIELDSETS[collection]:
            value = item.get(field)
            if kind == "json" and isinstance(value, dict):
                item[field] = json.dumps(value, indent=2)
            if kind in ("list", "days") and isinstance(value, list):
                item[field] = ", ".join(map(str, value))
        options = {
            "board": [("", "Automatic")]
            + [(b["id"], b["name"]) for b in data["boards"]],
            "job": [("generate", "Generate"), ("publish", "Publish")],
            "kind": [(name, name.replace("_", " ").title()) for name in CAPABILITIES],
            "algorithm": [(name, name.title()) for name in ALGORITHMS],
            "palette": [(name, name.title()) for name in PALETTES],
        }
        page = group if group in NAV else "settings"
        return render(
            request,
            page,
            group=group,
            collection=collection,
            item_label=name,
            entries=entries,
            fields=FIELDSETS[collection],
            options=options,
            item=item,
            editing=edit,
            revision=revision,
            issue=error,
            health=health or {},
            capabilities=CAPABILITIES,
        )

    @app.get("/{page}")
    def panel(
        request: Request, page: str, p: int = 1, state: str = "pending", edit: str = ""
    ):
        if page not in NAV or page == "overview":
            raise HTTPException(404)
        if page in GROUPS:
            return config_page(request, page, edit)
        if page == "review":
            state = state if state in REVIEW_STATES else "pending"
            rows = (
                decoration(engine.store.pins((state,), 13, (max(1, p) - 1) * 12))
                if 1 <= p <= 1_000_000
                else []
            )
            return render(
                request,
                page,
                rows=rows[:12],
                state=state,
                states=REVIEW_STATES,
                p=max(p, 1),
                more=len(rows) > 12,
            )
        if page == "history":
            rows = (
                decoration(engine.store.pins(("published",), 13, (max(1, p) - 1) * 12))
                if 1 <= p <= 1_000_000
                else []
            )
            return render(
                request, page, rows=rows[:12], p=max(p, 1), more=len(rows) > 12
            )
        if page == "analytics":
            return render(
                request,
                page,
                metrics=engine.store.metrics(engine.now().date().isoformat()),
                rows=engine.store.pins(("published",), 40),
            )
        if page == "logs":
            entries = (
                engine.store.events(31, (max(1, p) - 1) * 30)
                if 1 <= p <= 1_000_000
                else []
            )
            return render(
                request, page, entries=entries[:30], p=max(p, 1), more=len(entries) > 30
            )
        return render(request, page, revision=engine.store.export_config()[1])

    @app.post("/actions/{action}")
    async def action(request: Request, action: str):
        await submitted(request)
        if action not in ("generate", "publish", "tick"):
            raise HTTPException(404)
        try:
            jobs.submit(action)
        except Conflict as exc:
            return redirect("overview", str(exc), "error")
        return redirect(
            "overview", "Job queued. Its result will appear in Recent jobs."
        )

    @app.post("/reviews/{pin_id}/{action}")
    async def review(request: Request, pin_id: UUID, action: str):
        form = await submitted(request)
        try:
            if action == "regenerate":
                jobs.submit("regenerate", target=pin_id.hex)
                return redirect(
                    "overview",
                    "Regeneration queued. Its result will appear in Recent jobs.",
                )
            if action == "reconcile":
                engine.reconcile(
                    pin_id.hex,
                    str(form.get("external_id", "")).strip(),
                    form.get("confirmed") == "on",
                )
            else:
                engine.review(pin_id.hex, action, str(form.get("board", "")).strip())
        except Conflict as exc:
            return redirect("review", str(exc), "error")
        return redirect("review", "Review saved.")

    @app.post("/configure/{group}")
    async def modify(request: Request, group: str):
        if group not in GROUPS:
            raise HTTPException(404)
        form = await submitted(request)
        _, collection = GROUPS[group]
        data, _ = engine.store.export_config()
        edit = str(form.get("edit", ""))
        existing = next((row for row in data[collection] if row["id"] == edit), None)
        action = form.get("action")
        if action == "probe" and collection == "providers" and existing:
            provider = next(p for p in engine.store.config().providers if p.id == edit)
            status = await run_in_threadpool(engine.broker.health, provider, True)
            return config_page(request, group, edit, health={edit: status})
        draft = None
        try:
            if edit and not existing:
                raise Conflict("This entry has already been removed")
            entries = [entry for entry in data[collection] if entry["id"] != edit]
            if action == "delete" and existing:
                if collection in ("styles", "boards"):
                    for category in data["categories"]:
                        if collection == "styles":
                            category["styles"] = [
                                sid for sid in category["styles"] if sid != edit
                            ]
                        elif category["board"] == edit:
                            category["board"] = ""
            else:
                item = {
                    "id": edit or str(form.get("id", "")).strip(),
                    "name": str(form.get("name", "")).strip(),
                    "enabled": form.get("enabled") == "on",
                }
                draft = {
                    **item,
                    **{
                        field: str(form.get(field, ""))
                        for field, _, _ in FIELDSETS[collection]
                    },
                }
                for field, _, kind in FIELDSETS[collection]:
                    value = draft[field]
                    if kind == "json":
                        value = json.loads(value or "{}")
                    elif kind in ("list", "days"):
                        value = [v.strip() for v in value.split(",") if v.strip()]
                    item[field] = value
                entries.append(item)
            data[collection] = entries
            engine.store.save_config(
                Settings.model_validate(data), int(form.get("revision", ""))
            )
        except (ValueError, TypeError) as exc:
            return config_page(request, group, edit, draft=draft, error=messages(exc))
        return RedirectResponse(f"/configure/{group}?success=Saved.", status_code=303)

    @app.post("/settings")
    async def settings(request: Request):
        form = await submitted(request)
        data, revision = engine.store.export_config()
        for name in ("paused", "dry_run", "paid_enabled", "assess_vision"):
            data[name] = form.get(name) == "on"
        for name in (
            "daily_count",
            "daily_budget_microusd",
            "artwork_mode",
            "trend_region",
        ):
            data[name] = form.get(name, "")
        try:
            engine.store.save_config(
                Settings.model_validate(data), int(form.get("revision", ""))
            )
        except (ValueError, TypeError) as exc:
            return render(
                request, "settings", revision=revision, issue=messages(exc), draft=data
            )
        return redirect("settings", "Settings saved.")

    @app.post("/analytics/{pin_id}")
    async def analytics(request: Request, pin_id: UUID):
        await submitted(request)
        pin = engine.store.pin(pin_id.hex)
        if not pin or not pin["external_id"]:
            raise HTTPException(404)
        try:
            value = await run_in_threadpool(
                engine.pinterest.analytics, pin["external_id"], engine.now().date()
            )
        except ValueError as exc:
            return redirect("analytics", str(exc), "error")
        return render(
            request,
            "analytics",
            metrics=engine.store.metrics(engine.now().date().isoformat()),
            rows=engine.store.pins(("published",), 40),
            remote=json.dumps(value, indent=2),
            remote_title=pin["title"],
        )

    return app
