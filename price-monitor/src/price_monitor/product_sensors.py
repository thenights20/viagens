from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup

from .signal_history import STORES, host_of, iso, merge_signals, store_for, timestamp, web_url
from .utils import advertised_prices


SOURCES_PATH = Path(__file__).resolve().parents[2] / "sensor-sources.json"
HEADERS = {"User-Agent": "Viagens-Ofertas/1.0", "Accept-Language": "pt-BR,pt;q=0.9"}
SKIP_LINKS = ("t.me", "telegram.org", "whatsapp.com", "whatsapp.net", "instagram.com")
COUPON_WORDS = {"CUPOM", "DESCONTO", "EXCLUSIVO", "EXCLUSIVA", "ABAIXO", "ANUNCIO", "FRETE", "ATIVO", "VALIDO", "APLICADO"}


def _coupon(text: str) -> str | None:
    for pattern in (r"(?i:\bcupom\b(?:\s+de\s+desconto)?\s*[:=]?\s*)[`'\"“]*([A-Z0-9][A-Z0-9_-]{3,30})\b",
                    r"`([A-Z0-9][A-Z0-9_-]{3,30})`", r":\s*\n\s*([A-Z0-9][A-Z0-9_-]{3,30})(?=\s*(?:\n|$))"):
        if "cupom" in text.lower():
            for match in re.finditer(pattern, text):
                if match[1] not in COUPON_WORDS:
                    return match[1]
    return None


def _product_link(links: list[str]) -> str:
    candidates = []
    for link in links:
        url = web_url(link)
        host = host_of(url)
        if not url or any(host == s or host.endswith("." + s) for s in SKIP_LINKS):
            continue
        if "/grupos" in url or "carrd.co" == host or host.endswith(".carrd.co"):
            continue
        if store_for(url) in STORES.values():
            return url
        candidates.append(url)
    return candidates[0] if candidates else ""


def _text(block) -> str:
    for br in block.find_all("br"):
        br.replace_with("\n")
    for tag in block.find_all(["p", "div", "li"]):
        tag.append("\n")
    for code in block.find_all("code"):
        code.replace_with("`" + code.get_text(strip=True) + "`")
    return "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in block.get_text().splitlines() if line.strip())


def _title(text: str) -> str:
    lines = [l.strip().lstrip("\u2060") for l in text.splitlines() if l.strip()]
    for line in lines:
        if line.startswith("•"):
            return line.lstrip("• \u2060")[:300]
    for line in lines:
        clean = re.sub(r"^[^\w]+", "", line).strip()
        if len(clean) >= 6 and not re.match(r"(?i)^(?:R\$|pre[çc]o\s*:|resgate|link\b|frete\b|https?:)", clean):
            return re.sub(r"(?i)^bug\s*[-:]\s*", "", clean)[:300]
    return ""


def _signal(name, text, title, post_url, links, published_at, now):
    if not web_url(post_url) or not title:
        return None
    price, original = advertised_prices(text)
    coupon = _coupon(text)
    mentions_coupon = bool(re.search(r"\bcupons?\b|\bcupom\b", text, re.I))
    if price is None and not (coupon or mentions_coupon):
        return None
    url = _product_link(links) or post_url
    return {
        "source": name, "title": title[:300], "text": text[:1800],
        "price": price, "original_price": original, "currency": "BRL" if price is not None else None,
        "coupon": coupon, "kind": "coupon" if price is None else "product",
        "external_bug": bool(re.search(r"\bBUG\b", text, re.I)), "url": url, "post_url": post_url,
        "store_hint": store_for(url, text), "published_at": published_at, "collected_at": iso(now),
    }


