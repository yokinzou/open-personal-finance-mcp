from __future__ import annotations

import asyncio
import base64
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from mcp.server.transport_security import TransportSecuritySettings

from personal_finance_mcp.config import Settings
from personal_finance_mcp.db import Database
from personal_finance_mcp.mcp_server import create_mcp_server
from personal_finance_mcp.services import dca, enable_banking, net_worth, oauth, transactions
from personal_finance_mcp.web_ui import APP_ICON_SVG, PWA_MANIFEST_JSON, render_dashboard_html

basic_security = HTTPBasic(auto_error=False)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    cfg.validate_security()

    db = Database(cfg.db_path)
    db.init()
    allowed_hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    allowed_origins = ["http://127.0.0.1:*", "http://localhost:*"]
    if cfg.domain:
        allowed_hosts.extend([cfg.domain, f"{cfg.domain}:*"])
        allowed_origins.append(f"https://{cfg.domain}")

    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )

    mcp = create_mcp_server(db, settings=cfg)
    mcp_http_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=transport_security,
        host=cfg.host,
    )

    logger = logging.getLogger("uvicorn.error")

    async def _bank_auto_sync_loop() -> None:
        tz = ZoneInfo(cfg.bank_auto_sync_tz)
        while True:
            now_local = datetime.now(tz)
            next_dt = enable_banking.next_scheduled_sync_dt(now_local, cfg.bank_auto_sync_times)
            if next_dt is None:
                return
            wait_sec = max(1.0, (next_dt - now_local).total_seconds())
            logger.info(
                "Next automatic bank sync scheduled at %s (%s, in %.0fs)",
                next_dt.strftime("%Y-%m-%d %H:%M"),
                cfg.bank_auto_sync_tz,
                wait_sec,
            )
            await asyncio.sleep(wait_sec)
            try:
                eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
                res = await asyncio.to_thread(enable_banking.sync_bank_accounts, db, eb_client)
                ins = sum(r.get("inserted", 0) for r in res.get("results", []))
                errs = res.get("errors") or []
                logger.info(
                    "Auto-sync finished: synced=%d inserted=%d errors=%d",
                    res.get("synced_connections", 0),
                    ins,
                    len(errs),
                )
            except Exception as exc:
                logger.warning("Auto-sync failed: %s", exc)
            # Avoid double-triggering within the same minute
            await asyncio.sleep(65.0)

    async def _month_end_snapshot_loop() -> None:
        tz = ZoneInfo(cfg.bank_auto_sync_tz)
        while True:
            now_local = datetime.now(tz)
            next_dt = dca.next_month_end_snapshot_dt(now_local, hour=23, minute=50)
            wait_sec = max(1.0, (next_dt - now_local).total_seconds())
            logger.info(
                "Next month-end net worth snapshot scheduled at %s (%s, in %.0fs)",
                next_dt.strftime("%Y-%m-%d %H:%M"),
                cfg.bank_auto_sync_tz,
                wait_sec,
            )
            await asyncio.sleep(wait_sec)
            try:
                snap_date = datetime.now(tz).strftime("%Y-%m-%d")
                res = await asyncio.to_thread(
                    dca.snapshot_month_end_net_worth,
                    db,
                    snapshot_date=snap_date,
                    note="Auto month-end net worth snapshot",
                )
                logger.info(
                    "Month-end snapshot saved: month=%s net_worth_eur=%.2f plans=%d",
                    res["month"],
                    res["net_worth_eur"],
                    len(res["updated_plans"]),
                )
            except Exception as exc:
                logger.warning("Month-end snapshot failed: %s", exc)
            await asyncio.sleep(65.0)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        bg_tasks: list[asyncio.Task[None]] = []
        if cfg.enable_banking_app_id and cfg.enable_banking_private_key_path and cfg.bank_auto_sync_times:
            bg_tasks.append(asyncio.create_task(_bank_auto_sync_loop()))
        if not cfg.allow_insecure_local_dev:
            bg_tasks.append(asyncio.create_task(_month_end_snapshot_loop()))
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            for t in bg_tasks:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass

    app = FastAPI(title="Personal Finance MCP", version="0.1.0", lifespan=lifespan)

    def _issuer_from_request(request: Request) -> str:
        if cfg.domain:
            return f"https://{cfg.domain}"
        return str(request.base_url).rstrip("/")

    @app.middleware("http")
    async def mcp_bearer_auth(request: Request, call_next):
        if request.url.path == "/mcp" or request.url.path.startswith("/mcp/"):
            if cfg.mcp_bearer_token or not cfg.allow_insecure_local_dev:
                auth_header = request.headers.get("authorization", "")
                token = auth_header[7:] if auth_header.startswith("Bearer ") else ""
                static_ok = bool(cfg.mcp_bearer_token) and secrets.compare_digest(token, cfg.mcp_bearer_token)
                oauth_ok = bool(token) and oauth.is_valid_access_token(db, token)
                if not (static_ok or oauth_ok):
                    issuer = _issuer_from_request(request)
                    return JSONResponse(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        content={"detail": "Invalid or missing Bearer token."},
                        headers={
                            "WWW-Authenticate": (
                                f'Bearer resource_metadata="{issuer}/.well-known/oauth-protected-resource"'
                            )
                        },
                    )
        return await call_next(request)

    def require_web_auth(credentials: HTTPBasicCredentials | None = Depends(basic_security)) -> None:
        if not cfg.web_basic_user or not cfg.web_basic_pass:
            return
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Basic"},
            )
        user_ok = secrets.compare_digest(credentials.username, cfg.web_basic_user)
        pass_ok = secrets.compare_digest(credentials.password, cfg.web_basic_pass)
        if not (user_ok and pass_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials",
                headers={"WWW-Authenticate": "Basic"},
            )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ---- OAuth 2.1 + PKCE + Dynamic Client Registration (for ChatGPT / Codex Connectors) ----

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp")
    def oauth_protected_resource(request: Request) -> dict[str, object]:
        return oauth.protected_resource_metadata(_issuer_from_request(request))

    @app.get("/.well-known/oauth-authorization-server")
    def oauth_authorization_server(request: Request) -> dict[str, object]:
        return oauth.authorization_server_metadata(_issuer_from_request(request))

    @app.post("/oauth/register", status_code=status.HTTP_201_CREATED)
    async def oauth_register(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            data = oauth.register_client(db, payload)
            return JSONResponse(status_code=status.HTTP_201_CREATED, content=data)
        except Exception as exc:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"error": "invalid_client_metadata", "error_description": str(exc)},
            )

    @app.get("/oauth/authorize", response_class=HTMLResponse)
    def oauth_authorize_get(
        client_id: str,
        redirect_uri: str,
        response_type: str = "code",
        scope: str = "finance:read finance:write",
        state: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "S256",
        resource: str = "",
    ) -> HTMLResponse:
        try:
            client = oauth.validate_authorize_request(
                db,
                client_id=client_id,
                redirect_uri=redirect_uri,
                response_type=response_type,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        page = oauth.render_authorize_html(
            client_name=client["client_name"],
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
        )
        return HTMLResponse(content=page)

    @app.post("/oauth/authorize", response_model=None)
    def oauth_authorize_post(
        client_id: str = Form(...),
        redirect_uri: str = Form(...),
        response_type: str = Form("code"),
        scope: str = Form("finance:read finance:write"),
        state: str = Form(""),
        code_challenge: str = Form(...),
        code_challenge_method: str = Form("S256"),
        resource: str = Form(""),
        decision: str = Form("approve"),
        username: str = Form(""),
        password: str = Form(""),
    ) -> Response:
        try:
            client = oauth.validate_authorize_request(
                db,
                client_id=client_id,
                redirect_uri=redirect_uri,
                response_type=response_type,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        if decision != "approve":
            params = {"error": "access_denied"}
            if state:
                params["state"] = state
            return RedirectResponse(url=oauth.build_redirect_url(redirect_uri, params), status_code=status.HTTP_302_FOUND)

        if cfg.web_basic_user and cfg.web_basic_pass:
            user_ok = secrets.compare_digest(username, cfg.web_basic_user)
            pass_ok = secrets.compare_digest(password, cfg.web_basic_pass)
            if not (user_ok and pass_ok):
                page = oauth.render_authorize_html(
                    client_name=client["client_name"],
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    scope=scope,
                    state=state,
                    code_challenge=code_challenge,
                    code_challenge_method=code_challenge_method,
                    resource=resource,
                    error_msg="Invalid username or password.",
                )
                return HTMLResponse(content=page, status_code=status.HTTP_401_UNAUTHORIZED)

        code = oauth.create_authorization_code(
            db,
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
        )
        params = {"code": code}
        if state:
            params["state"] = state
        return RedirectResponse(url=oauth.build_redirect_url(redirect_uri, params), status_code=status.HTTP_302_FOUND)

    @app.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            body = await request.json()
        else:
            form = await request.form()
            body = dict(form)

        client_id = str(body.get("client_id") or "")
        client_secret = str(body.get("client_secret") or "") or None
        auth_hdr = request.headers.get("authorization", "")
        if auth_hdr.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth_hdr[6:]).decode("utf-8")
                if ":" in decoded:
                    b_id, b_sec = decoded.split(":", 1)
                    client_id = client_id or b_id
                    client_secret = client_secret or b_sec
            except Exception:
                pass

        grant_type = str(body.get("grant_type") or "")
        try:
            if grant_type == "authorization_code":
                token_data = oauth.exchange_authorization_code(
                    db,
                    code=str(body.get("code") or ""),
                    client_id=client_id,
                    redirect_uri=str(body.get("redirect_uri") or ""),
                    code_verifier=str(body.get("code_verifier") or ""),
                    client_secret=client_secret,
                )
            elif grant_type == "refresh_token":
                token_data = oauth.exchange_refresh_token(
                    db,
                    refresh_token=str(body.get("refresh_token") or ""),
                    client_id=client_id or None,
                    client_secret=client_secret,
                )
            else:
                raise ValueError(f"unsupported_grant_type: '{grant_type}'")
            return JSONResponse(status_code=status.HTTP_200_OK, content=token_data)
        except ValueError as exc:
            err_msg = str(exc)
            err_code = err_msg.split(":", 1)[0].strip() if ":" in err_msg else "invalid_request"
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"error": err_code, "error_description": err_msg},
            )

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/web", status_code=status.HTTP_302_FOUND)

    @app.get("/web/manifest.webmanifest", include_in_schema=False)
    def web_manifest() -> Response:
        return Response(content=PWA_MANIFEST_JSON, media_type="application/manifest+json")

    @app.get("/web/icon.svg", include_in_schema=False)
    def web_icon() -> Response:
        return Response(content=APP_ICON_SVG, media_type="image/svg+xml")

    @app.get("/web", response_class=HTMLResponse, dependencies=[Depends(require_web_auth)])
    def web_dashboard(
        month: str | None = None,
        category: str | None = None,
        subcategory: str | None = None,
        msg: str | None = None,
        dca_months: int = 12,
        dca_amount: float | None = None,
    ) -> str:
        available_months = transactions.list_transaction_months(db)
        default_month = available_months[0] if available_months else date.today().strftime("%Y-%m")
        active_month = month or default_month
        if active_month not in available_months:
            available_months = [active_month, *available_months]
        selected_category = transactions.normalize_category(category) if (category and category.strip()) else None
        selected_subcategory = subcategory.strip() if (subcategory and subcategory.strip()) else None

        nw = net_worth.get_net_worth(db, sync_mortgages=True)
        cny_rate = float(nw["eur_to_cny_rate"])
        spending = transactions.get_monthly_spending(db, month=active_month, include_one_off=True)

        tx_direction = None
        tx_include_internal = True
        if selected_category and selected_category not in {"income", "internal_transfer"}:
            tx_direction = "out"
            tx_include_internal = False

        recent_txs = transactions.list_transactions(
            db,
            month=active_month,
            category=selected_category,
            subcategory=selected_subcategory,
            direction=tx_direction,
            include_internal_transfers=tx_include_internal,
            include_one_off=True,
            limit=200,
            month_basis="expense",
        )
        nw_trend = net_worth.get_monthly_net_worth_trend(db, months=12, eur_to_cny_rate=cny_rate)
        spend_trend = transactions.get_monthly_spending_trend(db, months=12, eur_to_cny_rate=cny_rate)
        cat_trend = transactions.get_category_spending_trend(db, months=12)
        cash_accounts = net_worth.list_accounts(db, side="asset", category="cash")
        bank_conns = enable_banking.list_bank_connections(db)
        eb_configured = bool(cfg.enable_banking_app_id and cfg.enable_banking_private_key_path)
        plans = dca.list_dca_plans(db, active_only=True)
        dca_data = (
            dca.get_dca_schedule(
                db,
                plan_id=plans[0]["plan_id"],
                months_to_show=dca_months,
                eur_to_cny_rate=cny_rate,
            )
            if plans
            else None
        )
        return render_dashboard_html(
            nw,
            spending,
            cash_accounts,
            active_month,
            msg,
            dca_data,
            nw_trend,
            spend_trend,
            bank_conns,
            eb_configured,
            recent_txs,
            override_dca_amount=dca_amount,
            available_months=available_months,
            selected_category=selected_category,
            selected_subcategory=selected_subcategory,
            auto_sync_times=cfg.bank_auto_sync_times,
            auto_sync_tz=cfg.bank_auto_sync_tz,
            cat_trend=cat_trend,
        )

    @app.post("/web/bank/connect", dependencies=[Depends(require_web_auth)])
    async def web_bank_connect(
        request: Request,
        aspsp_name: str = Form(...),
        aspsp_country: str = Form("NL"),
    ) -> RedirectResponse:
        redirect_url = cfg.enable_banking_redirect_url or str(request.url_for("web_bank_callback"))
        try:
            eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
            auth = enable_banking.start_bank_connection(
                db,
                eb_client,
                aspsp_name=aspsp_name,
                aspsp_country=aspsp_country,
                redirect_url=redirect_url,
            )
            return RedirectResponse(url=auth["url"], status_code=status.HTTP_303_SEE_OTHER)
        except Exception as exc:
            return RedirectResponse(url=f"/web?msg=Bank connect error: {exc}#sync", status_code=status.HTTP_303_SEE_OTHER)

    @app.get("/web/bank/callback", name="web_bank_callback", dependencies=[Depends(require_web_auth)])
    async def web_bank_callback(code: str | None = None, state: str | None = None, error: str | None = None) -> RedirectResponse:
        if error:
            return RedirectResponse(url=f"/web?msg=Bank auth cancelled/error: {error}#sync", status_code=status.HTTP_303_SEE_OTHER)
        if not code or not state:
            return RedirectResponse(url="/web?msg=Missing code or state from bank callback#sync", status_code=status.HTTP_303_SEE_OTHER)
        try:
            eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
            linked = enable_banking.complete_bank_connection(db, eb_client, code=code, state=state)
            sync_res = enable_banking.sync_bank_accounts(db, eb_client)
            names = ", ".join(a["account_id"] for a in linked["linked_accounts"])
            summary = f"Linked {names}; synced {sync_res['synced_connections']} connection(s)"
        except Exception as exc:
            summary = f"Bank callback error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#sync", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/bank/sync", dependencies=[Depends(require_web_auth)])
    async def web_bank_sync(connection_id: str = Form("")) -> RedirectResponse:
        try:
            eb_client = enable_banking.EnableBankingClient.from_settings(cfg)
            res = enable_banking.sync_bank_accounts(
                db,
                eb_client,
                connection_id=connection_id.strip() or None,
            )
            total_ins = sum(r["inserted"] for r in res["results"])
            summary = f"Synced {res['synced_connections']} bank connection(s), imported {total_ins} new transactions"
            if res.get("errors"):
                err_txt = "; ".join(f"{e['aspsp_name']}: {e['error']}" for e in res["errors"])
                summary += f" (errors: {err_txt})"
        except Exception as exc:
            summary = f"Bank sync error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#sync", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/dca-plan-update", dependencies=[Depends(require_web_auth)])
    async def web_dca_plan_update(
        plan_id: str = Form(...),
        monthly_target_eur: float = Form(...),
        return_tab: str = Form("overview"),
    ) -> RedirectResponse:
        safe_tab = return_tab if return_tab in {"overview", "dca"} else "overview"
        try:
            plans = dca.list_dca_plans(db, active_only=False)
            current = next((p for p in plans if p["plan_id"] == plan_id), None)
            if current is None:
                raise ValueError(f"Plan '{plan_id}' not found.")
            updated = dca.upsert_dca_plan(
                db,
                plan_id=current["plan_id"],
                name=current["name"],
                monthly_target_eur=monthly_target_eur,
                annual_return_rate=float(current["annual_return_rate"]),
                start_month=current["start_month"],
                horizon_months=int(current["horizon_months"]),
                starting_balance_eur=float(current["starting_balance_eur"]),
                account_id=current.get("account_id"),
                active=bool(current["active"]),
            )
            summary = f"Updated monthly DCA target to €{updated['monthly_target_eur']:,.0f}/mo"
        except ValueError as exc:
            summary = f"Plan update error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#{safe_tab}", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/dca-month-update", dependencies=[Depends(require_web_auth)], response_model=None)
    async def web_dca_month_update(request: Request) -> Response:
        content_type = request.headers.get("content-type", "")
        wants_json = "application/json" in request.headers.get("accept", "") or "application/json" in content_type
        if "application/json" in content_type:
            body = await request.json()
        else:
            form = await request.form()
            body = dict(form)

        plan_id = str(body.get("plan_id") or "")
        month_val = str(body.get("month") or "")
        return_tab = str(body.get("return_tab") or "overview")
        safe_tab = return_tab if return_tab in {"overview", "dca"} else "overview"

        def _opt_float(key: str) -> float | None:
            raw = body.get(key)
            if raw is None:
                return None
            s = str(raw).strip()
            if s == "":
                return None
            return float(s)

        try:
            dca_amt = _opt_float("actual_amount_eur")
            bal_amt = _opt_float("actual_month_end_balance_eur")
            nw_amt = _opt_float("actual_net_worth_eur")
            note_val = str(body["note"]) if "note" in body and body["note"] is not None else None
            ci = dca.update_dca_month(
                db,
                plan_id=plan_id,
                month=month_val,
                actual_amount_eur=dca_amt,
                actual_month_end_balance_eur=bal_amt,
                actual_net_worth_eur=nw_amt,
                note=note_val,
            )
            if wants_json:
                return JSONResponse(
                    {
                        "ok": True,
                        "month": ci["month"],
                        "actual_amount_eur": None if ci["status"] == "pending" else float(ci["actual_amount_eur"]),
                        "actual_net_worth_eur": ci["actual_net_worth_eur"],
                        "status": ci["status"],
                    }
                )
            parts = []
            if dca_amt is not None:
                parts.append(f"DCA €{dca_amt:,.0f}")
            if nw_amt is not None:
                parts.append(f"Actual NW €{nw_amt:,.0f}")
            summary = f"Saved {ci['month']}: {', '.join(parts) or 'updated'}"
        except ValueError as exc:
            if wants_json:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=status.HTTP_400_BAD_REQUEST)
            summary = f"Update error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#{safe_tab}", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/month-end-snapshot", dependencies=[Depends(require_web_auth)])
    async def web_month_end_snapshot(
        plan_id: str = Form(""),
        month: str = Form(""),
        return_tab: str = Form("overview"),
    ) -> RedirectResponse:
        safe_tab = return_tab if return_tab in {"overview", "dca"} else "overview"
        try:
            tz = ZoneInfo(cfg.bank_auto_sync_tz)
            snap_date = datetime.now(tz).strftime("%Y-%m-%d")
            res = dca.snapshot_month_end_net_worth(
                db,
                plan_id=plan_id.strip() or None,
                month=month.strip() or None,
                snapshot_date=snap_date,
                note="Manual month-end net worth snapshot",
            )
            summary = f"Snapshotted {res['month']}: Actual NW €{res['net_worth_eur']:,.0f} (¥{res['net_worth_cny']:,.0f})"
        except ValueError as exc:
            summary = f"Snapshot error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#{safe_tab}", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/dca-checkin", dependencies=[Depends(require_web_auth)])
    async def web_dca_checkin(
        plan_id: str = Form(...),
        month: str = Form(...),
        actual_amount_eur: float = Form(...),
        actual_month_end_balance_eur: str = Form(""),
        note: str = Form(""),
    ) -> RedirectResponse:
        bal_val = float(actual_month_end_balance_eur) if actual_month_end_balance_eur.strip() else None
        try:
            ci = dca.checkin_dca_month(
                db,
                plan_id=plan_id,
                month=month,
                actual_amount_eur=actual_amount_eur,
                actual_month_end_balance_eur=bal_val,
                note=note,
            )
            summary = f"Checked in {ci['month']}: €{ci['actual_amount_eur']:,.2f} ({ci['status']})"
        except ValueError as exc:
            summary = f"Check-in error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#dca", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/dca-toggle", dependencies=[Depends(require_web_auth)])
    async def web_dca_toggle(
        plan_id: str = Form(...),
        month: str = Form(...),
        return_tab: str = Form("dca"),
    ) -> RedirectResponse:
        safe_tab = return_tab if return_tab in {"overview", "dca"} else "dca"
        try:
            res = dca.toggle_dca_checkin(db, plan_id=plan_id, month=month)
            if res["status"] == "done":
                summary = f"Checked in {res['month']}: €{res['actual_amount_eur']:,.2f} (done)"
            else:
                summary = f"Unchecked {res['month']} (back to pending)"
        except ValueError as exc:
            summary = f"Toggle error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#{safe_tab}", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/web/upload-csv", dependencies=[Depends(require_web_auth)])
    async def web_upload_csv(
        account_id: str = Form(...),
        csv_file: UploadFile = File(...),
    ) -> RedirectResponse:
        raw_bytes = await csv_file.read()
        try:
            csv_text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            csv_text = raw_bytes.decode("latin-1")
        try:
            result = transactions.import_bank_csv_text(db, account_id=account_id, csv_text=csv_text)
            summary = (
                f"Imported {result['inserted']} new rows "
                f"(skipped {result['skipped_duplicates']} duplicates, "
                f"{result['uncategorized']} uncategorized)"
            )
        except ValueError as exc:
            summary = f"Import error: {exc}"
        return RedirectResponse(url=f"/web?msg={summary}#sync", status_code=status.HTTP_303_SEE_OTHER)

    # Mount Streamable HTTP MCP at root so POST /mcp works directly without 307 redirect.
    app.mount("/", mcp_http_app)
    return app


def main() -> None:
    cfg = Settings.from_env()
    app = create_app(cfg)
    uvicorn.run(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
