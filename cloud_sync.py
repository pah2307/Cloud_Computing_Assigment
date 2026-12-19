"""Durable, incremental GPS archive worker. Runs separately from the GPS server."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

import console
from cloud_pipeline import FIELDS, RUN_ID, time_string
from history_dashboard import read_only

ROOT = Path(__file__).resolve().parent
NAMES = [name for name, _, _ in FIELDS[1:-1]]


def enable_queue(conn):
    """Called before ingestion. The queue row and GPS row commit together."""
    with conn:
        conn.execute("""CREATE TABLE cloud_queue (
            id INTEGER PRIMARY KEY, vehicle_id INTEGER NOT NULL, seq INTEGER NOT NULL,
            UNIQUE(vehicle_id, seq),
            FOREIGN KEY(vehicle_id, seq) REFERENCES gps(vehicle_id, seq)
        )""")
        conn.execute("""CREATE TRIGGER cloud_enqueue AFTER INSERT ON gps
            BEGIN
                INSERT INTO cloud_queue(vehicle_id, seq) VALUES (NEW.vehicle_id, NEW.seq);
            END""")
        # Also marks the source schema ready; no network operations on this connection.


def log(message):
    print(f"[{datetime.now().astimezone():%H:%M:%S %d/%m/%y}] {message}", flush=True)


@contextmanager
def locked(conn):
    """Serialize workers sharing a checkpoint; lock only the separate state DB."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def source_info(conn):
    conn.row_factory = sqlite3.Row
    info = conn.execute("SELECT * FROM run_info").fetchone()
    if not info or not RUN_ID.fullmatch(info["run_id"] or "") or info["mode"] != "live_simulation":
        raise ValueError("Cần SQLite live_simulation hợp lệ.")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='cloud_enqueue'").fetchone():
        raise ValueError("SQLite chưa có hàng đợi cloud. Chạy load-test mới với --cloud-ready.")
    return info


def state_open(path, run_id, destination):
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA synchronous=FULL")
        with locked(conn):
            conn.execute("""CREATE TABLE IF NOT EXISTS checkpoint (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                run_id TEXT NOT NULL, destination TEXT NOT NULL,
                last_id INTEGER NOT NULL, uploaded_rows INTEGER NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS pending (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                first_id INTEGER NOT NULL, last_id INTEGER NOT NULL,
                rows INTEGER NOT NULL, object_key TEXT NOT NULL, digest TEXT NOT NULL,
                payload BLOB NOT NULL
            )""")
            conn.execute("INSERT OR IGNORE INTO checkpoint VALUES (1, ?, ?, 0, 0)",
                         (run_id, destination))
            bound = conn.execute("SELECT run_id, destination FROM checkpoint").fetchone()
            if bound != (run_id, destination):
                raise ValueError("Checkpoint thuộc lượt chạy/đích khác; không được tái sử dụng.")
        return conn
    except BaseException:
        conn.close()
        raise


def progress(state):
    return state.execute("SELECT last_id, uploaded_rows FROM checkpoint").fetchone()


