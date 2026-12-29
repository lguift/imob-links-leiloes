#!/usr/bin/env python3
"""Geocode unique cities individually to avoid long asynchronous batch jobs."""
import json
import os
import sys
import time
from pathlib import Path

import requests

from geocode_map import AREA_TYPES, address_key, save, valid_point

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "imoveis.json"
OUTPUT = ROOT / "mapa-coordenadas.json"
API_URL = "https://api.geoapify.com/v1/geocode/search"
DAILY_LIMIT = 500
REQUEST_DELAY = 1.0
MAX_RETRIES = 4


def city_query(item):
    city = str(item.get("Cidade") or "").strip()
    state = str(item.get("UF") or "").strip()
    if not city:
        return ""
    return ", ".join(part for part in (city, state, "Brasil") if part)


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

    groups = {}
    for item in listings:
        if not isinstance(item, dict):
            continue
        key = address_key(item)
        query = city_query(item)
        if key and key not in data["properties"] and query:
            groups.setdefault(query, []).append(key)

    pending = sorted(groups.items(), key=lambda entry: len(entry[1]), reverse=True)[:DAILY_LIMIT]
    print("Cidades únicas na fila: {}; limite desta execução: {}.".format(len(groups), DAILY_LIMIT))
    if not pending:
        print("Não há cidades pendentes para geocodificar.")
        return 0

    session = requests.Session()
    session.headers.update({
        "Accept": "application/json",
        "Origin": "https://imob-links-leiloes.com.br",
        "Referer": "https://imob-links-leiloes.com.br/",
        "User-Agent": "ImobLinksMap/1.0 (city geocoding)",
    })

    completed = 0
    for query, keys in pending:
        params = {
            "text": query,
            "format": "json",
            "limit": 1,
            "lang": "pt",
            "filter": "countrycode:br",
            "type": "city",
            "apiKey": api_key,
        }
        response = None
        for attempt in range(MAX_RETRIES):
            try:
                response = session.get(API_URL, params=params, timeout=(20, 60))
            except requests.RequestException:
                if attempt + 1 == MAX_RETRIES:
                    print("Falha de conexão após novas tentativas; nenhuma chave foi registrada.")
                    return 1
                time.sleep(2 ** attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt + 1 == MAX_RETRIES:
                    print("A API continuou indisponível após novas tentativas (HTTP {}).".format(response.status_code))
                    return 1
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = max(float(retry_after), 1.0)
                except ValueError:
                    delay = 2 ** attempt
                time.sleep(delay)
                continue
            break

        if response is None or response.status_code != 200:
            status = response.status_code if response is not None else "sem resposta"
            print("A API recusou a consulta de cidade (HTTP {}).".format(status))
            return 1
        try:
            results = response.json().get("results", [])
        except (ValueError, AttributeError):
            print("A API devolveu uma resposta inválida; nenhuma chave foi registrada.")
            return 1

        point = valid_point(results[0], AREA_TYPES) if results else None
        if point:
            point["approximate"] = True
            point["area_level"] = "city"
            for key in keys:
                data["properties"][key] = point.copy()
        else:
            for key in keys:
                data["properties"][key] = {"not_found": True}

        completed += 1
        if completed % 25 == 0 or completed == len(pending):
            save(data)
            approximate = sum(1 for value in data["properties"].values() if value.get("approximate") is True)
            print("Cidades consultadas: {}; imóveis com ponto aproximado: {}.".format(completed, approximate))
        if completed < len(pending):
            time.sleep(REQUEST_DELAY)

    save(data)
    approximate = sum(1 for value in data["properties"].values() if value.get("approximate") is True)
    print("Concluído: {} imóveis com posição aproximada por cidade.".format(approximate))
    return 0


if __name__ == "__main__":
    sys.exit(main())
