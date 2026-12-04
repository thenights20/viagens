from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .bug_rules import score_product
from .fast_market_scan import revalidate_candidate, scan_markets
from .product_sensors import build_sensor_feed
from .run import category_for
from .sensor_verification import link_kind, verify_signal
from .signal_history import canonical_url, timestamp


ROOT = Path(__file__).resolve().parents[3]
CURRENT_PATH = ROOT / "docs" / "data" / "current.json"
BUG_OUTPUT = ROOT / "docs" / "data" / "product-bugs.json"
SENSOR_OUTPUT = ROOT / "docs" / "data" / "product-sensors.json"
STATE_PATH = ROOT / "price-monitor" / "data" / "bug-hunter-state.json"


def load_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback


def save_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _key(row: dict) -> str:
    if row.get("offer_key"):
        return row["offer_key"]
    url = canonical_url(row.get("url") or "")
    if url:
        return f"url:{url}"
    title = re.sub(r"\W+", " ", str(row.get("title") or "").lower()).strip()
    return f"title:{row.get('source')}:{title[:160]}"


def _from_current(current: dict, now: datetime) -> list[dict]:
    rows: list[dict] = []
    for product in current.get("products", []):
        stamp = timestamp(product.get("collected_at") or current.get("generated_at"))
        if not stamp or now - stamp > timedelta(hours=4):
            continue
        score = score_product(
            title=str(product.get("title") or ""),
            price=float(product.get("price") or 0),
            reference_price=product.get("reference_price"),
            original_price=product.get("original_price"),
            source=str(product.get("source") or ""),
            trusted=bool(product.get("strict_highlight") or product.get("store_name")),
            revalidated=bool(product.get("strict_highlight")),
        )
        if int(score.get("bug_score", 0)) < 60:
            continue
        rows.append({
            "source": product.get("source"),
            "store_name": product.get("store_name") or product.get("source"),
            "title": product.get("title"),
            "price": product.get("price"),
            "original_price": product.get("original_price"),
            "reference_price": product.get("reference_price"),
            "url": product.get("url"),
            "category": product.get("category") or score.get("category"),
            "available": True,
            "trusted": True,
            "revalidated": bool(product.get("strict_highlight")),
            "collector": "radar-historico",
            "collected_at": stamp.isoformat(),
            **score,
        })
    return rows


def _from_sensors(sensor_feed: dict, now: datetime) -> list[dict]:
    rows: list[dict] = []
    for signal in sensor_feed.get("signals", []):
        if signal.get("kind") != "product" or not signal.get("price"):
            continue
        stamp = timestamp(signal.get("published_at"))
        if not stamp or now - stamp > timedelta(hours=4):
            continue
        score = score_product(
            title=str(signal.get("title") or ""),
            price=float(signal.get("price") or 0),
            original_price=signal.get("original_price"),
            source=str(signal.get("store_hint") or signal.get("source") or ""),
            external_bug_signal=bool(signal.get("external_bug")),
        )
        if int(score.get("bug_score", 0)) < 60:
            continue
        rows.append({
            "source": signal.get("store_hint") or "Sensor externo",
            "store_name": signal.get("store_hint") or "Sensor externo",
            "title": signal.get("title"),
            "price": signal.get("price"),
            "original_price": signal.get("original_price"),
            "previous_price": signal.get("previous_price"),
            "price_changed_at": signal.get("price_changed_at"),
            "offer_key": signal["offer_key"],
            "url": signal.get("url"),
            "post_url": signal.get("post_url"),
            "coupon": signal.get("coupon"),
            "category": score.get("category"),
            "available": None,
            "trusted": False,
            "revalidated": False,
            "collector": "sensor-externo",
            "external_source": signal["source"],
            "origins": signal["origins"],
            "external_bug": bool(signal.get("external_bug")),
            "published_at": signal.get("published_at"),
            "collected_at": signal.get("collected_at"),
            **score,
        })
    return rows


