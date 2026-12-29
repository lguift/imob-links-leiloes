#!/usr/bin/env python3
"""Create approximate map coordinates from unique neighborhoods or cities."""
import json
import os
import sys
from pathlib import Path

import requests

from geocode_map import (
    AREA_TYPES,
    BATCH_SIZE,
    DAILY_LIMIT,
    SITE_ORIGIN,
    address_key,
    fallback_text,
    geocode_batch,
    save,
    valid_point,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "imoveis.json"
OUTPUT = ROOT / "mapa-coordenadas.json"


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
        query, level = fallback_text(item)
        if key and key not in data["properties"] and query:
            group = groups.setdefault(query, {"level": level, "keys": []})
            group["keys"].append(key)

    pending = list(groups.items())[:DAILY_LIMIT]
    print("Regiões únicas pendentes: {}.".format(len(pending)))
    if not pending:
        print("Não há bairros ou cidades pendentes para geocodificar.")
        return 0

    session = requests.Session()
    session.headers.update({
        "Accept": "application/json",
        "Origin": SITE_ORIGIN,
        "Referer": SITE_ORIGIN + "/",
        "User-Agent": "ImobLinksMap/1.0 (approximate map geocoding)",
    })

    completed = 0
    for start in range(0, len(pending), BATCH_SIZE):
        chunk = pending[start:start + BATCH_SIZE]
        try:
            results = geocode_batch(session, [query for query, _ in chunk], api_key)
            if not isinstance(results, list) or len(results) != len(chunk):
                raise RuntimeError("A API devolveu um lote aproximado incompleto.")
        except (RuntimeError, ValueError) as error:
            print("A geocodificação aproximada foi interrompida: {}.".format(error))
            print("Regiões concluídas nesta execução: {}.".format(completed))
            return 1

        for (query, group), result in zip(chunk, results):
            point = valid_point(result, AREA_TYPES)
            if point:
                point["approximate"] = True
                point["area_level"] = group["level"]
                for key in group["keys"]:
                    data["properties"][key] = point.copy()
            else:
                for key in group["keys"]:
                    data["properties"][key] = {"not_found": True}
        completed += len(chunk)
        save(data)
        print("Lote regional concluído: {} regiões; total: {}.".format(len(chunk), completed))

    approximate = sum(
        1 for value in data["properties"].values()
        if value.get("approximate") is True
    )
    print("Concluído: {} imóveis com posição aproximada.".format(approximate))
    return 0


if __name__ == "__main__":
    sys.exit(main())
