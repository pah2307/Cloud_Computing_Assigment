"""Local GPS ingest benchmark. Python 3.10+, standard library only."""

import argparse
import concurrent.futures
import contextlib
from dataclasses import dataclass
import http.client
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import console
import history_dashboard
import live_gps
import route_catalog

ROOT = Path(__file__).resolve().parent
MAP_ASSETS = {
    "/demo-routes.geojson": ("demo-routes.geojson", "application/geo+json"),
    "/base-hanoi.geojson": ("base-hanoi.geojson", "application/geo+json"),
    "/base-hcm.geojson": ("base-hcm.geojson", "application/geo+json"),
    "/vendor/leaflet.js": ("vendor/leaflet.js", "text/javascript; charset=utf-8"),
    "/vendor/leaflet.css": ("vendor/leaflet.css", "text/css; charset=utf-8"),
}
MAX_BATCH = 5000
MAX_BODY = 2_000_000
CONNECT_TIMEOUT_S = 10
RESPONSE_TIMEOUT_S = 120
CONNECT_ATTEMPTS = 4
GPS_INTERVAL_S = 10
OPERATING_HOURS_PER_DAY = 16
SCENARIO_ROUNDS = 360
CENTERS = (
    (21_028_511, 105_854_168),
    (20_844_912, 106_688_084),
    (16_463_713, 107_590_866),
    (16_047_079, 108_206_230),
    (10_776_889, 106_700_806),
    (10_045_162, 105_746_854),
)


@dataclass(frozen=True)
class Fleet:
    city: str
    vehicles: int
    centers: tuple[tuple[int, int], ...]


HCMC = Fleet("TP.HCM", 2432, (
    (10_776_889, 106_700_806), (10_980_400, 106_651_900), (10_346_000, 107_084_000),
))
HANOI = Fleet("Hà Nội", 2239, ((21_028_511, 105_854_168),))
SCENARIOS = {"hcm-all": ("Toàn mạng xe buýt TP.HCM", (HCMC,)),
             "hanoi_hcm_all": ("TP.HCM và Hà Nội (snapshot 11/12/2026)", (HCMC,HANOI)),
             "hcm-hanoi": ("TP.HCM và Hà Nội (snapshot 11/12/2026)", (HCMC,HANOI))}


def fleet_entries(fleets, selected):
    vehicle_id = 1
    for fleet in fleets:
        route_ids = list(selected[fleet.city])
        for index in range(fleet.vehicles):
            wave, route_index = divmod(index, len(route_ids))
            route_id = route_ids[route_index]
            center = fleet.centers[route_index % len(fleet.centers)]
            yield vehicle_id, fleet.city, route_id, center, wave
            vehicle_id += 1