def _cap_unconfirmed(row: dict, note: str = "aguardando rechecagem") -> dict:
    if (row.get("collector") == "fast-market-scan" or row.get("external_source")) and not row.get("revalidated") and int(row.get("bug_score", 0)) >= 70:
        row["bug_score"] = 69
        row["bug_status"] = "🟡 CANDIDATO NÃO CONFIRMADO"
        row["verification_note"] = note
    return row


def _revalidate(rows: list[dict], limit: int = 10) -> tuple[list[dict], list[str]]:
    external = [x for x in rows if x.get("collector") == "sensor-externo" and link_kind(x["url"])]
    scanner = [x for x in rows if x.get("collector") == "fast-market-scan" and x.get("bug_score", 0) >= 70]
    rank = lambda row: (-row.get("bug_score", 0), row["price"])
    external.sort(key=rank)
    scanner.sort(key=rank)
    # Reserva parte da rodada para cada coletor e reaproveita as vagas livres.
    selected = scanner[:limit // 2] + external[:limit - min(len(scanner), limit // 2)]
    selected += scanner[limit // 2:limit // 2 + limit - len(selected)]
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(verify_signal if row.get("external_source") else revalidate_candidate, dict(row)): row
                   for row in selected}
        for future in as_completed(futures):
            original = futures[future]
            try:
                checked, error = future.result()
            except Exception as exc:  # noqa: BLE001
                checked, error = dict(original), f"{type(exc).__name__}: {exc}"
            if error:
                checked["verification_note"] = error
                if not checked.get("external_source"):
                    checked.update(validation_failed=True, bug_score=min(59, checked.get("bug_score", 0)),
                                   bug_status="DESCARTADO NA RECHECAGEM")
                errors.append(f"{original.get('source')} · {original.get('title')}: {error}")
            original.update(checked)

    for row in rows:
        _cap_unconfirmed(row, row.get("verification_note") or "Aguardando confirmação na loja")
    return rows, errors


def _rescore_state_row(row: dict) -> dict:
    if row.get("validation_failed"):
        return row
    score = score_product(
        title=str(row.get("title") or ""),
        price=float(row.get("price") or 0),
        reference_price=row.get("reference_price"),
        original_price=row.get("original_price"),
        source=str(row.get("source") or ""),
        trusted=bool(row.get("trusted")),
        revalidated=bool(row.get("revalidated")),
        external_bug_signal=bool(row.get("external_bug")),
    )
    row.update(score)
    _cap_unconfirmed(row)
    return row


def _best_rows(rows: list[dict]) -> list[dict]:
    best: dict[str, dict] = {}
    for row in rows:
        if row.get("validation_failed") or not row.get("url") or float(row.get("price") or 0) <= 0:
            continue
        if int(row.get("bug_score", 0)) < 60:
            continue
        key = _key(row)
        old = best.get(key)
        rank = (int(row.get("bug_score", 0)), int(bool(row.get("revalidated"))), -float(row.get("price") or 0))
        old_rank = (-1, -1, 0) if old is None else (int(old.get("bug_score", 0)), int(bool(old.get("revalidated"))), -float(old.get("price") or 0))
        if old is None or rank > old_rank:
            best[key] = row
    out = list(best.values())
    out.sort(key=lambda x: (-int(x.get("bug_score", 0)), not bool(x.get("revalidated")), float(x.get("price") or 999999)))
    return out


def enrich_signals(feed: dict, current: dict, checked: list[dict], now: datetime) -> None:
    catalog = {(canonical_url(p.get("url") or ""), p.get("price")): p for p in current.get("products", [])}
    reviewed = {r["offer_key"]: r for r in checked if r.get("collector") == "sensor-externo"}
    for signal in feed["signals"]:
        verification = reviewed.get(signal["offer_key"], {})
        url = verification.get("verified_url") or signal["url"]
        product = catalog.get((canonical_url(url), signal["price"]), {})
        stamp = timestamp(product.get("collected_at") or current.get("generated_at"))
        recent = stamp is not None and now - timedelta(hours=4) <= stamp <= now
        signal["radar_url"] = product.get("url")
        signal["revalidated"] = bool(verification.get("revalidated") or (recent and product.get("strict_highlight")))
        signal["verified_url"] = url if signal["revalidated"] else None
        signal["category"] = product.get("category") or category_for(signal["title"])


def main() -> int:
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat().replace("+00:00", "Z")
    slot = int(now.timestamp() // (15 * 60))

    current = load_json(CURRENT_PATH, {"products": []})
    state = load_json(STATE_PATH, {"version": "0.1.0", "items": {}, "run_counter": 0})
    state.setdefault("items", {})
    # Reaplica as regras atuais ao estado para que uma correção de falso positivo
    # surta efeito imediatamente, sem aguardar as quatro horas de expiração.
    stored_items = list(state["items"].values())
    state["items"] = {}
    for stored in stored_items:
        if stored.get("collector") == "sensor-La-Promotion":
            continue  # Recriado com o preço corrigido do feed original.
        rescored = _rescore_state_row(stored)
        if not rescored.get("validation_failed") and int(rescored.get("bug_score", 0)) >= 60:
            rescored["fresh"] = False
            state["items"][_key(rescored)] = rescored

    sensor_feed = build_sensor_feed(load_json(SENSOR_OUTPUT, {}), now=now)
    scan_rows, source_health = scan_markets(slot)
    combined = [*_from_current(current, now), *scan_rows, *_from_sensors(sensor_feed, now)]
    combined, validation_errors = _revalidate(combined)
    enrich_signals(sensor_feed, current, combined, now)
    save_json(SENSOR_OUTPUT, sensor_feed)
    current_best = _best_rows(combined)
    for row in combined:
        if row.get("validation_failed"):
            state["items"].pop(_key(row), None)

    for row in current_best:
        key = _key(row)
        previous = state["items"].get(key)
        row["first_seen"] = previous.get("first_seen") if previous else now_iso
        row["last_seen"] = row.get("published_at") or row.get("collected_at") or now_iso
        row["sightings"] = int(previous.get("sightings", 0)) + 1 if previous else 1
        dropped = previous is not None and row["price"] < previous["price"]
        row["fresh"] = previous is None or dropped
        if dropped:
            row.update(previous_price=previous["price"], price_changed_at=now_iso)
        elif previous and previous["price"] == row["price"] and previous.get("previous_price"):
            row.update(previous_price=previous["previous_price"], price_changed_at=previous.get("price_changed_at"))
        state["items"][key] = row

    cutoff = now - timedelta(hours=4)
    for key, row in list(state["items"].items()):
        try:
            stamp = datetime.fromisoformat(str(row.get("last_seen") or "").replace("Z", "+00:00"))
        except ValueError:
            state["items"].pop(key, None)
            continue
        if stamp < cutoff:
            state["items"].pop(key, None)

    active = _best_rows(list(state["items"].values()))[:180]
    confirmed = [x for x in active if x.get("revalidated") and int(x.get("bug_score", 0)) >= 70]
    sensor_bugs = [x for x in active if x.get("external_source")]

    state["run_counter"] = int(state.get("run_counter", 0)) + 1
    state["last_run"] = now_iso
    output = {
        "version": "0.1.0",
        "generated_at": now_iso,
        "scan_interval_minutes": 15,
        "active_hours": 4,
        "active_count": len(active),
        "strong_count": sum(1 for x in active if int(x.get("bug_score", 0)) >= 70),
        "critical_count": sum(1 for x in active if int(x.get("bug_score", 0)) >= 90),
        "confirmed_count": len(confirmed),
        "sensor_bug_count": len(sensor_bugs),
        "scanner_count": len(scan_rows),
        "queries_this_run": sorted({str(x.get("search_query")) for x in scan_rows if x.get("search_query")}),
        "source_health": source_health,
        "validation_errors": validation_errors[:20],
        "bugs": active,
    }
    save_json(STATE_PATH, state)
    save_json(BUG_OUTPUT, output)
    print(
        f"Bug Hunter: {len(scan_rows)} candidatos do scanner; {len(active)} ativos; "
        f"{output['strong_count']} score 70+; {len(confirmed)} confirmados; "
        f"{sensor_feed.get('signal_count', 0)} sinais externos."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
