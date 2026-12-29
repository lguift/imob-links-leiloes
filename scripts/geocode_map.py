#!/usr/bin/env python3
"""Geocode full listing addresses, then fall back to neighborhood or city."""
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "imoveis.json"
OUTPUT = ROOT / "mapa-coordenadas.json"
API_URL = "https://api.geoapify.com/v1/batch/geocode/search"
DAILY_LIMIT = 2500
BATCH_SIZE = 1000
POLL_SECONDS = 30
MAX_POLLS = 90
SITE_ORIGIN = "https://imob-links-leiloes.com.br"
EXACT_TYPES = {"building", "street", "amenity"}
AREA_TYPES = {"city", "locality", "suburb", "district", "neighbourhood", "neighborhood", "county"}


def normalize(value):
    text = str(value or "").strip().lower()
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text)


def address_key(item):
    address = item.get("Endereço mapa") or item.get("Endereço") or ""
    city = item.get("Cidade") or ""
    state = item.get("UF") or ""
    return "|".join(normalize(part) for part in (address, city, state))


def address_text(item):
    parts = [
        str(item.get("Endereço mapa") or item.get("Endereço") or "").strip(),
        str(item.get("Cidade") or "").strip(),
        str(item.get("UF") or "").strip(),
        "Brasil",
    ]
    return ", ".join(part for part in parts if part)


def fallback_text(item):
    neighborhood = (
        item.get("Bairro") or item.get("bairro")
        or item.get("Neighborhood") or item.get("neighborhood") or ""
    )
    city = item.get("Cidade") or ""
    state = item.get("UF") or ""
    if neighborhood:
        parts = [str(neighborhood).strip(), str(city).strip(), str(state).strip(), "Brasil"]
        return ", ".join(part for part in parts if part), "neighborhood"
    if city:
        parts = [str(city).strip(), str(state).strip(), "Brasil"]
        return ", ".join(part for part in parts if part), "city"
    return "", ""


def save(data):
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(OUTPUT)


def safe_request(session, method, url, **kwargs):
    try:
        return session.request(method, url, timeout=(20, 60), **kwargs)
    except requests.RequestException:
        raise RuntimeError("A chamada à API não foi concluída; a chave foi omitida do log.") from None


def geocode_batch(session, addresses, api_key):
    params = {
        "apiKey": api_key,
        "lang": "pt",
        "countrycodes": "br",
        "priority": 0.5,
    }
    response = safe_request(session, "POST", API_URL, params=params, json=addresses)
    if response.status_code not in (200, 202):
        try:
            error_body = response.json()
            message = error_body.get("message") or error_body.get("error") or "resposta sem detalhe"
        except (ValueError, AttributeError):
            message = "resposta sem detalhe"
        message = str(message).replace(api_key, "[oculta]")[:240]
        raise RuntimeError("A API recusou o lote (HTTP {}): {}.".format(response.status_code, message))
    body = response.json()
    if response.status_code == 200:
        return body
    job_id = body.get("id")
    if not job_id:
        raise RuntimeError("A API não retornou o identificador do lote.")
    for poll_number in range(1, MAX_POLLS + 1):
        time.sleep(POLL_SECONDS)
        result = safe_request(
            session, "GET", API_URL,
            params={"apiKey": api_key, "id": job_id, "format": "json"},
        )
        if result.status_code == 200:
            return result.json()
        if result.status_code != 202:
            raise RuntimeError("A consulta do lote parou (HTTP {}).".format(result.status_code))
        if poll_number % 15 == 0:
            print("Lote ainda em processamento; verificações concluídas: {}.".format(poll_number))
    raise RuntimeError("O lote continuou em processamento após 45 minutos; tente no próximo ciclo.")


def valid_point(result, allowed_types):
    if not isinstance(result, dict):
        return None
    try:
        lat = float(result["lat"])
        lon = float(result["lon"])
        precision = str(result.get("result_type", "")).lower()
        rank = result.get("rank") or {}
        confidence = rank.get("confidence")
        if not (-34.0 <= lat <= 6.0 and -74.0 <= lon <= -34.0):
            return None
        if precision not in allowed_types:
            return None
        if confidence is not None and float(confidence) < 0.6:
            return None
        return {"lat": lat, "lon": lon, "precision": precision}
    except (KeyError, TypeError, ValueError):
        return None