class Ingest:
    def __init__(self, db, vehicle_count, rounds, workers, live=False, has_fleet=False):
        self.vehicle_count = vehicle_count
        self.rounds = rounds
        self.workers = workers
        self.live = live
        self.tracks = {}
        self.simulated_routes = ()
        self.route_directory = {}
        self.write_lock = threading.Lock()
        self.metrics_lock = threading.Lock()
        self.metrics = dict(
            state="waiting", samples=0, batches=0, duplicates=0, bytes=0,
            active=0, peak_active=0, error_count=0, elapsed_s=0, rate=0,
            expected=vehicle_count * rounds, verified=None, vehicles=vehicle_count,
            rounds=rounds, workers=workers, p95_ms=None,
        )
        self.started = None
        self.conn = sqlite3.connect(db, check_same_thread=False)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        coordinates = (
            "lat_e6 INTEGER, lon_e6 INTEGER, kf_lat_e6 INTEGER, kf_lon_e6 INTEGER, "
            "received_ms INTEGER NOT NULL, speed_est_kmh REAL CHECK(speed_est_kmh >= 0)" if live else
            "lat_e6 INTEGER NOT NULL, lon_e6 INTEGER NOT NULL"
        )
        fleet_fk = ", FOREIGN KEY (vehicle_id) REFERENCES fleet(vehicle_id)" if has_fleet else ""
        self.conn.execute(f"""
            CREATE TABLE gps (
                vehicle_id INTEGER NOT NULL, seq INTEGER NOT NULL,
                captured_ms INTEGER NOT NULL, {coordinates}, PRIMARY KEY (vehicle_id, seq)
                {fleet_fk}
            ) WITHOUT ROWID
            """)

    def accept(self, rows, payload_bytes):
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_BATCH:
            raise ValueError("Lô GPS không hợp lệ")
        for row in rows:
            if not isinstance(row, list) or len(row) != 5 or any(type(x) is not int for x in row[:3]):
                raise ValueError("Mẫu GPS không đúng schema")
            vehicle, seq, stamp, lat, lon = row
            coordinates_ok = (type(lat) is int and type(lon) is int
                              and -90_000_000 <= lat <= 90_000_000
                              and -180_000_000 <= lon <= 180_000_000)
            if not (1 <= vehicle <= self.vehicle_count and 1 <= seq <= self.rounds
                    and 0 < stamp <= 253402300799999
                    and (coordinates_ok or (self.live and lat is None and lon is None))):
                raise ValueError("Mẫu GPS sai phạm vi")
        with self.write_lock:
            if self.live:
                inserted = self.accept_live(rows)
            else:
                with self.conn:
                    inserted = self.conn.executemany(
                        "INSERT INTO gps VALUES (?,?,?,?,?) ON CONFLICT(vehicle_id,seq) DO NOTHING",
                        rows,
                    ).rowcount
        with self.metrics_lock:
            self.metrics["samples"] += inserted
            self.metrics["batches"] += 1
            self.metrics["duplicates"] += len(rows) - inserted
            self.metrics["bytes"] += payload_bytes
        return inserted

    def accept_live(self, rows):
        staged = {}
        inserts = []
        received = live_gps.now_ms()
        for vehicle, seq, stamp, lat, lon in rows:
            current = staged.get(vehicle) or self.tracks.get(vehicle)
            if current is None:
                current = live_gps.Track(0, 0, None, None)
            if seq <= current.seq:
                continue
            if seq != current.seq + 1:
                raise ValueError("Thiếu mẫu trước đó của xe")
            updated = current.advance(seq, stamp, lat, lon)
            staged[vehicle] = updated
            filtered = ((round(updated.lat.position), round(updated.lon.position))
                        if updated.lat is not None else (None, None))
            speed = None
            if current.observed and lat is not None:
                previous = (round(current.lat.position), round(current.lon.position))
                speed = history_dashboard.distance_speed_kmh(previous, filtered, stamp - current.stamp)
            inserts.append((vehicle, seq, stamp, lat, lon, *filtered, received, speed))
        with self.conn:
            self.conn.executemany("INSERT INTO gps VALUES (?,?,?,?,?,?,?,?,?)", inserts)
        self.tracks.update(staged)
        return len(inserts)

    def history(self, vehicle):
        with self.write_lock:
            rows = self.conn.execute("""
                SELECT seq, captured_ms, lat_e6, lon_e6, kf_lat_e6, kf_lon_e6, received_ms
                FROM gps WHERE vehicle_id = ? ORDER BY seq DESC LIMIT 80
            """, (vehicle,)).fetchall()[::-1]
            _, city, route, _, _ = self.fleet[vehicle - 1]
            peers = self.conn.execute("""
                SELECT fleet.vehicle_id, gps.kf_lat_e6, gps.kf_lon_e6,
                       gps.lat_e6 IS NOT NULL, fleet.direction
                FROM fleet JOIN gps ON gps.vehicle_id = fleet.vehicle_id AND gps.seq = (
                    SELECT MAX(seq) FROM gps WHERE vehicle_id = fleet.vehicle_id
                )
                WHERE city = ? AND route_id = ? AND fleet.vehicle_id != ?
                  AND gps.kf_lat_e6 IS NOT NULL
            """, (city, route, vehicle)).fetchall()
        road_position = None
        if rows and self.simulated_routes:
            initial_progress, road = self.simulated_routes[vehicle - 1]
            if road:
                progress = road.progress_at(rows[-1][0], initial_progress, GPS_INTERVAL_S)
                road_position = [coordinate / 1e6 for coordinate in road.position(progress)]
        return {"history": rows, "peers": peers, "road_position": road_position}

    def status(self):
        with self.metrics_lock:
            snap = self.metrics.copy()
            if snap["state"] == "running":
                snap["elapsed_s"] = time.perf_counter() - self.started
        if snap["elapsed_s"] > 0:
            snap["rate"] = snap["samples"] / snap["elapsed_s"]
        return snap

    @contextlib.contextmanager
    def handling(self):
        with self.metrics_lock:
            self.metrics["active"] += 1
            self.metrics["peak_active"] = max(self.metrics["peak_active"], self.metrics["active"])
        try:
            yield
        finally:
            with self.metrics_lock:
                self.metrics["active"] -= 1


