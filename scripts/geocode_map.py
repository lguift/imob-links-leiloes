#!/usr/bin/env python3
"""Geocode existing listing addresses in small, free-tier-safe daily batches."""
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
SITE_ORIGIN = "https://imob-links-leiloes.com.br"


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


def save(data):
    temp = OUTPUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(OUTPUT)


def safe_request(session, method, url, **kwargs):
    try:
        response = session.request(method, url, timeout=(20, 60), **kwargs)
        return response
    except requests.RequestException:
        raise RuntimeError("A chamada à API não foi concluída; a chave foi omitida do log.") from None


def geocode_batch(session, addresses, api_key):
    params = {"apiKey": api_key, "lang": "pt", "countrycodes": "br"}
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
    for _ in range(30):
        time.sleep(30)
        result = safe_request(
            session, "GET", API_URL,
            params={"apiKey": api_key, "id": job_id, "format": "json"},
        )
        if result.status_code == 200:
            return result.json()
        if result.status_code != 202:
            raise RuntimeError("A consulta do lote parou (HTTP {}).".format(result.status_code))
    raise RuntimeError("O lote continua em processamento; tente novamente no próximo ciclo.")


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
        text = address_text(item)
        if key and text and key not in data["properties"]:
            unique[key] = text
    print("Endereços pendentes encontrados: {}.".format(len(unique)))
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
    completed = 0
    for start in range(0, len(pending), BATCH_SIZE):
        chunk = pending[start:start + BATCH_SIZE]
        try:
            results = geocode_batch(session, [address for _, address in chunk], api_key)
            if not isinstance(results, list) or len(results) != len(chunk):
                raise RuntimeError("A API devolveu um lote incompleto.")
        except (RuntimeError, ValueError) as error:
            print("O processamento foi interrompido: {}".format(error))
            print("Lotes concluídos nesta execução: {}.".format(completed))
            return 1

        for (key, _), result in zip(chunk, results):
            point = None
            if isinstance(result, dict):
                try:
                    lat = float(result["lat"])
                    lon = float(result["lon"])
                    confidence = float(result.get("rank", {}).get("confidence", 0))
                    precision = str(result.get("result_type", "")).lower()
                    if (-34.0 <= lat <= 6.0 and -74.0 <= lon <= -34.0
                            and confidence >= 0.6 and precision in {"building", "street", "amenity"}):
                        point = {"lat": lat, "lon": lon, "precision": precision}
                except (KeyError, TypeError, ValueError):
                    pass
            data["properties"][key] = point if point else {"not_found": True}
        completed += len(chunk)
        save(data)
        print("Lote concluído: {} endereços; total nesta execução: {}.".format(len(chunk), completed))

    print("Coordenadas processadas nesta execução: {}.".format(completed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