def stage(source, state, info, limit):
    """Persist exact bytes and object key before performing any network request."""
    with locked(state):
        if state.execute("SELECT 1 FROM pending").fetchone():
            return True
        cursor, _ = progress(state)
        day_mode = info["scenario"] == "service-day" if "scenario" in info.keys() else False
        direction = "g.direction" if day_mode else "f.direction"
        trip_field = ", g.trip_id" if day_mode else ""
        records = source.execute(f"""
            SELECT q.id, g.vehicle_id, g.seq, f.city, r.route_code, {direction},
                   g.captured_ms, g.received_ms, g.lat_e6, g.lon_e6,
                   g.kf_lat_e6, g.kf_lon_e6, g.speed_est_kmh {trip_field}
            FROM cloud_queue q JOIN gps g USING(vehicle_id, seq)
            JOIN fleet f USING(vehicle_id) JOIN routes r USING(city, route_id)
            WHERE q.id > ? ORDER BY q.id LIMIT ?
        """, (cursor, limit)).fetchall()
        if not records:
            return False
        lines = []
        for row in records:
            item = dict(zip(NAMES, tuple(row)[1:]))
            for field in ("captured_at", "received_at"):
                item[field] = time_string(item[field])
            item.update(run_id=info["run_id"], data_source="live_simulation")
            if day_mode:
                item.update(trip_id=row[-1], data_source="service_day_simulation")
            lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
        payload = gzip.compress(("\n".join(lines) + "\n").encode("utf-8"), mtime=0)
        digest = hashlib.sha256(payload).hexdigest()
        first, last = records[0][0], records[-1][0]
        if first != cursor + 1 or last - first + 1 != len(records):
            raise ValueError("Hàng đợi cloud bị thiếu ID; dừng để tránh bỏ sót GPS.")
        day = datetime.fromtimestamp(info["created_ms"] / 1000, timezone.utc).strftime("%Y-%m-%d")
        prefix = f"live/{day}/{info['run_id']}"
        if day_mode:
            slot = datetime.fromtimestamp(info["created_ms"] / 1000, timezone(timedelta(hours=7)))
            prefix = f"service-day/{slot:%Y-%m-%d}/{slot:%H%M}/{info['run_id']}"
        key = f"{prefix}/gps_{first:012d}_{last:012d}.jsonl.gz"
        state.execute("INSERT INTO pending VALUES (1, ?, ?, ?, ?, ?, ?)",
                      (first, last, len(records), key, digest, payload))
        return True


def deliver(state, store):
    # Lock across the remote operation to prevent two workers sending the same pending batch.
    with locked(state):
        pending = state.execute("""SELECT first_id, last_id, rows, object_key, digest, payload
                                   FROM pending""").fetchone()
        if not pending:
            return 0
        first, last, count, key, digest, payload = pending
        if first != progress(state)[0] + 1 or hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("Checkpoint/payload không hợp lệ.")
        store.ensure(key, payload, digest, count)
        state.execute("UPDATE checkpoint SET last_id=?, uploaded_rows=uploaded_rows+? WHERE singleton=1",
                      (last, count))
        state.execute("DELETE FROM pending")
    log(f"SYNC OK: +{count:,} mẫu | tổng {progress(state)[1]:,} | {key}")
    return count


class LocalStore:
    """Offline integration test backend. Does not contact Backblaze."""
    def __init__(self, directory):
        self.directory = directory.resolve()
        self.identity = "local:" + str(self.directory)

    def ensure(self, key, payload, digest, count):
        path = self.directory / key
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError("File đích đã tồn tại với nội dung khác.")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)


class B2Store:
    def __init__(self, client, bucket, endpoint):
        self.client = client
        self.bucket = bucket
        self.identity = f"b2:{endpoint}/{bucket}"

    def ensure(self, key, payload, digest, count):
        # HEAD detects a previous successful PUT even when its response was lost.
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except Exception as error:
            response = getattr(error, "response", {})
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = str(response.get("Error", {}).get("Code", ""))
            if status != 404 and code not in {"404", "NoSuchKey", "NotFound"}:
                raise
        else:
            if (head.get("Metadata", {}).get("sha256") != digest
                    or head.get("ContentLength") != len(payload)):
                raise ValueError("Object B2 đã tồn tại nhưng checksum/kích thước khác; không ghi đè.")
            return
        self.client.put_object(Bucket=self.bucket, Key=key, Body=payload,
                               ContentType="application/gzip",
                               Metadata={"sha256": digest, "rows": str(count)})


