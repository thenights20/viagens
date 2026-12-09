from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .utils import normalize_text


STORES = {
    "amazon.com.br": "Amazon Brasil", "amzn.to": "Amazon Brasil",
    "mercadolivre.com.br": "Mercado Livre", "mercadolivre.com": "Mercado Livre", "meli.la": "Mercado Livre",
    "shopee.com.br": "Shopee", "shope.ee": "Shopee",
    "magazineluiza.com.br": "Magalu", "magalu.com": "Magalu",
    "kabum.com.br": "KaBuM!", "pichau.com.br": "Pichau", "terabyteshop.com.br": "TerabyteShop",
    "casasbahia.com.br": "Casas Bahia", "netshoes.com.br": "Netshoes", "aliexpress.com": "AliExpress",
}
TRACKING = {"tag", "ref", "ref_", "fbclid", "gclid", "matt_word", "matt_tool", "utm_source"}
SHORT_DOMAINS = {"amzn.to", "meli.la", "shope.ee", "s.shopee.com.br", "pechin.co", "promoby.me",
                 "divulgador.magalu.com", "tidd.ly", "lapromotion.com.br"}
WINDOW = timedelta(hours=24)


def web_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        if parts.scheme == "https" and parts.hostname and parts.port in (None, 443) and not parts.username and not parts.password:
            return parts.geturl()
    except (AttributeError, ValueError):
        pass
    return ""


def host_of(url: str) -> str:
    return (urlsplit(web_url(url)).hostname or "").removeprefix("www.")


def store_for(url: str, text: str = "") -> str:
    host = host_of(url)
    for domain, name in STORES.items():
        if host == domain or host.endswith("." + domain):
            return name
    match = re.search(r"\b(?:achado|vendido por|n[ao])\s+(mercado livre|amazon|magalu|magazine luiza|shopee|netshoes|kabum|pichau)\b", text, re.I)
    if match:
        name = normalize_text(match[1])
        aliases = {"magazine luiza": "Magalu", "amazon": "Amazon Brasil", "kabum": "KaBuM!"}
        return aliases.get(name, name.title())
    return host or "link externo"


def canonical_url(url: str) -> str:
    url = web_url(url)
    if not url:
        return ""
    p = urlsplit(url)
    host = (p.hostname or "").removeprefix("www.")
    path = p.path.rstrip("/") or "/"
    if host == "amazon.com.br":
        asin = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", path, re.I)
        if asin:
            path = "/dp/" + asin[1].upper()
        path = path.split("/ref=")[0]
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if k.lower() not in TRACKING and not k.lower().startswith(("utm_", "matt_"))]
    # Mercado Livre também identifica variações por campos no fragmento.
    fragment = urlencode([(k, v) for k, v in parse_qsl(p.fragment)
                          if "variation" in k.lower() or "seller" in k.lower()])
    return urlunsplit(("https", host, path, urlencode(sorted(params)), fragment))


def timestamp(value: str | None) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def iso(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def identities(row: dict) -> tuple[str, str]:
    url = canonical_url(row.get("url") or row.get("post_url") or "")
    store = row.get("store_hint")
    title = normalize_text(row.get("title", ""))
    if row.get("kind") == "coupon":
        code = row.get("coupon")
        if code and store in STORES.values():
            return f"coupon:{store}:{code}", ""
        return "coupon:" + (url or row["post_url"]), ""
    host = host_of(url)
    alias = f"title:{store}:{title}" if store in STORES.values() and len(title.split()) >= 4 else ""
    is_short = any(host == d or host.endswith("." + d) for d in SHORT_DOMAINS)
    if not is_short and host != "t.me" and store_for(url) in STORES.values() and urlsplit(url).path.strip("/"):
        return "url:" + url, alias
    return "", alias or "url:" + (url or row["post_url"])


def merge_signals(incoming: list[dict], previous: list[dict], now: datetime) -> list[dict]:
    """Uma linha por oferta. A publicação mais recente determina o preço disponível."""
    cutoff = now - WINDOW
    known_posts = {}
    for row in previous:
        for ref in row.get("publications") or [row]:
            known_posts[ref.get("post_url")] = ref.get("published_at") or row.get("collected_at")

    grouped = defaultdict(list)
    direct_by_alias = defaultdict(set)
    aliases_by_url = defaultdict(set)
    entries = []
    for is_new, rows in ((False, previous), (True, incoming)):
        for row in rows:
            stamp = timestamp(row.get("published_at") or known_posts.get(row.get("post_url")) or row.get("collected_at"))
            if not stamp or not cutoff <= stamp <= now + timedelta(minutes=5):
                continue
            direct, alias = identities(row)
            if not is_new and str(row.get("offer_key", "")).startswith("url:") and alias.startswith("title:"):
                direct = row["offer_key"]
            if direct and alias:
                direct_by_alias[alias].add(direct)
            if alias.startswith("title:"):
                aliases_by_url[canonical_url(row["url"])].add(alias)
            entries.append((direct, alias, stamp, is_new, row))

    for direct, alias, stamp, is_new, row in entries:
        aliases = aliases_by_url.get(canonical_url(row["url"]), set()) if alias.startswith(("title:", "url:")) else set()
        matches = set().union(*(direct_by_alias.get(a, set()) for a in aliases | {alias}))
        if not direct and len(aliases) > 1:
            alias = min(aliases)
        key = direct or (next(iter(matches)) if len(matches) == 1 else alias)
        grouped[key].append((stamp, is_new, row))

    result = []
    for key, observations in grouped.items():
        observations.sort(key=lambda x: (x[0], x[2].get("post_url", ""), x[1]))
        refs = {}
        last_price = previous_price = changed_at = previous_post = None
        for stamp, is_new, row in observations:
            for ref in row.get("publications") or [row]:
                link = ref.get("post_url")
                when = timestamp(ref.get("published_at")) or stamp
                if link and when >= cutoff:
                    refs[link] = {"source": ref["source"], "post_url": link, "published_at": iso(when)}
            price = row.get("price")
            if not is_new:
                last_price = price
                previous_price = row.get("previous_price")
                changed_at = row.get("price_changed_at")
            elif price != last_price:
                previous_price = last_price if price is not None and last_price is not None and price < last_price else None
                changed_at = iso(now if row["post_url"] == previous_post else stamp) if previous_price is not None else None
                last_price = price
            previous_post = row["post_url"]
        stamp, _, latest = observations[-1]
        if changed_at and timestamp(changed_at) < cutoff:
            previous_price = changed_at = None
        row = dict(latest)
        publications = sorted(refs.values(), key=lambda x: x["published_at"], reverse=True)
        row.update(offer_key=key, published_at=iso(stamp), publications=publications,
                   origins=sorted({r["source"] for r in publications}), previous_price=previous_price,
                   price_changed_at=changed_at)
        result.append(row)
    return sorted(result, key=lambda row: (max(row["published_at"], row.get("price_changed_at") or ""),
                                           row["offer_key"]), reverse=True)
