"""Read the route snapshot bundled with the simulation."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import json
import re
import sqlite3


@dataclass(frozen=True)
class Route:
    id: int
    code: str
    name: str
    kind: str
    operator: str | None
    hours: str | None
    headway: str | None
    fare_vnd: int | None
    source: str
    checked_date: str


def routes_by_city(path: Path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("""
            SELECT routes.city, route_code, route_name, route_kind, operator,
                   service_hours, headway, fare_vnd, sources.catalog_url, checked_date
            FROM routes JOIN sources USING (source_id)
            ORDER BY routes.city, route_code
        """).fetchall()
    groups = {}
    for city, *route in rows:
        groups.setdefault(city, []).append(route)
    result = {}
    for city, entries in groups.items():
        routes = {}
        for offset, entry in enumerate(entries, 1):
            code = entry[0]
            route_id = int(code) if re.fullmatch(r"[0-9]+", code) else -offset
            if route_id in routes:
                raise ValueError(f"Trùng mã trong danh mục {city}: {code}")
            routes[route_id] = Route(route_id, *entry)
        result[city] = dict(sorted(routes.items(), key=lambda item: (item[0] <= 0, abs(item[0]))))
    return result


def write_run_catalog(conn, selected, features):
    conn.execute("""
        CREATE TABLE routes (
            city TEXT NOT NULL, route_id INTEGER NOT NULL, route_code TEXT NOT NULL,
            route_name TEXT NOT NULL, route_kind TEXT NOT NULL, operator TEXT,
            service_hours TEXT, headway TEXT, fare_vnd INTEGER,
            source_url TEXT NOT NULL, checked_date TEXT NOT NULL,
            PRIMARY KEY (city, route_id), UNIQUE (city, route_code)
        ) WITHOUT ROWID
    """)
    conn.executemany("INSERT INTO routes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
        (city, route.id, route.code, route.name, route.kind, route.operator, route.hours,
         route.headway, route.fare_vnd, route.source, route.checked_date)
        for city, routes in selected.items() for route in routes.values()
    ))
    conn.execute("""
        CREATE TABLE route_shapes (
            city TEXT NOT NULL, route_id INTEGER NOT NULL, direction TEXT NOT NULL,
            origin TEXT NOT NULL, destination TEXT NOT NULL, duration_minutes REAL NOT NULL,
            source_url TEXT NOT NULL, geometry_json TEXT NOT NULL,
            PRIMARY KEY (city, route_id, direction),
            FOREIGN KEY (city, route_id) REFERENCES routes(city, route_id)
        ) WITHOUT ROWID
    """)
    conn.executemany("INSERT INTO route_shapes VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
        (p["city"], p["route_id"], p["direction"], p["origin"], p["destination"],
         p["duration_minutes"], p["source_url"], json.dumps(feature["geometry"], separators=(",", ":")))
        for feature in features for p in (feature["properties"],)
        if p["route_id"] in selected.get(p["city"], {})
    ))


VARIANT_COLUMNS = (
    "city", "route_id", "variant_id", "direction", "name", "origin", "destination",
    "duration_minutes", "distance_m", "schedule", "headway", "fare", "operator",
    "itinerary", "source_url", "stops_source_url", "path_source_url",
    "published_path_json", "usable_shape", "is_map_variant",
)
STOP_COLUMNS = ("city", "route_id", "variant_id", "sequence", "stop_code",
                "name", "latitude", "longitude", "street", "address")


def create_published_tables(conn):
    conn.execute("""
        CREATE TABLE published_variants (
            city TEXT NOT NULL, route_id INTEGER NOT NULL, variant_id TEXT NOT NULL,
            direction TEXT NOT NULL, name TEXT NOT NULL, origin TEXT, destination TEXT,
            duration_minutes REAL, distance_m REAL, schedule TEXT, headway TEXT, fare TEXT,
            operator TEXT, itinerary TEXT, source_url TEXT NOT NULL, stops_source_url TEXT NOT NULL,
            path_source_url TEXT NOT NULL, published_path_json TEXT, usable_shape INTEGER NOT NULL,
            is_map_variant INTEGER NOT NULL,
            PRIMARY KEY (city, route_id, variant_id)
        ) WITHOUT ROWID
    """)
    conn.execute("""
        CREATE TABLE published_stops (
            city TEXT NOT NULL, route_id INTEGER NOT NULL, variant_id TEXT NOT NULL,
            sequence INTEGER NOT NULL, stop_code TEXT, name TEXT NOT NULL,
            latitude REAL, longitude REAL, street TEXT, address TEXT,
            PRIMARY KEY (city, route_id, variant_id, sequence),
            FOREIGN KEY (city, route_id, variant_id)
                REFERENCES published_variants(city, route_id, variant_id)
        ) WITHOUT ROWID
    """)


def copy_published_data(conn, snapshot, selected):
    create_published_tables(conn)
    with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        for table, columns in (("published_variants", VARIANT_COLUMNS), ("published_stops", STOP_COLUMNS)):
            fields = ", ".join(columns)
            marks = ", ".join("?" for _ in columns)
            rows = source.execute(f"SELECT {fields} FROM {table}")
            conn.executemany(f"INSERT INTO {table} ({fields}) VALUES ({marks})",
                             (row for row in rows if row[1] in selected.get(row[0], {})))


def published_trip(conn, city, route_id, direction):
    with closing(conn.cursor()) as cursor:
        cursor.row_factory = sqlite3.Row
        variant = cursor.execute("""
            SELECT variant_id, name, origin, destination, duration_minutes,
                   schedule, headway, fare, operator, source_url, stops_source_url, usable_shape,
                   published_path_json IS NOT NULL AS has_path
            FROM published_variants
            WHERE city = ? AND route_id = ? AND direction = ?
            ORDER BY is_map_variant DESC, variant_id
            LIMIT 1
        """, (city, route_id, direction)).fetchone()
        if variant is None:
            return {"variant": None, "stops": []}
        stops = cursor.execute("""
            SELECT sequence, name, latitude, longitude, street
            FROM published_stops
            WHERE city = ? AND route_id = ? AND variant_id = ?
            ORDER BY sequence
        """, (city, route_id, variant["variant_id"])).fetchall()
        return {"variant": dict(variant), "stops": [dict(stop) for stop in stops]}