def b2_from_env():
    import boto3
    from botocore.config import Config
    from dotenv import load_dotenv
    from urllib.parse import urlsplit

    load_dotenv(ROOT / ".env")
    keys = ("B2_BUCKET", "B2_ENDPOINT", "B2_REGION", "B2_KEY_ID", "B2_APPLICATION_KEY")
    values = {key: os.getenv(key, "").strip() for key in keys}
    missing = [key for key in keys if not values[key]]
    if missing:
        raise ValueError("Thiếu cấu hình .env: " + ", ".join(missing))
    endpoint = values["B2_ENDPOINT"].rstrip("/")
    url = urlsplit(endpoint)
    if (url.scheme != "https" or not url.hostname or
            url.hostname != f"s3.{values['B2_REGION']}.backblazeb2.com" or
            url.netloc != url.hostname or url.path or url.query or url.fragment):
        raise ValueError("B2_ENDPOINT phải là HTTPS S3 endpoint Backblaze khớp B2_REGION.")
    # Disable automatic SDK retries: retry via durable pending + HEAD instead.
    client = boto3.client("s3", endpoint_url=endpoint, region_name=values["B2_REGION"],
                          aws_access_key_id=values["B2_KEY_ID"],
                          aws_secret_access_key=values["B2_APPLICATION_KEY"],
                          config=Config(signature_version="s3v4", connect_timeout=5,
                                        read_timeout=15, retries={"total_max_attempts": 1},
                                        request_checksum_calculation="when_required",
                                        response_checksum_validation="when_required",
                                        s3={"addressing_style": "path"}))
    return B2Store(client, values["B2_BUCKET"], endpoint)


def sync_loop(source, state, info, store, interval, batch, once=False):
    while True:
        start = time.monotonic()
        try:
            # Bounded work: catch up immediately when backlog is large.
            for _ in range(20):
                if not stage(source, state, info, batch):
                    break
                deliver(state, store)
            last, count = progress(state)
            run_state = source.execute("SELECT state FROM run_info").fetchone()[0]
            max_id = source.execute("SELECT COALESCE(MAX(id), 0) FROM cloud_queue").fetchone()[0]
            if last > max_id:
                raise ValueError("SQLite nguồn bị thay đổi/cắt mất dữ liệu.")
            log(f"Đã đồng bộ {count:,} | còn {max_id-last:,} mẫu | trạng thái {run_state}")
            if last == max_id:
                if once or run_state in ("done", "failed"):
                    return 0
            else:
                continue
        except ValueError:
            raise
        except Exception as error:
            # Do not print raw exceptions, which could contain credential/configuration data.
            code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
            log(f"SYNC RETRY: {type(error).__name__} {code} | giữ nguyên pending, thử lại sau {interval:g}s")
            if once:
                return 1
            time.sleep(interval)
            continue
        time.sleep(max(0, interval - (time.monotonic() - start)))


def main():
    console.enable_utf8()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--batch", type=int, default=10000)
    parser.add_argument("--once", action="store_true", help="Đồng bộ backlog rồi thoát; lỗi trả mã 1")
    parser.add_argument("--local-dir", type=Path, help="Mô phỏng cloud bằng thư mục, không dùng API")
    args = parser.parse_args()
    if not 0.1 <= args.interval <= 3600 or not 1 <= args.batch <= 50000:
        parser.error("Interval 0.1–3600; batch 1–50000.")
    try:
        if not args.db.is_file():
            raise ValueError("Chưa có SQLite. Hãy chạy Terminal 1 đến khi dashboard xuất hiện.")
        store = LocalStore(args.local_dir) if args.local_dir else b2_from_env()
        state_path = args.db.with_name(args.db.name + (".local-sync.sqlite3" if args.local_dir else ".b2-sync.sqlite3"))
        with closing(read_only(args.db)) as source:
            info = source_info(source)
            with closing(state_open(state_path, info["run_id"], store.identity)) as state:
                log(f"Worker bắt đầu | run={info['run_id']} | checkpoint={state_path.name}")
                return sync_loop(source, state, info, store, args.interval, args.batch, args.once)
    except KeyboardInterrupt:
        log("Đã dừng worker. Chạy lại cùng lệnh để tiếp tục.")
        return 130
    except (ValueError, sqlite3.Error, ImportError, OSError) as error:
        print(f"ERROR: {error}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
