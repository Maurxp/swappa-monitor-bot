"""Scraper de Swappa con Playwright (reemplaza a undetected-chromedriver).

Mejoras frente a la versión anterior:
- Un solo navegador persistente reutilizado entre revisiones (antes se abría Chrome en cada una).
- Perfil persistente: cookies (incluida la verificación anti-bot) sobreviven entre ejecuciones.
- Extracción sin depender de clases CSS: se localizan los anuncios por su código (LABJ77478),
  se sube por el DOM hasta la "tarjeta" que contiene solo ese código y se lee su texto.
- Además se interceptan las respuestas JSON de swappa.com y el JSON embebido (JSON-LD, etc.).
  Si Swappa carga los anuncios por API interna, ese JSON es la fuente más estable.
- Expande los grupos de anuncios "colapsados" del rediseño en tarjetas.
- Si existe `patchright` (fork de Playwright más difícil de detectar) se usa automáticamente.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .config import Settings
from .models import Listing, ScrapeResult
from .parsing import listing_from_card, listings_from_json, merge_listings, parse_showing

log = logging.getLogger(__name__)

BLOCK_TITLE_RE = re.compile(r"just a moment|attention required|access denied|verify you are human|un momento", re.I)
BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
TRANSIENT_NET_RE = re.compile(r"ERR_(NETWORK_CHANGED|CONNECTION_RESET|CONNECTION_CLOSED|INTERNET_DISCONNECTED|"
                              r"NAME_NOT_RESOLVED|NETWORK_IO_SUSPENDED|TIMED_OUT|EMPTY_RESPONSE)")
# Con pocos recursos (Heroku) solo se cargan swappa.com, Cloudflare (su verificación anti-bot) y CDNs comunes:
# anuncios, analítica e iframes de terceros multiplican la memoria de Chrome y no aportan nada al scraping.
ALLOWED_HOST_SUFFIXES = ("swappa.com", "cloudflare.com", "jsdelivr.net", "jquery.com", "unpkg.com",
                         "googleapis.com", "gstatic.com")

# Se ejecuta dentro de la página. Devuelve las tarjetas encontradas sin asumir nombres de clases.
EXTRACT_JS = r"""
() => {
  const CODE = /\bL[A-Z]{3}\d{5}\b/g;
  const cache = new Map();
  const codesIn = (el) => {
    if (cache.has(el)) return cache.get(el);
    const s = new Set();
    cache.set(el, s);
    const add = (v) => { if (v) for (const m of String(v).matchAll(CODE)) s.add(m[0]); };
    add(el.textContent);
    if (el.getAttribute) { add(el.getAttribute('href')); for (const a of el.attributes || []) if (a.name.startsWith('data-')) add(a.value); }
    for (const a of el.querySelectorAll ? el.querySelectorAll('a[href], [data-code], [data-listing], [data-listing-code], [data-id], [data-href]') : []) {
      add(a.getAttribute('href')); add(a.getAttribute('data-code')); add(a.getAttribute('data-listing'));
      add(a.getAttribute('data-listing-code')); add(a.getAttribute('data-id')); add(a.getAttribute('data-href'));
    }
    return s;
  };

  // 1) Elementos "ancla" que referencian un código de anuncio.
  const anchors = [];
  for (const el of document.querySelectorAll('a[href], [data-code], [data-listing], [data-listing-code], [data-id], [data-href]')) {
    const v = [el.getAttribute('href'), el.getAttribute('data-code'), el.getAttribute('data-listing'),
               el.getAttribute('data-listing-code'), el.getAttribute('data-id'), el.getAttribute('data-href')].join(' ');
    const m = v.match(/\bL[A-Z]{3}\d{5}\b/);
    if (m) anchors.push([el, m[0]]);
  }
  // 2) Códigos visibles como texto.
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const m = node.nodeValue && node.nodeValue.match(/\bL[A-Z]{3}\d{5}\b/);
    if (m && node.parentElement) anchors.push([node.parentElement, m[0]]);
  }

  // Textos de `root` que no pertenecen a OTRO anuncio (sirve para tarjetas que agrupan sub-anuncios).
  const segmentsOf = (root, code) => {
    const out = [];
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let n;
    outer: while ((n = w.nextNode())) {
      const t = (n.nodeValue || '').trim();
      if (!t || !n.parentElement || n.parentElement.closest('script, style, noscript, template')) continue;
      let a = n.parentElement;
      while (a && a !== root) {
        const cs = codesIn(a);
        if (cs.size && !cs.has(code)) continue outer;
        a = a.parentElement;
      }
      out.push(t);
      if (out.length >= 120) break;
    }
    return out;
  };

  // Ventas ya cerradas ("Sampling of recent ... sales", enlaces "View Sold Listing"): no son anuncios activos.
  const isSold = (el) => {
    if (el.closest('[title*="sold" i]')) return true;
    const table = el.closest('table');
    const cap = table && table.querySelector('caption');
    return !!(cap && /\b(sales|sold)\b/i.test(cap.textContent || ''));
  };

  const cards = [];
  const done = new Set();
  for (const [el, code] of anchors) {
    if (el.closest('nav, header, footer, script, style, noscript, template')) continue;
    if (isSold(el)) continue;
    let card = el;
    let stop = null;
    while (card.parentElement && card.parentElement !== document.body) {
      const p = card.parentElement;
      if (codesIn(p).size > 1 || (p.textContent || '').length > 6000) { stop = p; break; }
      card = p;
    }
    const key = code + '|' + (card.textContent || '').length;
    if (done.has(key)) continue;
    done.add(key);
    let parts = segmentsOf(card, code);
    let text = (card.innerText || '').trim() || parts.join('\n');
    let grouped = false;
    // Tarjeta "grupo": el anuncio principal comparte contenedor con sus sub-anuncios.
    if (!/\$\s?\d/.test(text) && stop && (stop.textContent || '').length < 20000) {
      const more = segmentsOf(stop, code);
      if (more.some(t => /\$\s?\d/.test(t))) { parts = more; text = more.join('\n'); grouped = true; }
    }

    // Elementos de `root` que no pertenecen a otro anuncio.
    const own = (root, sel) => [...root.querySelectorAll(sel)].filter(e => {
      for (let a = e; a && a !== root; a = a.parentElement) { const cs = codesIn(a); if (cs.size && !cs.has(code)) return false; }
      return true;
    });
    const root = grouped ? stop : card;
    const itemprops = {};
    for (const ip of own(root, '[itemprop]')) {
      const name = ip.getAttribute('itemprop');
      const val = ip.getAttribute('content') || ip.getAttribute('href') || (ip.textContent || '').trim();
      if (name && val && !(name in itemprops)) itemprops[name] = val;
    }
    let title = '';
    for (const h of own(root, 'h1, h2, h3, h4, h5, [class*="title" i], [class*="headline" i], a[href*="/listing/"]')) {
      const t = (h.textContent || '').trim().replace(/\s+/g, ' ');
      if (t && t.length < 200 && / [-–—] /.test(t)) { title = t; break; }
    }
    let seller = '';
    let sEl = null;  // por prioridad (querySelectorAll devuelve en orden del documento, no del selector)
    for (const sel of ['a[href*="/user/"]', 'a[href*="/seller/"]', 'a[href*="/u/"]', '[class*="seller" i] a',
                       '[class*="seller" i] span', '[class*="seller" i]']) {
      sEl = own(root, sel)[0];
      if (sEl) break;
    }
    if (sEl) seller = ((sEl.innerText || sEl.textContent || '').trim().split('\n')[0] || '').trim();
    const linkEl = own(root, 'a[href*="/listing/"]')[0];
    cards.push({
      code,
      href: linkEl ? linkEl.getAttribute('href') : (el.getAttribute && el.getAttribute('href')) || '',
      text, parts, title, seller, itemprops,
    });
  }

  const scripts = [];
  for (const s of document.querySelectorAll('script[type="application/ld+json"], script[type="application/json"], script#__NEXT_DATA__')) {
    const t = s.textContent || '';
    if (t.length < 3_000_000) scripts.push(t);
  }
  const body = document.body ? document.body.innerText : '';
  const showing = (body.match(/Showing\s+[\d,]+\s*[-–]\s*[\d,]+\s+of\s+[\d,]+/i) || [''])[0];
  return { cards, scripts, showing, title: document.title, bodyLength: body.length };
}
"""

EXPAND_GROUPS_JS = r"""
() => {
  const re = /^\s*(\+\s*\d+\s*more|(show|view|see)\s+(\d+\s+)?(more|all|similar|other)|expand|\d+\s+more\s+(like|from))/i;
  let n = 0;
  for (const el of document.querySelectorAll('button, [role="button"], summary, a')) {
    const t = (el.innerText || '').trim();
    if (!t || t.length > 40 || !re.test(t)) continue;
    if (el.closest('nav, header, footer, form')) continue;
    if (el.tagName === 'A') { const h = el.getAttribute('href') || ''; if (h && !h.startsWith('#') && !h.startsWith('javascript')) continue; }
    try { el.click(); n++; } catch (e) {}
    if (n >= 40) break;
  }
  return n;
}
"""


def page_url(base: str, page: int) -> str:
    if page <= 1:
        return base
    parts = urlparse(base)
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    q.append(("page", str(page)))
    return urlunparse(parts._replace(query=urlencode(q)))


AUTO_MAX_PAGES = 10      # tope de páginas en modo automático (50 anuncios por página)
DEFAULT_PAGES = 3        # sin precio máximo o con otro orden no se puede saber cuándo parar


def fetch_plan(url: str, pages: int, max_price: float | None) -> tuple[str, int, float | None]:
    """Qué URL cargar, cuántas páginas como máximo y a partir de qué precio dejar de paginar.

    Automático (pages=0) con precio máximo: se ordena por precio ascendente (sort=price_low, sin tocar la URL
    guardada) y se pasan páginas hasta ver un anuncio más caro que el máximo, con un tope de AUTO_MAX_PAGES.
    Así una alerta con varias condiciones (Good + Mint) no se queda corta.
    """
    parts = urlparse(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    sort = next((v for k, v in query if k == "sort"), None)
    if max_price is not None and sort is None:
        query.append(("sort", "price_low"))
        url, sort = urlunparse(parts._replace(query=urlencode(query))), "price_low"
    sorted_by_price = sort == "price_low"
    stop = max_price if (sorted_by_price and max_price is not None) else None
    if pages:
        return url, pages, stop
    return url, (AUTO_MAX_PAGES if stop is not None else DEFAULT_PAGES), stop


def normalize_swappa_url(url: str) -> str:
    url = url.strip().strip("<>")
    if not url.startswith("http"):
        url = "https://" + url.lstrip("/")
    parts = urlparse(url)
    if not parts.netloc.endswith("swappa.com"):
        raise ValueError("La URL tiene que ser de swappa.com, por ejemplo: https://swappa.com/listings/apple-iphone-15")
    return url


class BlockedError(RuntimeError):
    pass


class SwappaScraper:
    def __init__(self, settings: Settings):
        self.s = settings
        self._pw = None
        self._ctx = None
        self._ua: str | None = None
        self._lock = asyncio.Lock()
        self.engine = "playwright"
        # Varias alertas con la misma URL (p. ej. Good y Mint, o chats distintos) comparten la descarga.
        self._cache: dict[tuple[str, int], tuple[float, ScrapeResult]] = {}
        self.cache_ttl_s = 240

    async def start(self) -> None:
        if self._ctx is not None:
            return
        if self._pw is None:
            try:
                from patchright.async_api import async_playwright  # type: ignore
                self.engine = "patchright"
            except ImportError:
                from playwright.async_api import async_playwright
            self._pw = await async_playwright().start()
        self._ctx = await self._launch(user_agent=self._ua)
        # El Chromium headless se delata en el User-Agent ("HeadlessChrome"): lo corregimos.
        page = await self._ctx.new_page()
        ua = await page.evaluate("navigator.userAgent")
        await page.close()
        if "Headless" in ua:
            await self._ctx.close()
            self._ua = ua.replace("HeadlessChrome", "Chrome")
            self._ctx = await self._launch(user_agent=self._ua)
        await self._ctx.route("**/*", self._route)
        log.info("Navegador listo (%s, headless=%s)", self.engine, self.s.headless)

    async def _launch(self, user_agent: str | None = None):
        assert self._pw is not None
        self.s.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = dict(
            user_data_dir=str(self.s.browser_profile_dir),
            headless=self.s.headless,
            locale="en-US",
            timezone_id="America/New_York",
            viewport={"width": 1366, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
        )
        if self.s.low_resources:
            # Dyno Basic de Heroku: 512 MB y límite de hilos/procesos. Menos procesos de Chrome.
            # Ojo: --disable-site-isolation-trials / --disable-features=site-per-process,... hacen que la
            # verificación de Cloudflare falle (probado). La memoria se controla filtrando terceros y reciclando.
            kwargs["args"] += ["--disable-gpu", "--renderer-process-limit=2", "--disable-extensions",
                               "--disable-background-networking", "--disable-component-update",
                               "--no-first-run", "--mute-audio", "--js-flags=--max-old-space-size=256"]
        if user_agent:
            kwargs["user_agent"] = user_agent
        if self.s.chrome_path:
            kwargs["executable_path"] = self.s.chrome_path
        elif self.s.browser_channel:
            kwargs["channel"] = self.s.browser_channel
        if self.s.proxy:
            kwargs["proxy"] = {"server": self.s.proxy}
        return await self._pw.chromium.launch_persistent_context(**kwargs)

    async def _route(self, route) -> None:
        req = route.request
        if req.resource_type in BLOCKED_RESOURCE_TYPES:
            await route.abort()
            return
        if self.s.low_resources and req.url.startswith("http"):
            host = urlparse(req.url).hostname or ""
            if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOST_SUFFIXES):
                await route.abort()
                return
        await route.continue_()

    async def _recycle(self) -> None:
        """Cierra el navegador (no Playwright) para liberar la memoria que Chrome va acumulando.
        El perfil en disco conserva las cookies; el siguiente fetch lo vuelve a abrir."""
        if self._ctx is not None:
            try:
                await self._ctx.close()
            finally:
                self._ctx = None

    async def close(self) -> None:
        if self._ctx is not None:
            await self._ctx.close()
            self._ctx = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None

    async def __aenter__(self) -> "SwappaScraper":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # ------------------------------------------------------------------ una página
    async def _load_page(self, url: str, keep_html: bool = False) -> dict[str, Any]:
        assert self._ctx is not None
        page = await self._ctx.new_page()
        responses: list[Any] = []

        def on_response(resp) -> None:
            ctype = resp.headers.get("content-type", "")
            if "swappa.com" in resp.url and "json" in ctype:
                responses.append(resp)

        page.on("response", on_response)
        try:
            for attempt in range(1, 4):
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                    break
                except Exception as e:  # cortes de red al arrancar el dyno, resets puntuales...
                    if attempt == 3 or not TRANSIENT_NET_RE.search(str(e)):
                        raise
                    log.info("Error de red transitorio (%s); reintento %d/2", TRANSIENT_NET_RE.search(str(e))[0],
                             attempt)
                    await asyncio.sleep(3 * attempt)

            # Página de verificación anti-bot: esperamos a que se resuelva sola.
            deadline = time.monotonic() + 30
            while BLOCK_TITLE_RE.search(await page.title() or "") and time.monotonic() < deadline:
                await page.wait_for_timeout(1500)
            if BLOCK_TITLE_RE.search(await page.title() or ""):
                raise BlockedError(f"Swappa mostró una verificación anti-bot en {url}")

            try:
                await page.wait_for_function(
                    r"""() => /\bL[A-Z]{3}\d{5}\b/.test(document.documentElement.innerHTML)
                              || /Showing\s+\d|No listings|no results/i.test(document.body.innerText)""",
                    timeout=20_000,
                )
            except Exception:
                log.info("No aparecieron anuncios en %s (puede que no haya resultados)", url)

            for _ in range(6):  # carga diferida al hacer scroll
                await page.evaluate("window.scrollBy(0, window.innerHeight * 2)")
                await page.wait_for_timeout(350)
            expanded = await page.evaluate(EXPAND_GROUPS_JS)
            if expanded:
                log.info("Expandidos %d grupos de anuncios", expanded)
                await page.wait_for_timeout(1500)

            data = await page.evaluate(EXTRACT_JS)
            json_bodies = []
            for r in responses:
                try:
                    json_bodies.append(await r.json())
                except Exception:
                    pass
            data["json_bodies"] = json_bodies
            if keep_html:
                data["html"] = await page.content()
                data["png"] = await page.screenshot(full_page=True)
            return data
        finally:
            await page.close()

    @staticmethod
    def _listings_from_data(data: dict[str, Any]) -> list[Listing]:
        dom = [l for l in (listing_from_card(c) for c in data.get("cards", [])) if l]
        js: list[Listing] = []
        for body in data.get("json_bodies", []):
            js.extend(listings_from_json(body))
        for raw in data.get("scripts", []):
            try:
                js.extend(listings_from_json(json.loads(raw)))
            except (ValueError, TypeError):
                continue
        dom = merge_listings(dom, [])  # colapsa duplicados del propio DOM
        return merge_listings(dom, js) if dom else merge_listings(js, [])

    # ------------------------------------------------------------------ API pública
    async def fetch(self, url: str, max_pages: int = 3, use_cache: bool = True,
                    stop_above: float | None = None) -> ScrapeResult:
        """stop_above: con la URL ordenada por precio ascendente (sort=price_low), deja de pasar páginas
        en cuanto aparece un anuncio más caro que ese precio (el resto también lo será)."""
        if not re.search(r"[?&]sort=price_low\b", url):
            stop_above = None
        key = (url, max_pages, stop_above)
        async with self._lock:  # una sola navegación a la vez: tráfico mínimo hacia Swappa
            hit = self._cache.get(key)
            if use_cache and hit and time.monotonic() - hit[0] < self.cache_ttl_s:
                log.info("Usando resultado reciente de %s", url)
                return copy.deepcopy(hit[1])
            await self.start()  # dentro del candado: tras reciclar, nunca dos navegadores sobre el mismo perfil
            try:
                res = await self._fetch_uncached(url, max_pages, stop_above)
            finally:
                if self.s.low_resources:
                    await self._recycle()
            now = time.monotonic()
            self._cache = {k: v for k, v in self._cache.items() if now - v[0] < self.cache_ttl_s}
            self._cache[key] = (now, res)
            return copy.deepcopy(res)

    async def _fetch_uncached(self, url: str, max_pages: int, stop_above: float | None = None) -> ScrapeResult:
        all_listings: list[Listing] = []
        seen: set[str] = set()
        total = None
        title = ""
        pages_loaded = 0
        for n in range(1, max(1, max_pages) + 1):
            if n > 1:
                await asyncio.sleep(random.uniform(*self.s.page_delay_s))
            purl = page_url(url, n)
            log.info("Revisando %s", purl)
            data = await self._load_page(purl)
            pages_loaded += 1
            title = title or data.get("title", "")
            listings = self._listings_from_data(data)
            new = [l for l in listings if l.code not in seen]
            seen.update(l.code for l in new)
            all_listings.extend(new)
            showing = parse_showing(data.get("showing", ""))
            if showing:
                total = showing[1]
                if showing[0] >= showing[1]:
                    break
            if not new:
                break
            # Orden ascendente: si los últimos anuncios de la página ya superan el máximo, las siguientes también.
            # (Se miran los últimos y no "alguno": un destacado caro arriba no debe cortar la búsqueda.)
            tail = [l.price for l in new if l.price][-5:]
            if stop_above is not None and tail and min(tail) > stop_above:
                log.info("Página %d ya supera $%s (orden por precio): no hace falta seguir", n, stop_above)
                break
        return ScrapeResult(listings=all_listings, pages_loaded=pages_loaded,
                            total_reported=total, page_title=title)

    async def debug_dump(self, url: str, out_dir: Path) -> dict[str, Any]:
        """Guarda HTML, captura, JSON interceptado y lo que se extrajo. Para ajustar el parser."""
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        async with self._lock:
            await self.start()
            try:
                data = await self._load_page(url, keep_html=True)
            finally:
                if self.s.low_resources:
                    await self._recycle()
        listings = self._listings_from_data(data)
        files = {
            "html": out_dir / f"{stamp}-page.html",
            "png": out_dir / f"{stamp}-page.png",
            "extract": out_dir / f"{stamp}-extract.json",
        }
        files["html"].write_text(data.pop("html"), encoding="utf-8")
        files["png"].write_bytes(data.pop("png"))
        files["extract"].write_text(json.dumps({
            "url": url, "engine": self.engine, "title": data.get("title"), "showing": data.get("showing"),
            "cards_found": len(data.get("cards", [])), "json_responses": len(data.get("json_bodies", [])),
            "listings": [l.to_dict() for l in listings], "raw_cards": data.get("cards", [])[:20],
            "json_bodies": data.get("json_bodies", [])[:10],
        }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return {"listings": listings, "files": files, "data": data}