def handler_for(ingest, capability, archive_db=None):
    @contextlib.contextmanager
    def current():
        yield ingest

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def write_response(self, status, payload, content_type="application/json; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def send_json(self, status, data):
            self.write_response(status, json.dumps(data, ensure_ascii=False).encode())

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/history" or (archive_db is not None and url.path == "/"):
                self.write_response(200, (ROOT / "web" / "history.html").read_bytes(),
                                    "text/html; charset=utf-8")
                return
            if url.path == "/api/history":
                try:
                    query = parse_qs(url.query, keep_blank_values=True, max_num_fields=10)
                    if archive_db is not None:
                        with contextlib.closing(history_dashboard.read_only(archive_db)) as conn:
                            page = history_dashboard.read_page(conn, query)
                    else:
                        with current() as active, active.write_lock:
                            page = history_dashboard.read_page(active.conn, query)
                except ValueError as error:
                    self.send_json(400, {"error": str(error)})
                except sqlite3.Error:
                    self.send_json(503, {"error": "Tạm thời không đọc được tệp SQLite."})
                else:
                    page["archive"] = archive_db is not None
                    self.send_json(200, page)
                return
            if archive_db is not None:
                self.send_error(404)
                return
            if url.path == "/":
                self.write_response(200, (ROOT / "web" / "load.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/metrics":
                with current() as active:
                    metrics = active.status()
                self.send_json(200, metrics)
            elif ingest.live and url.path == "/simulation.js":
                self.write_response(200, (ROOT / "web" / "simulation.js").read_bytes(),
                                    "text/javascript; charset=utf-8")
            elif ingest.live and url.path == "/fleet":
                with current() as active:
                    fleet = active.fleet
                self.send_json(200, fleet)
            elif url.path == "/api/routes":
                with current() as active:
                    catalog = active.route_directory
                self.send_json(200, catalog)
            elif ingest.live and url.path == "/api/published-trip":
                try:
                    params = parse_qs(url.query, max_num_fields=3)
                    city = params["city"][0]
                    route_id = int(params["route"][0])
                    direction = params["direction"][0]
                    if direction not in ("outbound", "inbound"):
                        raise ValueError
                except (KeyError, ValueError):
                    self.send_json(400, {"error": "Cần thành phố, mã tuyến và chiều hợp lệ."})
                    return
                with current() as active, active.write_lock:
                    detail = route_catalog.published_trip(active.conn, city, route_id, direction)
                self.send_json(200, detail)
            elif ingest.live and url.path in MAP_ASSETS:
                path, content_type = MAP_ASSETS[url.path]
                self.write_response(200, (ROOT / "web" / path).read_bytes(), content_type)
            elif ingest.live and url.path == "/track":
                try:
                    vehicle = int(parse_qs(url.query).get("vehicle", [""])[0])
                except ValueError:
                    vehicle = 0
                if 1 <= vehicle <= ingest.vehicle_count:
                    with current() as active:
                        track = active.history(vehicle)
                        track["route_id"] = active.fleet[vehicle - 1][2]
                    self.send_json(200, track)
                else:
                    self.send_error(400)
            else:
                self.send_error(404)

        def do_POST(self):
            if archive_db is not None or self.path != "/ingest":
                self.send_error(404)
                return
            if self.headers.get("X-Load-Key") != capability:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 1 <= length <= MAX_BODY:
                    self.send_error(413)
                    return
                data = self.rfile.read(length)
                if len(data) != length:
                    raise ValueError("Lô bị cắt giữa chừng")
                with current() as active, active.handling():
                    inserted = active.accept(json.loads(data), length)
                self.send_json(200, {"stored": inserted})
            except (ValueError, UnicodeError):
                with current() as active, active.metrics_lock:
                    active.metrics["error_count"] += 1
                self.send_error(400)
            except sqlite3.Error:
                with current() as active, active.metrics_lock:
                    active.metrics["error_count"] += 1
                self.send_error(500)

        def log_message(self, fmt, *args):
            pass

    return Handler


class LoadServer(ThreadingHTTPServer):
    request_queue_size = 128

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        return sock, addr


def serve_history(path, port, parser):
    if not 0 <= port <= 65535:
        parser.error("--port phải nằm trong khoảng 0 đến 65535.")
    try:
        with contextlib.closing(history_dashboard.read_only(path)) as conn:
            history_dashboard.validate_database(conn)
    except ValueError as error:
        parser.error(str(error))
    except (sqlite3.Error, OSError):
        parser.error(f"Không đọc được tệp SQLite: {path}")
    with LoadServer(("127.0.0.1", port), handler_for(None, None, archive_db=path)) as server:
        print(f"Lịch sử GPS http://127.0.0.1:{server.server_port}/history", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0


def make_sample(vehicle, seq, t0, centers):
    center_lat, center_lon = centers[(vehicle - 1) % len(centers)]
    lat = center_lat + (vehicle * 37 + seq * 53) % 32_000 - 16_000
    lon = center_lon + (vehicle * 71 + seq * 89) % 32_000 - 16_000
    return [vehicle, seq, t0 + (seq - 1) * GPS_INTERVAL_S * 1000, lat, lon]


class BatchSender:
    """Send batches over one keep-alive connection per worker thread.

    Opening a fresh TCP connection for every batch makes Windows drop SYNs
    after a few hundred connections (WinError 10060) and aborts the run, so
    reuse the socket and only reconnect when it is closed.
    """

    def __init__(self, port, capability):
        self.port = port
        self.capability = capability
        self.local = threading.local()
        self.connections = []
        self.lock = threading.Lock()

    def connection(self):
        conn = getattr(self.local, "conn", None)
        if conn is not None:
            return conn
        failure = None
        for attempt in range(CONNECT_ATTEMPTS):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=CONNECT_TIMEOUT_S)
            try:
                conn.connect()
            except OSError as error:
                conn.close()
                failure = error
                time.sleep(0.2 * (attempt + 1))
                continue
            conn.sock.settimeout(RESPONSE_TIMEOUT_S)
            with self.lock:
                self.connections.append(conn)
            self.local.conn = conn
            return conn
        raise RuntimeError(f"Không mở được kết nối tới dashboard thử tải: {failure}")

    def drop(self):
        conn = getattr(self.local, "conn", None)
        self.local.conn = None
        if conn is None:
            return
        conn.close()
        with self.lock:
            if conn in self.connections:
                self.connections.remove(conn)

    def send(self, rows):
        payload = json.dumps(rows, separators=(",", ":")).encode()
        started = time.perf_counter()
        for attempt in range(2):
            conn = self.connection()
            try:
                conn.request("POST", "/ingest", payload,
                             {"X-Load-Key": self.capability, "Content-Type": "application/json"})
                response = conn.getresponse()
                raw = response.read()
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status} khi gửi GPS")
                return json.loads(raw)["stored"], (time.perf_counter() - started) * 1000
            except (http.client.HTTPException, OSError):
                self.drop()
                if attempt:
                    raise
        raise RuntimeError("Không gửi được lô GPS")

    def close(self):
        with self.lock:
            connections = self.connections
            self.connections = []
        for conn in connections:
            conn.close()


def run_worker(index, args, sender, batches_per_round, t0, centers):
    times = []
    stored = 0
    for number in range(index, batches_per_round * args.rounds, args.workers):
        seq, batch_idx = divmod(number, batches_per_round)
        first = batch_idx * args.batch + 1
        end = min(first + args.batch, args.vehicles + 1)
        rows = [make_sample(vehicle, seq + 1, t0, centers) for vehicle in range(first, end)]
        count, latency = sender.send(rows)
        stored += count
        times.append(latency)
    return stored, times


def run_live(pool, args, sender, started, t0, routes):
    def send_round_batch(first, seq, stamp):
        end = min(first + args.batch, args.vehicles + 1)
        rows = [live_gps.sample(vehicle, seq, stamp, routes, GPS_INTERVAL_S) for vehicle in range(first, end)]
        return sender.send(rows)

    stored = 0
    times = []
    for seq in range(1, args.rounds + 1):
        deadline = started + (seq - 1) * args.step_seconds
        delay = max(0, deadline - time.perf_counter())
        time.sleep(delay)
        stamp = t0 + (seq - 1) * GPS_INTERVAL_S * 1000
        futures = [pool.submit(send_round_batch, first, seq, stamp)
                   for first in range(1, args.vehicles + 1, args.batch)]
        for future in futures:
            count, latency = future.result()
            stored += count
            times.append(latency)
    return [(stored, times)]


def prepare_ingest(args, directory):
    db_path = directory / "gps_load.sqlite3"
    ingest = Ingest(db_path, args.vehicles, args.rounds, args.workers, args.live, has_fleet=bool(args.scenario))
    centers = CENTERS
    try:
        with ingest.conn:
            ingest.conn.execute("""
                CREATE TABLE run_info (
                    run_id TEXT PRIMARY KEY, scenario TEXT NOT NULL, mode TEXT NOT NULL,
                    created_ms INTEGER NOT NULL, interval_s INTEGER NOT NULL,
                    expected_samples INTEGER NOT NULL, state TEXT NOT NULL,
                    stored_samples INTEGER
                )
            """)
            ingest.conn.execute("INSERT INTO run_info VALUES (?, ?, ?, ?, ?, ?, 'waiting', NULL)", (
                uuid4().hex, args.scenario or "custom", "live_simulation" if args.live else "synthetic_burst",
                live_gps.now_ms(), GPS_INTERVAL_S, args.vehicles * args.rounds,
            ))
        if args.scenario:
            selected = {fleet.city: args.catalog[fleet.city] for fleet in args.fleets}
            ingest.route_directory = {
                city: {route_id: {"code": route.code, "name": route.name} for route_id, route in routes.items()}
                for city, routes in selected.items()
            }
            entries = list(fleet_entries(args.fleets, selected))
            centers = tuple(center for _, _, _, center, _ in entries)
            if args.live:
                routes = []
                ingest.fleet = []
                roads = {
                    (feature["properties"]["city"], feature["properties"]["route_id"],
                     feature["properties"]["direction"]): live_gps.RoadPath.from_feature(feature)
                    for feature in args.road_features
                }
                if args.station_aware:
                    with sqlite3.connect(ROOT / "route_catalog.sqlite3") as catalog_db:
                        stop_groups={}
                        for c,r,v,la,lo in catalog_db.execute("SELECT city,route_id,variant_id,latitude,longitude FROM published_stops ORDER BY sequence"):
                            stop_groups.setdefault((c,r,v),[]).append((la,lo))
                    for feature in args.road_features:
                        fp=feature["properties"]; key=(fp["city"],fp["route_id"],fp["direction"])
                        roads[key]=live_gps.StationRoad(roads[key],stop_groups.get((fp["city"],fp["route_id"],str(fp["variant_id"])),[]))
                for vehicle, city, route, _, wave in entries:
                    direction = "outbound" if wave % 2 == 0 else "inbound"
                    starts_now = wave < 2
                    initial_progress = 0 if starts_now else 0.1 * (1 + (wave - 2) // 2)
                    ingest.fleet.append((vehicle, city, route, direction, starts_now))
                    road=roads.get((city, route, direction))
                    if args.dynamic and not args.station_aware and road is not None:road=live_gps.DynamicRoad(road)
                    routes.append((initial_progress, road))
                ingest.simulated_routes = routes
                ingest.metrics.update(live=True, step_seconds=args.step_seconds, motion="station-aware" if args.station_aware else ("dynamic" if args.dynamic else "constant"))
            with ingest.conn:
                route_catalog.write_run_catalog(ingest.conn, selected, args.road_features)
                if args.live:
                    route_catalog.copy_published_data(ingest.conn, ROOT / "route_catalog.sqlite3", selected)
                live_columns = ", direction TEXT NOT NULL, starts_now INTEGER NOT NULL" if args.live else ""
                ingest.conn.execute(f"""
                    CREATE TABLE fleet (
                        vehicle_id INTEGER PRIMARY KEY, city TEXT NOT NULL, route_id INTEGER NOT NULL
                        {live_columns}, FOREIGN KEY (city, route_id) REFERENCES routes(city, route_id)
                    )
                """)
                ingest.conn.execute("CREATE INDEX fleet_by_route ON fleet(city, route_id)")
                if args.live:
                    ingest.conn.executemany("INSERT INTO fleet VALUES (?, ?, ?, ?, ?)", ingest.fleet)
                    ingest.conn.execute("""
                        CREATE VIEW trips AS
                        SELECT fleet.vehicle_id AS trip_id, fleet.vehicle_id, fleet.city, routes.route_code,
                               fleet.direction, fleet.starts_now, route_shapes.source_url AS shape_source
                        FROM fleet JOIN routes USING (city, route_id)
                        LEFT JOIN route_shapes USING (city, route_id, direction)
                    """)
                else:
                    ingest.conn.executemany(
                        "INSERT INTO fleet VALUES (?, ?, ?)",
                        ((vehicle, city, route) for vehicle, city, route, _, _ in entries),
                    )
            ingest.metrics.update(
                scenario=args.scenario, scenario_label=args.scenario_label,
                interval_s=GPS_INTERVAL_S, simulated_minutes=args.rounds * GPS_INTERVAL_S / 60,
                operating_hours=OPERATING_HOURS_PER_DAY,
                daily_samples=args.vehicles * OPERATING_HOURS_PER_DAY * 3600 // GPS_INTERVAL_S,
                cities=[
                    dict(city=fleet.city, vehicles=fleet.vehicles, routes=len(selected[fleet.city]),
                         expected=fleet.vehicles * args.rounds, verified=None)
                    for fleet in args.fleets
                ],
            )
        if args.cloud_ready:
            from cloud_sync import enable_queue
            enable_queue(ingest.conn)
    except BaseException:
        ingest.conn.close()
        raise
    return ingest, centers


def measure_run(args, directory, ingest, centers, server, capability):
    db_path = directory / "gps_load.sqlite3"
    batches = math.ceil(args.vehicles / args.batch)
    t0 = int(time.time() * 1000)
    if args.scenario and not args.live:
        t0 -= (args.rounds - 1) * GPS_INTERVAL_S * 1000
    sender = BatchSender(server.server_port, capability)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            with ingest.metrics_lock:
                ingest.started = time.perf_counter()
                ingest.metrics["state"] = "running"
            try:
                if args.live:
                    completed = run_live(pool, args, sender, ingest.started, t0, ingest.simulated_routes)
                else:
                    futures = [
                        pool.submit(run_worker, index, args, sender, batches, t0, centers)
                        for index in range(args.workers)
                    ]
                    completed = [task.result() for task in futures]
            except BaseException:
                with ingest.write_lock, ingest.conn:
                    stored_now = ingest.conn.execute("SELECT COUNT(*) FROM gps").fetchone()[0]
                    ingest.conn.execute(
                        "UPDATE run_info SET state='failed', stored_samples=?", (stored_now,)
                    )
                with ingest.metrics_lock:
                    ingest.metrics["state"] = "failed"
                    ingest.metrics["elapsed_s"] = time.perf_counter() - ingest.started
                raise
    finally:
        sender.close()
    elapsed = time.perf_counter() - ingest.started
    stored = sum(count for count, _ in completed)
    latencies = sorted(ms for _, samples in completed for ms in samples)
    p95 = latencies[math.ceil(.95 * len(latencies)) - 1] if latencies else None
    with ingest.write_lock:
        verified, distinct_vehicles = ingest.conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT vehicle_id) FROM gps"
        ).fetchone()
    complete = stored == verified == args.vehicles * args.rounds and distinct_vehicles == args.vehicles
    if args.scenario:
        with ingest.write_lock:
            city_rows = ingest.conn.execute("""
                SELECT fleet.city, COUNT(*), COUNT(DISTINCT gps.vehicle_id),
                       COUNT(DISTINCT fleet.route_id)
                FROM gps JOIN fleet USING (vehicle_id)
                GROUP BY fleet.city
            """).fetchall()
        city_totals = {
            city: (samples, vehicles, routes) for city, samples, vehicles, routes in city_rows
        }
        cities = []
        for city in ingest.metrics["cities"]:
            counts = city_totals.get(city["city"], (0, 0, 0))
            complete &= counts == (city["expected"], city["vehicles"], city["routes"])
            cities.append(dict(city, verified=counts[0], verified_vehicles=counts[1],
                               verified_routes=counts[2]))
    state = "done" if complete else "failed"
    with ingest.write_lock, ingest.conn:
        ingest.conn.execute("UPDATE run_info SET state=?, stored_samples=?", (state, verified))
    with ingest.write_lock:
        ingest.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    with ingest.metrics_lock:
        ingest.metrics.update(state=state, elapsed_s=elapsed,
                              verified=verified, p95_ms=p95, db_bytes=db_path.stat().st_size)
        if args.scenario:
            ingest.metrics["cities"] = cities
    result = ingest.status()
    print(f"SQLite đối soát: {verified:,} mẫu / {distinct_vehicles:,} xe", flush=True)
    if args.scenario:
        for city in result["cities"]:
            print(f"  {city['city']}: {city['verified']:,} mẫu, "
                  f"{city['verified_vehicles']:,} xe, {city['verified_routes']:,} tuyến", flush=True)
        print(f"Mô hình {OPERATING_HOURS_PER_DAY} giờ/ngày: "
              f"{result['daily_samples']:,} mẫu/ngày | SQLite {result['db_bytes'] / 2**20:,.2f} MiB",
              flush=True)
    if p95 is not None:
        print(f"{elapsed:.2f}s | {result['rate']:,.0f} mẫu/s | p95 ACK {p95:.1f} ms | "
              f"{result['batches']:,} lô | đỉnh {result['peak_active']} yêu cầu đang xử lý", flush=True)
    if args.output:
        (directory / "result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"Đã lưu SQLite và kết quả trong {directory}", flush=True)
    return complete


def execute(args, directory):
    import secrets

    capability = secrets.token_hex(24)
    ingest, centers = prepare_ingest(args, directory)
    try:
        server = LoadServer(("127.0.0.1", args.port), handler_for(ingest, capability))
    except OSError:
        ingest.conn.close()
        raise
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        print(f"Dashboard thử tải http://127.0.0.1:{server.server_port}", flush=True)
        if args.scenario:
            print(args.scenario_label, flush=True)
        print(f"{args.vehicles:,} xe × {args.rounds} mẫu/xe, tối đa {args.workers} luồng gửi.", flush=True)
        time.sleep(args.countdown)
        complete = measure_run(args, directory, ingest, centers, server, capability)
        if args.hold:
            print("Nhấn Ctrl+C để đóng dashboard.", flush=True)
            while True:
                time.sleep(1)
        return 0 if complete else 1
    except KeyboardInterrupt:
        print("Đã dừng giữa chừng: tệp SQLite không đối soát được, cần chạy lại.", flush=True)
        return 130
    except Exception:
        print("Lượt chạy bị lỗi: tệp SQLite không đối soát được, cần chạy lại.", flush=True)
        raise
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        ingest.conn.close()


def add_arguments(parser):
    parser.add_argument("--scenario", choices=SCENARIOS, default="hcm-all")
    parser.add_argument("--rounds", type=int, default=SCENARIO_ROUNDS, help="Số mẫu mỗi xe")
    parser.add_argument("--live", action="store_true", default=True, help="Bật GPS mô phỏng và lọc Kalman")
    parser.add_argument("--station-aware",action="store_true",help="Chiếu trạm snapshot lên đường, mô phỏng dừng bến/tăng tốc/phanh")
    parser.add_argument("--dynamic",action="store_true",help="Mô phỏng dừng bến, tăng tốc, phanh theo profile 60 giây; không dùng lịch service-day")
    parser.add_argument("--interval-seconds", type=int, default=10, help="Chu kỳ GPS mô phỏng, khác thời gian chờ trình diễn")
    parser.add_argument("--step-seconds", type=float, default=1.0,
                        help="Khoảng chờ thực giữa hai đợt trong chế độ --live")
    parser.add_argument("--workers", type=int, default=12, help="Số luồng HTTP song song")
    parser.add_argument("--batch", type=int, default=1000, help="Số mẫu mỗi yêu cầu HTTP")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--countdown", type=int, default=0, help="Chờ trước khi bắt đầu (giây)")
    parser.add_argument("--hold", action="store_true", help="Giữ dashboard sau khi chạy xong")
    parser.add_argument("--cloud-ready", action="store_true",
                        help="Tạo hàng đợi GPS bền vững để cloud_sync.py đọc (cần --output)")
    parser.add_argument("--output", type=Path, help="Thư mục mới để giữ SQLite và kết quả")


def run(args, parser):
    global GPS_INTERVAL_S
    if not 1 <= args.interval_seconds <= 120:
        parser.error("--interval-seconds phải từ 1 đến 120")
    GPS_INTERVAL_S = args.interval_seconds
    if args.cloud_ready and not args.output:
        parser.error("--cloud-ready cần --output để giữ dữ liệu và phục hồi.")
    if not 0 <= args.step_seconds <= 60:
        parser.error("--step-seconds phải trong khoảng 0 đến 60.")
    args.catalog = route_catalog.routes_by_city(ROOT / "route_catalog.sqlite3")
    data = json.loads((ROOT / "web" / "demo-routes.geojson").read_text(encoding="utf-8"))
    args.road_features = data["features"]
    args.scenario_label, args.fleets = SCENARIOS[args.scenario]
    args.vehicles = sum(fleet.vehicles for fleet in args.fleets)
    if not (1 <= args.vehicles <= 5_000_000 and 1 <= args.rounds
            and args.vehicles * args.rounds <= 10_000_000 and 1 <= args.workers <= 64
            and 1 <= args.batch <= MAX_BATCH and 0 <= args.port <= 65535 and args.countdown >= 0):
        parser.error("Tham số ngoài phạm vi của bài thử tải cục bộ.")
    if args.output:
        try:
            args.output.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            parser.error("--output cần tên thư mục mới.")
        return execute(args, args.output)
    with tempfile.TemporaryDirectory(prefix="bus-gps-load-") as tmp:
        return execute(args, Path(tmp))


def main():
    console.enable_utf8()
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run(parser.parse_args(), parser)


if __name__ == "__main__":
    raise SystemExit(main())
