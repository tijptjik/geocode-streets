from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_PAUSE_SECONDS = 1.0
DEFAULT_INPUT_PATH = Path("data/input.csv")
DEFAULT_OUTPUT_PATH = Path("data/geocoded.json")

CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


@dataclass(frozen=True)
class StreetName:
    raw: str
    english: str | None
    chinese: str | None


@dataclass(frozen=True)
class Point:
    lat: float
    lon: float


class OverpassRemarkError(RuntimeError):
    """Raised when Overpass returns a runtime remark instead of usable data."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Geocode street names from a CSV file using Overpass."
    )
    parser.add_argument(
        "--input",
        default=DEFAULT_INPUT_PATH,
        type=Path,
        help="Input CSV file.",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT_PATH,
        type=Path,
        help="Output JSON file.",
    )
    parser.add_argument(
        "--field",
        default="STREET_OSM",
        help="Field in each record that contains the street name.",
    )
    parser.add_argument(
        "--overpass-url",
        default=OVERPASS_URL,
        help="Overpass interpreter endpoint.",
    )
    parser.add_argument(
        "--country-code",
        default="HK",
        help="ISO3166-1 country code used to scope the area query.",
    )
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=DEFAULT_PAUSE_SECONDS,
        help="Delay between Overpass requests.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout for each Overpass request.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=2,
        help="Retries for transient Overpass failures.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process only the first N records.",
    )
    parser.add_argument(
        "--skip",
        type=int,
        default=0,
        help="Skip the first N records before processing.",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Write indented JSON output.",
    )
    return parser.parse_args(argv)


def split_bilingual_name(raw_name: str) -> StreetName:
    cleaned = " ".join(raw_name.split())
    if not cleaned:
        return StreetName(raw=raw_name, english=None, chinese=None)

    first_cjk = CJK_PATTERN.search(cleaned)
    if not first_cjk:
        return StreetName(raw=cleaned, english=cleaned, chinese=None)

    idx = first_cjk.start()
    if idx == 0:
        last_non_cjk = 0
        for match in CJK_PATTERN.finditer(cleaned):
            last_non_cjk = match.end()
        chinese = cleaned[:last_non_cjk].strip()
        english = cleaned[last_non_cjk:].strip() or None
        return StreetName(raw=cleaned, english=english, chinese=chinese or None)

    english = cleaned[:idx].strip() or None
    chinese = cleaned[idx:].strip() or None
    return StreetName(raw=cleaned, english=english, chinese=chinese)


def build_candidate_query(street: StreetName, country_code: str) -> str:
    selectors: list[str] = []
    escaped_raw = overpass_regex_escape(street.raw)
    selectors.append(
        f'way["highway"]["name"~"^{escaped_raw}$",i](area.searchArea);'
    )

    if street.english:
        english = overpass_regex_escape(street.english)
        selectors.extend(
            [
                f'way["highway"]["name:en"~"^{english}$",i](area.searchArea);',
                f'way["highway"]["official_name:en"~"^{english}$",i](area.searchArea);',
                f'way["highway"]["alt_name:en"~"^{english}$",i](area.searchArea);',
            ]
        )

    if street.chinese:
        chinese = overpass_regex_escape(street.chinese)
        selectors.extend(
            [
                f'way["highway"]["name:zh"~"^{chinese}$"](area.searchArea);',
                f'way["highway"]["name:zh-Hant"~"^{chinese}$"](area.searchArea);',
                f'way["highway"]["official_name:zh"~"^{chinese}$"](area.searchArea);',
                f'way["highway"]["official_name:zh-Hant"~"^{chinese}$"](area.searchArea);',
                f'way["highway"]["alt_name:zh"~"^{chinese}$"](area.searchArea);',
            ]
        )

    if street.english and street.chinese:
        bilingual_zh_en = overpass_regex_escape(f"{street.chinese} {street.english}")
        bilingual_en_zh = overpass_regex_escape(f"{street.english} {street.chinese}")
        selectors.extend(
            [
                f'way["highway"]["name"~"^{bilingual_zh_en}$"](area.searchArea);',
                f'way["highway"]["name"~"^{bilingual_en_zh}$"](area.searchArea);',
            ]
        )

    union = "\n  ".join(selectors)
    country_code_escaped = overpass_escape(country_code)
    return f"""[out:json][timeout:25];