def main():
    api_key = os.environ.get("GEOAPIFY_API_KEY", "").strip()
    if not api_key:
        print("Configure GEOAPIFY_API_KEY nos segredos de Actions do GitHub.")
        return 1
    with SOURCE.open(encoding="utf-8") as file:
        listings = json.load(file)
    if isinstance(listings, dict):
        listings = listings.get("imoveis", listings.get("data"))
    if not isinstance(listings, list):
        print("Formato de imoveis.json inesperado; nenhum dado foi alterado.")
        return 1

    data = {"schema_version": 1, "properties": {}}
    if OUTPUT.exists():
        try:
            existing = json.loads(OUTPUT.read_text(encoding="utf-8"))
            if isinstance(existing.get("properties"), dict):
                data = existing
        except (OSError, ValueError):
            pass

    unique = {}
    for item in listings:
        if not isinstance(item, dict):
            continue
        key = address_key(item)
        address = address_text(item)
        if key and address and key not in data["properties"]:
            unique[key] = {"address": address, "fallback": fallback_text(item)}
    print("Endereços completos pendentes encontrados: {}.".format(len(unique)))
    pending = list(unique.items())[:DAILY_LIMIT]
    if not pending:
        print("Todas as localizações encontradas nos dados já foram processadas.")
        return 0

    session = requests.Session()
    session.headers.update({
        "Accept": "application/json",
        "Origin": SITE_ORIGIN,
        "Referer": SITE_ORIGIN + "/",
        "User-Agent": "ImobLinksMap/1.0 (address geocoding)",
    })

    primary_misses = []
    completed = 0
    for start in range(0, len(pending), BATCH_SIZE):
        chunk = pending[start:start + BATCH_SIZE]
        try:
            results = geocode_batch(session, [value["address"] for _, value in chunk], api_key)
            if not isinstance(results, list) or len(results) != len(chunk):
                raise RuntimeError("A API devolveu um lote incompleto.")
        except (RuntimeError, ValueError) as error:
            print("O processamento dos endereços completos foi interrompido: {}.".format(error))
            print("Endereços completos concluídos nesta execução: {}.".format(completed))
            return 1

        for (key, value), result in zip(chunk, results):
            point = valid_point(result, EXACT_TYPES)
            if point:
                point["approximate"] = False
                data["properties"][key] = point
            else:
                fallback_query, fallback_kind = value["fallback"]
                if fallback_query:
                    primary_misses.append((key, fallback_query, fallback_kind))
                else:
                    data["properties"][key] = {"not_found": True}
        completed += len(chunk)
        save(data)
        print("Lote de endereço completo concluído: {}; total nesta execução: {}.".format(len(chunk), completed))

    fallback_groups = {}
    for key, query, kind in primary_misses:
        fallback_groups.setdefault(query, {"kind": kind, "keys": []})["keys"].append(key)
    fallback_items = list(fallback_groups.items())
    print("Localizações que precisam de aproximação por bairro ou cidade: {}.".format(len(fallback_items)))

    fallback_completed = 0
    for start in range(0, len(fallback_items), BATCH_SIZE):
        chunk = fallback_items[start:start + BATCH_SIZE]
        try:
            results = geocode_batch(session, [query for query, _ in chunk], api_key)
            if not isinstance(results, list) or len(results) != len(chunk):
                raise RuntimeError("A API devolveu um lote aproximado incompleto.")
        except (RuntimeError, ValueError) as error:
            print("O processamento aproximado foi interrompido: {}.".format(error))
            print("Os endereços completos já obtidos foram preservados.")
            return 1

        for (query, group), result in zip(chunk, results):
            point = valid_point(result, AREA_TYPES)
            if point:
                point["approximate"] = True
                point["area_level"] = group["kind"]
                for key in group["keys"]:
                    data["properties"][key] = point.copy()
            else:
                for key in group["keys"]:
                    data["properties"][key] = {"not_found": True}
        fallback_completed += len(chunk)
        save(data)
        print("Lote aproximado concluído: {} regiões; total nesta execução: {}.".format(len(chunk), fallback_completed))

    print(
        "Concluído: {} endereços completos; {} regiões aproximadas; {} imóveis sem ponto confiável.".format(
            completed,
            fallback_completed,
            sum(1 for value in data["properties"].values() if value.get("not_found")),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
