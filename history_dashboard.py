"""Read and page through the SQLite results of a GPS load test."""

import math
import sqlite3

DEFAULT_PAGE_SIZE = 30


def validate_database(conn):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(gps)")}
    if not {"vehicle_id", "seq", "captured_ms", "lat_e6", "lon_e6"} <= columns:
        raise ValueError("Hãy chọn tệp gps_load.sqlite3 do lệnh load-test tạo.")
    return columns


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def speed_kmh(sample, previous, filtered):
    if previous is None or sample[0] != previous[0] + 1:
        return None
    if sample[2] is None or previous[2] is None or sample[1] <= previous[1]:
        return None
    lat1, lon1 = previous[4:6] if filtered else previous[2:4]
    lat2, lon2 = sample[4:6] if filtered else sample[2:4]
    if None in (lat1, lon1, lat2, lon2):
        return None
    return distance_speed_kmh((lat1, lon1), (lat2, lon2), sample[1] - previous[1])


def distance_speed_kmh(previous, current, elapsed_ms):
    lat1, lon1, lat2, lon2 = (math.radians(value / 1e6) for value in (*previous, *current))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    distance_km = 2 * 6371.0088 * math.asin(math.sqrt(min(1, a)))
    return round(distance_km * 3_600_000 / elapsed_ms, 2)


def coordinate_pair(lat, lon):
    return None if lat is None or lon is None else [lat / 1e6, lon / 1e6]


def read_page(conn, query):
    def integer(name, default, maximum=2**63 - 1):
        value = int(query.get(name, [default])[0])
        if not 1 <= value <= maximum:
            raise ValueError(f"Giá trị {name} ngoài phạm vi.")
        return value

    vehicle = integer("vehicle", 1)
    limit = integer("limit", DEFAULT_PAGE_SIZE, 200)
    before = integer("before", 1) if "before" in query else None
    columns = validate_database(conn)
    filtered = {"kf_lat_e6", "kf_lon_e6"} <= columns
    coordinates = "kf_lat_e6, kf_lon_e6" if filtered else "NULL, NULL"
    received = "received_ms" if "received_ms" in columns else "NULL"
    saved_speed = "speed_est_kmh" in columns
    estimate = "speed_est_kmh" if saved_speed else "NULL"
    where = "vehicle_id = ? AND seq < ?" if before is not None else "vehicle_id = ?"
    parameters = (vehicle, before, limit + 1) if before is not None else (vehicle, limit + 1)
    records = conn.execute(f"""
        SELECT seq, captured_ms, lat_e6, lon_e6, {coordinates}, {received}, {estimate}
        FROM gps WHERE {where} ORDER BY seq DESC LIMIT ?
    """, parameters).fetchall()

    fleet_columns = {row[1] for row in conn.execute("PRAGMA table_info(fleet)")}
    metadata = None
    route = None
    path_available = None
    if {"vehicle_id", "city", "route_id"} <= fleet_columns:
        direction = "direction" if "direction" in fleet_columns else "NULL"
        metadata = conn.execute(
            f"SELECT city, route_id, {direction} FROM fleet WHERE vehicle_id = ?", (vehicle,)
        ).fetchone()
        if metadata and conn.execute("PRAGMA table_info(routes)").fetchone():
            route = conn.execute("SELECT route_code, route_name FROM routes WHERE city=? AND route_id=?",
                                 metadata[:2]).fetchone()
            if metadata[2] is not None:
                path_available = bool(conn.execute(
                    "SELECT 1 FROM route_shapes WHERE city=? AND route_id=? AND direction=?", metadata
                ).fetchone())

    rows = []
    for index, row in enumerate(records[:limit]):
        seq, captured, lat, lon, filtered_lat, filtered_lon, received_at, stored_speed = row
        previous = records[index + 1] if index + 1 < len(records) else None
        rows.append({
            "seq": seq, "captured_ms": captured, "received_ms": received_at,
            "gps": coordinate_pair(lat, lon),
            "kalman": coordinate_pair(filtered_lat, filtered_lon),
            "speed_kmh": stored_speed if saved_speed else speed_kmh(row, previous, filtered),
        })
    return {
        "vehicle": vehicle, "fleet": metadata, "route": route,
        "path_available": path_available, "rows": rows,
        "speed_source": "kalman" if filtered else "gps",
        "next_before": rows[-1]["seq"] if len(records) > limit else None,
    }
