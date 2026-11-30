"""Webová stránka pomocníka (česky, jen domácí síť, bez přihlášení).

Pravidla:
- Každá akce, která něco mění, je POST a končí přesměrováním (POST/redirect/GET).
- Token se nikdy nevypisuje do HTML, logu ani chybové stránky.
- Běh (Spustit teď / Zapsat jisté shody) jede ve vlákně na pozadí; stránka jen přesměruje.
- Ruční akce nad položkou (Použít, Vrátit) běží pod zámkem běhu, aby se nepřekrývaly s během.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from pomocnik import apply, runner
from pomocnik import plex as plex_mod
from pomocnik.dbk import BROWSER_UA, Dbk, SourceError
from pomocnik.plex import Plex, PlexError, redact
from pomocnik.store import STATUSES, HttpCache, Item, Store

log = logging.getLogger("pomocnik.web")

HERE = Path(__file__).parent
PLEX_AUTH = "https://app.plex.tv/auth#?"
REFRESH_S = 3
NAMES_TTL = 600.0
DBK_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

STATUS_LABELS = {
    "nove": "Nové",
    "jiste": "Jisté shody",
    "ke_kontrole": "Ke kontrole",
    "nenalezeno": "Nenalezeno",
    "nelze_automaticky": "Nelze automaticky",
    "chyba_zdroje": "Chyba zdroje",
    "hotovo": "Hotovo",
    "preskoceno": "Přeskočeno",
}
SUMMARY_LABELS = {
    "knihy": "Knih v knihovně",
    "rozdelene": "Rozdělené knihy",
    "bez_autora": "Špatný autor",
    "bez_obalu": "Bez obalu",
    "nelze": "Více knih v albu",
}
MSG_BUSY = "Probíhá běh, zkuste to za chvíli."
MIN_SHOWN_SCORE = 0.5  # kandidáti se slabší shodou se na stránce nenabízejí
COVER_HOSTS = {"www.databazeknih.cz", "databazeknih.cz"}


class _Busy(Exception):
    pass


@dataclass
class _Login:
    pin: tuple[int, str] | None = None
    servers: list[tuple[str, str, str]] | None = None  # (name, url, access_token)
    user_token: str | None = None  # token účtu plex.tv; jen v paměti, nikdy se neukládá
    error: str | None = None
    probing: bool = False  # po přihlášení se na pozadí hledá dostupný server


@dataclass
class _State:
    store: Store
    plex: object
    dbk: object
    ctx: runner.Context
    spawn: Callable[[Callable[[], None]], None]
    scheduler_factory: Callable
    start_scheduler: bool
    clients: list = field(default_factory=list)
    login: _Login = field(default_factory=_Login)
    flash: list[str] = field(default_factory=list)
    scheduler: object | None = None
    names: tuple[float, dict[str, str]] = (0.0, {})
    sched_lock: threading.Lock = field(default_factory=threading.Lock)

    def ensure_scheduler(self) -> None:
        if not self.start_scheduler:
            return
        if not (self.store.get_setting("token") and self.store.get_setting("section_key")):
            return
        with self.sched_lock:
            if self.scheduler is None:
                self.scheduler = self.scheduler_factory(self.ctx)
                self.scheduler.start()

    def close(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()
            self.scheduler = None
        for c in self.clients:
            c.close()
        self.clients.clear()


def _thread_spawn(job: Callable[[], None]) -> None:
    threading.Thread(target=job, daemon=True, name="pomocnik-run").start()


def _fmt_time(ts: float | None) -> str:
    if not ts:
        return ""
    return dt.datetime.fromtimestamp(ts).strftime("%d. %m. %Y %H:%M")


def plex_auth_url(client_id: str, code: str) -> str:
    """Přihlašovací stránka Plexu pro silný PIN (stejně jako PlexAuth.authUrl v aplikaci).

    plex.tv/link bere jen čtyřznakové kódy; silný PIN se potvrzuje přes app.plex.tv/auth.
    """
    return (f"{PLEX_AUTH}clientID={quote(client_id, safe='')}&code={quote(code, safe='')}"
            f"&context%5Bdevice%5D%5Bproduct%5D={quote(plex_mod.PRODUCT, safe='')}")


def _item_url(item_id: str, action: str = "") -> str:
    return "/polozka/" + quote(item_id, safe="/") + (f"/{action}" if action else "")


def create_app(config_dir: str, *, plex=None, dbk=None, store: Store | None = None,
               spawn: Callable[[Callable[[], None]], None] | None = None,
               start_scheduler: bool = True,
               scheduler_factory: Callable = runner.Scheduler,
               cover_http: httpx.Client | None = None) -> FastAPI:
    """Aplikace s úložištěm v config_dir/pomocnik.db. plex/dbk/store/spawn jsou pro testy."""
    covers: dict[str, tuple[str, bytes]] = {}
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    store = store or Store(str(Path(config_dir) / "pomocnik.db"))
    client_id = store.get_setting("client_id")
    if not client_id:
        client_id = uuid.uuid4().hex
        store.set_setting("client_id", client_id)
    clients: list = []
    if plex is None:
        plex_http = httpx.Client(timeout=plex_mod.TIMEOUT)
        clients.append(plex_http)
        plex = Plex(plex_http, client_id)
    if dbk is None:
        dbk_http = httpx.Client(timeout=DBK_TIMEOUT)
        clients.append(dbk_http)
        dbk = Dbk(dbk_http, HttpCache(store))
    if cover_http is None:
        cover_http = httpx.Client(timeout=DBK_TIMEOUT, follow_redirects=True)
        clients.append(cover_http)
    url, token = store.get_setting("server_url"), store.get_setting("token")
    if url and token:
        plex.connect(url, token)

    st = _State(store=store, plex=plex, dbk=dbk, ctx=runner.Context(plex, store, dbk),
                spawn=spawn or _thread_spawn, scheduler_factory=scheduler_factory,
                start_scheduler=start_scheduler, clients=clients)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        st.ensure_scheduler()
        yield
        st.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.ctx = st.ctx
    app.state.close = st.close
    app.state.web = st
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["item_url"] = _item_url
    templates.env.globals["STATUS_LABELS"] = STATUS_LABELS

    # -- pomocné ----------------------------------------------------------
    def running() -> bool:
        return st.ctx.progress.running or st.ctx.lock.locked()

    def render(request: Request, template: str, /, status_code: int = 200, **ctx) -> HTMLResponse:
        flash, st.flash[:] = list(st.flash), []
        ctx.setdefault("refresh", None)
        return templates.TemplateResponse(request, template, {"flash": flash, **ctx},
                                          status_code=status_code)

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def error_text(e: Exception) -> str:
        if isinstance(e, PlexError):
            text = f"Chyba Plexu: {e}"
        elif isinstance(e, SourceError):
            text = f"Databáze knih neodpověděla: {e}"
        else:
            text = f"{type(e).__name__}: {e}"
        lg = st.login
        return redact(text, store.get_setting("token"), getattr(st.plex, "token", None),
                      lg.user_token, *(tok for _n, _u, tok in lg.servers or []))

    @contextmanager
    def exclusive():
        if not st.ctx.lock.acquire(blocking=False):
            raise _Busy
        try:
            yield
        finally:
            st.ctx.lock.release()

    def start_run(write: bool) -> None:
        # Běh se označí jako spuštěný hned, aby přesměrovaný přehled už obnovoval stránku
        # (vlákno si zámek a průběh převezme až za chvíli).
        progress = st.ctx.progress
        progress.done, progress.total, progress.current = 0, 0, "Spouštím…"
        progress.running = True

        def job() -> None:
            try:
                if runner.run_once(st.ctx, write=write) == runner.ALREADY_RUNNING:
                    # zámek drží jiný běh nebo ruční akce; přehled ho pozná podle zámku
                    progress.running, progress.current = False, ""
            except Exception as e:  # běh je už zapsaný jako neúspěšný v tabulce běhů
                log.warning("Běh selhal: %s", error_text(e))

        try:
            st.spawn(job)
        except Exception as e:
            progress.running, progress.current = False, ""
            st.flash.append("Běh se nepodařilo spustit: " + error_text(e))

    def artist_names() -> dict[str, str]:
        ts, names = st.names
        if time.time() - ts < NAMES_TTL:
            return names
        section = store.get_setting("section_key")
        try:
            names = st.plex.artists(section) if section else {}
        except PlexError:
            names = {}
        st.names = (time.time(), names)
        return names

    def display_name(item: Item) -> str:
        if item.kind == "author":
            key = item.book_id.removeprefix("artist:")
            return artist_names().get(key) or f"Autor {key}"
        return item.book_id

    def get_item(item_id: str) -> Item:
        item = store.item(item_id)
        if item is None:
            raise HTTPException(404)
        return item

    # -- průvodce: přihlášení a knihovna -----------------------------------
    @app.middleware("http")
    async def require_setup(request: Request, call_next):
        path = request.url.path
        if path.startswith("/static") or path == "/prihlaseni":
            return await call_next(request)
        if not store.get_setting("token"):
            return redirect("/prihlaseni")
        if path != "/knihovna" and not store.get_setting("section_key"):
            return redirect("/knihovna")
        return await call_next(request)

    # Přidáno po require_setup, takže běží jako první (vnější vrstva).
    @app.middleware("http")
    async def same_origin_post(request: Request, call_next):
        """Ochrana proti CSRF: POST z cizí stránky (Origin/Referer s jiným hostem) odmítnout.

        POST bez Origin i Referer (např. curl, starší prohlížeč) se povolí.
        """
        if request.method == "POST":
            source = request.headers.get("origin") or request.headers.get("referer")
            if source is not None:
                host = (request.headers.get("host") or "").lower()
                if urlsplit(source).netloc.lower() != host:
                    log.warning("Odmítnut POST %s z jiného původu", request.url.path)
                    return render(request, "base.html", status_code=403,
                                  error="Požadavek z jiné stránky byl odmítnut.")
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        texts = {404: "Stránka nebo položka nenalezena.", 405: "Tato akce vyžaduje odeslání formuláře."}
        return render(request, "base.html", status_code=exc.status_code,
                      error=texts.get(exc.status_code, "Chyba požadavku."))

    @app.get("/prihlaseni", response_class=HTMLResponse)
    def login_page(request: Request):
        lg = st.login
        if lg.servers is None and lg.pin is not None and not lg.probing:
            try:
                user_token = st.plex.check_pin(lg.pin[0])
            except PlexError as e:
                user_token, lg.error, lg.pin = None, error_text(e), None
            if user_token:
                lg.pin = None
                lg.user_token = user_token
                lg.probing = True

                def probe(lg=lg, user_token=user_token) -> None:
                    # Zkoušení serverů trvá i desítky sekund; mezitím se stránka obnovuje.
                    try:
                        servers = st.plex.servers(user_token)
                        if servers == []:
                            servers, lg.error = None, "Účet nemá žádný vlastní server Plex."
                    except Exception as e:  # noqa: BLE001 – chyba se ukáže na stránce
                        servers, lg.error = None, error_text(e)
                    lg.servers = servers
                    lg.probing = False

                st.spawn(probe)
        if lg.probing:
            return render(request, "login.html", step="probing", refresh=REFRESH_S)
        error, lg.error = lg.error, None
        if lg.servers is not None:
            servers = [(i, name, url) for i, (name, url, _tok) in enumerate(lg.servers)]
            return render(request, "login.html", step="server", servers=servers, error=error)
        if lg.pin is not None:
            return render(request, "login.html", step="pin",
                          link=plex_auth_url(client_id, lg.pin[1]), refresh=REFRESH_S, error=error)
        return render(request, "login.html", step="start", error=error)

    @app.post("/prihlaseni")
    def login_post(akce: str = Form(...), server: int | None = Form(None)):
        lg = st.login
        if akce == "pin":
            if lg.probing:
                return redirect("/prihlaseni")
            lg.servers = None
            try:
                lg.pin = st.plex.start_pin()
            except PlexError as e:
                lg.pin, lg.error = None, error_text(e)
            return redirect("/prihlaseni")
        if akce == "server" and lg.servers is not None and server is not None \
                and 0 <= server < len(lg.servers):
            _name, url, access_token = lg.servers[server]
            store.set_setting("server_url", url)
            store.set_setting("token", access_token)
            st.plex.connect(url, access_token)
            st.login = _Login()
            st.names = (0.0, {})
            return redirect("/knihovna")
        lg.error = "Neplatná volba, začněte znovu."
        return redirect("/prihlaseni")

    def sections_or_error() -> tuple[list, str | None]:
        try:
            return st.plex.music_sections(), None
        except PlexError as e:
            return [], error_text(e)

    @app.get("/knihovna", response_class=HTMLResponse)
    def section_page(request: Request):
        sections, error = sections_or_error()
        return render(request, "section.html", sections=sections, error=error,
                      current=store.get_setting("section_key"))

    @app.post("/knihovna")
    def section_post(request: Request, section: str = Form(...)):
        sections, error = sections_or_error()
        if section not in {key for key, _t, _p in sections}:
            return render(request, "section.html", status_code=400, sections=sections,
                          current=store.get_setting("section_key"),
                          error=error or "Tato knihovna neexistuje.")
        store.set_setting("section_key", section)
        st.names = (0.0, {})
        st.ensure_scheduler()
        return redirect("/")

    # -- přehled a běh ----------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        counts = {s: 0 for s in STATUSES}
        for it in store.items():
            counts[it.status] = counts.get(it.status, 0) + 1
        try:
            summary = json.loads(store.get_setting("summary") or "{}")
        except ValueError:
            summary = {}
        last = store.last_run()
        if last:
            last = {**last, "started": _fmt_time(last["started_at"]),
                    "finished": _fmt_time(last["finished_at"])}
        busy = running()
        p = st.ctx.progress
        progress = {"done": p.done, "total": p.total, "current": p.current,
                    "pct": int(100 * p.done / p.total) if p.total else 0}
        return render(request, "overview.html", counts=counts, summary=summary,
                      summary_labels=SUMMARY_LABELS, last=last, running=busy,
                      progress=progress, confirmed=store.get_setting("confirmed") == "1",
                      merge_verified=store.get_setting("merge_verified") == "1",
                      refresh=REFRESH_S if busy else None)

    @app.post("/spustit")
    def run_now():
        if running():
            st.flash.append(MSG_BUSY)
        else:
            start_run(write=store.get_setting("confirmed") == "1")
        return redirect("/")

    @app.post("/potvrdit")
    def confirm():
        store.set_setting("confirmed", "1")
        if running():
            st.flash.append("Zápis je povolený; projeví se v příštím běhu. " + MSG_BUSY)
        else:
            start_run(write=True)
        return redirect("/")

    # -- seznamy a položky ------------------------------------------------
    @app.get("/seznam/{status}", response_class=HTMLResponse)
    def item_list(request: Request, status: str):
        if status not in STATUSES:
            raise HTTPException(404)
        rows = [(it, display_name(it)) for it in store.items(status)]
        rows.sort(key=lambda r: r[1].casefold())
        return render(request, "list.html", status=status, rows=rows)

    @app.get("/polozka/{item_id:path}", response_class=HTMLResponse)
    def item_page(request: Request, item_id: str):
        item = get_item(item_id)
        try:
            candidates = json.loads(item.candidates_json or "[]")
        except ValueError:
            candidates = []
        # slabé shody jen pletou (např. „Domácí rádce“ k „Domácímu pacientovi“)
        candidates = [c for c in candidates if float(c.get("score") or 0) >= MIN_SHOWN_SCORE]
        name = display_name(item)
        query = name if item.kind == "author" else item.book_id.rsplit("/", 1)[-1]
        return render(request, "item.html", item=item, name=name, candidates=candidates,
                      query=query, can_revert=bool(item.originals_json),
                      updated=_fmt_time(item.updated_at))

    @app.get("/obal")
    def cover_proxy(u: str):
        """Obrázek z Databáze knih přes pomocníka (web nedovolí vkládat obrázky na cizí stránky)."""
        parts = urlsplit(u)
        if parts.scheme != "https" or parts.hostname not in COVER_HOSTS:
            raise HTTPException(404)
        cached = covers.get(u)
        if cached is None:
            try:
                r = cover_http.get(u, headers={"User-Agent": BROWSER_UA,
                                               "Referer": "https://www.databazeknih.cz/"})
            except httpx.HTTPError:
                raise HTTPException(404) from None
            ctype = r.headers.get("content-type", "")
            if r.status_code != 200 or not ctype.startswith("image/"):
                raise HTTPException(404)
            cached = (ctype, r.content)
            if len(covers) > 300:
                covers.clear()
            covers[u] = cached
        return Response(cached[1], media_type=cached[0],
                        headers={"Cache-Control": "public, max-age=86400"})

    @app.post("/polozka/{item_id:path}/pouzit")
    def use(request: Request, item_id: str, url: str = Form(...)):
        item = get_item(item_id)
        known = {c.get("url") for c in json.loads(item.candidates_json or "[]")}
        if url not in known:
            st.flash.append("Neplatný kandidát; vyberte ze seznamu.")
            return item_page_with_status(request, item_id, 400)
        try:
            with exclusive():
                if item.kind == "author":
                    detail = st.dbk.author(url)
                    apply.apply_author(item_id.removeprefix("artist:"), detail, st.plex, store,
                                       manual=True)
                else:
                    detail = st.dbk.book(url)
                    state = runner.book_state(st.ctx, item_id)
                    if state is None:
                        st.flash.append("Kniha už v Plexu není.")
                    else:
                        apply.apply_book(state, detail, st.plex, store,
                                         allow_merge=runner.merges_allowed(store),
                                         manual=True)
                        if not store.item(item_id).manual:
                            st.flash.append(store.item(item_id).message or "Nezapsáno.")
        except _Busy:
            st.flash.append(MSG_BUSY)
        except (PlexError, SourceError, RuntimeError, ValueError) as e:
            st.flash.append(error_text(e))
        return redirect(_item_url(item_id))

    def item_page_with_status(request: Request, item_id: str, code: int) -> HTMLResponse:
        r = item_page(request, item_id)
        r.status_code = code
        return r

    @app.post("/polozka/{item_id:path}/preskocit")
    def skip(item_id: str):
        item = get_item(item_id)
        item.status = "preskoceno"
        item.updated_at = time.time()
        store.upsert_item(item)
        return redirect(_item_url(item_id))

    @app.post("/polozka/{item_id:path}/hledat")
    def search(item_id: str, q: str = Form("")):
        item = get_item(item_id)
        q = q.strip()
        if not q:
            st.flash.append("Zadejte, co hledat.")
            return redirect(_item_url(item_id))
        try:
            if item.kind == "author":
                found = st.dbk.search_authors(q)
            else:
                found = st.dbk.search_books(q, None)
        except SourceError as e:
            st.flash.append(error_text(e))
            return redirect(_item_url(item_id))
        current = store.item(item_id) or item
        current.candidates_json = json.dumps([asdict(c) for c in found[:runner.MAX_CANDIDATES]],
                                             ensure_ascii=False)
        current.updated_at = time.time()
        store.upsert_item(current)
        if not found:
            st.flash.append("Nic nenalezeno.")
        return redirect(_item_url(item_id))

    @app.post("/polozka/{item_id:path}/vratit")
    def revert(item_id: str):
        item = get_item(item_id)
        if not item.originals_json:
            st.flash.append("Není co vracet.")
            return redirect(_item_url(item_id))
        try:
            with exclusive():
                apply.revert(item_id, st.plex, store)
        except _Busy:
            st.flash.append(MSG_BUSY)
        except (PlexError, RuntimeError) as e:
            st.flash.append(error_text(e))
        return redirect(_item_url(item_id))

    return app