def telegram_rows(content: bytes, name: str, now: datetime) -> list[dict]:
    page = BeautifulSoup(content, "html.parser", from_encoding="utf-8")
    messages = page.select(".tgme_widget_message[data-post]")
    if not messages and not page.select_one(".tgme_channel_info_header"):
        raise ValueError("O canal não disponibilizou uma prévia pública.")
    rows = []
    for message in messages:
        block = message.select_one(".tgme_widget_message_text")
        if not block:
            continue
        post_id = str(message.get("data-post", ""))
        if not re.fullmatch(r"[\w]+/\d+", post_id):
            continue
        links = [a["href"] for a in block.select("a[href]")]
        text = _text(block)
        dt = message.select_one("time[datetime]")
        row = _signal(name, text, _title(text), "https://t.me/" + post_id, links,
                      dt.get("datetime") if dt else None, now)
        if row:
            rows.append(row)
    return rows


def rss_rows(content: bytes, name: str, now: datetime) -> list[dict]:
    root = ET.fromstring(content)
    if root.tag.split("}")[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("O endereço não retornou um feed RSS ou Atom.")
    rows = []
    entries = root.findall(".//{*}item") + root.findall("{*}entry")
    for item in entries[:100]:
        title = item.findtext("{*}title") or ""
        summary = item.findtext("{*}description") or item.findtext("{*}summary") or item.findtext("{*}content") or ""
        block = BeautifulSoup(summary, "html.parser")
        url = item.findtext("{*}link") or next((a.get("href") for a in item.findall("{*}link")
                                               if a.get("rel", "alternate") == "alternate" and a.get("href")), "")
        links = [a["href"] for a in block.select("a[href]")]
        text = title + "\n" + _text(block)
        value = item.findtext("{*}pubDate") or item.findtext("{*}published") or item.findtext("{*}updated")
        stamp = timestamp(value)
        if not stamp and value:
            try:
                stamp = parsedate_to_datetime(value)
                if stamp.tzinfo is None:
                    stamp = None
            except (ValueError, TypeError, OverflowError):
                pass
        row = _signal(name, text, title, url, links, iso(stamp) if stamp else None, now)
        if row:
            rows.append(row)
    return rows


def _collect(source: dict, now: datetime) -> tuple[list[dict], dict]:
    url = source["url"]
    info = {"ok": False, "items": 0, "url": url}
    try:
        reader = {"telegram": telegram_rows, "rss": rss_rows}[source["type"]]
        with requests.get(url, headers=HEADERS, timeout=(5, 15), stream=True) as response:
            info["status"] = response.status_code
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(64 * 1024):
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise ValueError("A resposta excedeu o tamanho suportado.")
        rows = reader(bytes(data), source["name"], now)
        info.update(ok=True, items=len(rows), message="Fonte consultada")
        return rows, info
    except (requests.RequestException, ValueError, ET.ParseError, KeyError) as exc:
        info["message"] = str(exc)[:240]
        return [], info


def build_sensor_feed(previous: dict | None = None, *, sources=None, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    if sources is None:
        sources = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    active = [s for s in sources if s.get("enabled", True)]
    health, incoming = {}, []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [(s["name"], pool.submit(_collect, s, now)) for s in active]
        for name, job in jobs:
            rows, health[name] = job.result()
            incoming.extend(rows)

    previous = previous or {}
    prior = []
    for row in previous.get("signals", []):
        if row.get("source") not in health:
            continue
        if not row.get("offer_key"):  # Preços legados podiam ser parcelas ou limites de cupom.
            row = _signal(row["source"], row.get("text", ""), row.get("title", ""), row.get("post_url", ""),
                          [row.get("url", "")], row.get("published_at") or row.get("collected_at"), now)
        if row:
            prior.append(row)
    signals = merge_signals(incoming, prior, now)
    return {
        "version": "0.2.0", "generated_at": iso(now), "sources": health,
        "signal_count": len(signals), "product_count": sum(r["kind"] == "product" for r in signals),
        "coupon_count": sum(bool(r["coupon"]) or r["kind"] == "coupon" for r in signals),
        "bug_marked_count": sum(r["external_bug"] for r in signals), "signals": signals,
    }