area["ISO3166-1"="{country_code_escaped}"]["boundary"="administrative"]->.searchArea;
(
  {union}
);
out tags center;
"""


def overpass_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def overpass_regex_escape(value: str) -> str:
    return overpass_escape(re.escape(value))


def build_geometry_query(way_ids: list[int]) -> str:
    joined_ids = ",".join(str(way_id) for way_id in way_ids)
    return f"""[out:json][timeout:25];
way(id:{joined_ids});
out tags geom;
"""


def fetch_overpass(
    query: str, overpass_url: str, timeout_seconds: int, max_retries: int
) -> dict[str, Any]:
    payload = query.encode("utf-8")
    attempt = 0
    while True:
        request = urllib.request.Request(
            overpass_url,
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                "User-Agent": "geocode-streets/0.1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                payload = json.load(response)
                remark = str(payload.get("remark", ""))
                if remark and "timed out" in remark.lower():
                    if attempt >= max_retries:
                        raise OverpassRemarkError(remark)
                    attempt += 1
                    time.sleep(min(2**attempt, 10))
                    continue
                return payload
        except urllib.error.HTTPError as exc:
            if exc.code not in {429, 504} or attempt >= max_retries:
                raise
        except urllib.error.URLError:
            if attempt >= max_retries:
                raise
        attempt += 1
        time.sleep(min(2**attempt, 10))


def choose_best_way(elements: list[dict[str, Any]], street: StreetName) -> dict[str, Any] | None:
    ways = [element for element in elements if element.get("type") == "way" and element.get("geometry")]
    if not ways:
        return None

    def sort_key(way: dict[str, Any]) -> tuple[int, float]:
        return (score_way(way, street), geometry_length(to_points(way["geometry"])))

    return max(ways, key=sort_key)


def score_way(way: dict[str, Any], street: StreetName) -> int:
    tags = way.get("tags", {})
    score = 0
    if street.english and tags.get("name:en") == street.english:
        score += 100
    if street.chinese and tags.get("name:zh") == street.chinese:
        score += 100
    if street.chinese and tags.get("name:zh-Hant") == street.chinese:
        score += 95
    if street.english and tags.get("official_name:en") == street.english:
        score += 80
    if street.chinese and tags.get("official_name:zh") == street.chinese:
        score += 80
    if street.raw and tags.get("name") == street.raw:
        score += 70
    if street.english and street.chinese:
        if tags.get("name") == f"{street.chinese} {street.english}":
            score += 110
        if tags.get("name") == f"{street.english} {street.chinese}":
            score += 60
    return score


def to_points(geometry: list[dict[str, float]]) -> list[Point]:
    return [Point(lat=point["lat"], lon=point["lon"]) for point in geometry]


def geometry_length(points: list[Point]) -> float:
    if len(points) < 2:
        return 0.0
    total = 0.0
    for index in range(1, len(points)):
        total += haversine_meters(points[index - 1], points[index])
    return total


def midpoint_along_geometry(points: list[Point]) -> Point:
    if not points:
        raise ValueError("geometry is empty")
    if len(points) == 1:
        return points[0]

    target = geometry_length(points) / 2.0
    traversed = 0.0
    for index in range(1, len(points)):
        start = points[index - 1]
        end = points[index]
        segment = haversine_meters(start, end)
        if traversed + segment >= target:
            ratio = 0.0 if segment == 0 else (target - traversed) / segment
            return Point(
                lat=start.lat + (end.lat - start.lat) * ratio,
                lon=start.lon + (end.lon - start.lon) * ratio,
            )
        traversed += segment
    return points[-1]


def haversine_meters(first: Point, second: Point) -> float:
    radius_m = 6_371_000
    lat1 = math.radians(first.lat)
    lat2 = math.radians(second.lat)
    delta_lat = math.radians(second.lat - first.lat)
    delta_lon = math.radians(second.lon - first.lon)

    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return radius_m * c


def process_record(
    record: dict[str, Any],
    field: str,
    overpass_url: str,
    country_code: str,
    timeout_seconds: int,
    max_retries: int,
) -> dict[str, Any]:
    raw_name = str(record.get(field, "")).strip()
    if not raw_name:
        return {**record, "geocode": {"status": "missing_name"}}

    street = split_bilingual_name(raw_name)
    query = build_candidate_query(street, country_code=country_code)

    try:
        payload = fetch_overpass(
            query,
            overpass_url=overpass_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
    except urllib.error.HTTPError as exc:
        return {
            **record,
            "geocode": {
                "status": "http_error",
                "code": exc.code,
                "message": exc.reason,
                "query": query,
            },
        }
    except urllib.error.URLError as exc:
        return {
            **record,
            "geocode": {
                "status": "network_error",
                "message": str(exc.reason),
                "query": query,
            },
        }
    except OverpassRemarkError as exc:
        return {
            **record,
            "geocode": {
                "status": "overpass_error",
                "message": str(exc),
                "query": query,
            },
        }

    elements = payload.get("elements", [])
    candidate_ids = [element.get("id") for element in elements if element.get("type") == "way"]
    if not candidate_ids:
        return {
            **record,
            "geocode": {
                "status": "no_match",
                "candidate_count": len(elements),
                "query": query,
            },
        }

    geometry_query = build_geometry_query(candidate_ids)
    try:
        detail_payload = fetch_overpass(
            geometry_query,
            overpass_url=overpass_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
    except urllib.error.HTTPError as exc:
        return {
            **record,
            "geocode": {
                "status": "http_error",
                "code": exc.code,
                "message": exc.reason,
                "query": geometry_query,
            },
        }
    except urllib.error.URLError as exc:
        return {
            **record,
            "geocode": {
                "status": "network_error",
                "message": str(exc.reason),
                "query": geometry_query,
            },
        }
    except OverpassRemarkError as exc:
        return {
            **record,
            "geocode": {
                "status": "overpass_error",
                "message": str(exc),
                "query": geometry_query,
            },
        }

    best_way = choose_best_way(detail_payload.get("elements", []), street)
    if not best_way:
        return {
            **record,
            "geocode": {
                "status": "geometry_missing",
                "candidate_count": len(elements),
                "query": geometry_query,
            },
        }

    points = to_points(best_way["geometry"])
    midpoint = midpoint_along_geometry(points)
    return {
        **record,
        "geocode": {
            "status": "ok",
            "input": {
                "raw": street.raw,
                "english": street.english,
                "chinese": street.chinese,
            },
            "match": {
                "osm_type": best_way.get("type"),
                "osm_id": best_way.get("id"),
                "tags": best_way.get("tags", {}),
                "length_m": round(geometry_length(points), 2),
                "match_score": score_way(best_way, street),
            },
            "midpoint": {"lat": midpoint.lat, "lon": midpoint.lon},
            "candidate_count": len(elements),
        },
    }


def load_records(input_path: Path) -> list[dict[str, Any]]:
    if input_path.suffix.lower() != ".csv":
        raise SystemExit(f"Unsupported input format: {input_path.suffix}. Expected .csv")
    with input_path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def print_progress(index: int, total: int, field: str, record: dict[str, Any], status: str) -> None:
    street_name = str(record.get(field, "")).strip() or "<missing>"
    print(f"[{index}/{total}] {street_name} -> {status}", file=sys.stderr, flush=True)


def timestamp_output_path(output_path: Path, now: datetime | None = None) -> Path:
    timestamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    if output_path.suffix:
        return output_path.with_name(f"{output_path.stem}-{timestamp}{output_path.suffix}")
    return output_path.with_name(f"{output_path.name}-{timestamp}")


def write_results(output_path: Path, processed: list[dict[str, Any]], pretty: bool) -> None:
    indent = 2 if pretty else None
    output_path.write_text(
        json.dumps(processed, ensure_ascii=False, indent=indent) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    records = load_records(args.input)
    if args.skip < 0:
        raise SystemExit("--skip must be >= 0")

    output_path = timestamp_output_path(args.output)
    print(f"Writing results to {output_path}", file=sys.stderr, flush=True)
    selected_records = records[args.skip :]
    processed: list[dict[str, Any]] = []
    write_results(output_path, processed, args.pretty)
    total = len(selected_records)
    if args.limit is not None:
        selected_records = selected_records[: args.limit]
        total = len(selected_records)

    for index, record in enumerate(selected_records):
        if not isinstance(record, dict):
            result = {"geocode": {"status": "invalid_record", "index": args.skip + index}}
        else:
            print_progress(index + 1, total, args.field, record, "starting")
            result = process_record(
                record,
                field=args.field,
                overpass_url=args.overpass_url,
                country_code=args.country_code,
                timeout_seconds=args.timeout_seconds,
                max_retries=args.max_retries,
            )
            print_progress(
                index + 1,
                total,
                args.field,
                record,
                str(result.get("geocode", {}).get("status", "unknown")),
            )
        processed.append(result)
        write_results(output_path, processed, args.pretty)

        if index + 1 < total:
            time.sleep(args.pause_seconds)

    return 0


if __name__ == "__main__":
    sys.exit(main())
