"""Export a completed HCM GPS run to a JSON Lines gzip archive."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import re
import sqlite3

import console
from history_dashboard import read_only


FIELDS = (
    ("run_id", "STRING", "REQUIRED"),
    ("vehicle_id", "INTEGER", "REQUIRED"),
    ("seq", "INTEGER", "REQUIRED"),
    ("city", "STRING", "REQUIRED"),
    ("route_code", "STRING", "REQUIRED"),
    ("direction", "STRING", "REQUIRED"),
    ("captured_at", "TIMESTAMP", "REQUIRED"),
    ("received_at", "TIMESTAMP", "REQUIRED"),
    ("lat_e6", "INTEGER", "NULLABLE"),
    ("lon_e6", "INTEGER", "NULLABLE"),
    ("kf_lat_e6", "INTEGER", "NULLABLE"),
    ("kf_lon_e6", "INTEGER", "NULLABLE"),
    ("speed_est_kmh", "FLOAT", "NULLABLE"),
    ("data_source", "STRING", "REQUIRED"),
)
RUN_ID = re.compile(r"[0-9a-f]{32}")


def completed_run(conn):
    conn.row_factory = sqlite3.Row
    meta = conn.execute("SELECT * FROM run_info").fetchone()
    if meta is None or not RUN_ID.fullmatch(meta["run_id"] or "") or meta["mode"] != "live_simulation":
        raise ValueError("Cần tệp SQLite của lượt load-test --live (bảng run_info hợp lệ).")
    if meta["scenario"] == "service-day":
        raise ValueError("DB theo giờ dùng sync_day.py hoặc cloud_sync.py; archive-local dành cho demo cũ.")
    if meta["state"] != "done" or meta["stored_samples"] != meta["expected_samples"]:
        stored = meta["stored_samples"]
        if stored is None:
            stored = conn.execute("SELECT COUNT(*) FROM gps").fetchone()[0]
        raise ValueError(
            f"Lượt load-test chưa đối soát xong (state={meta['state']}, "
            f"{stored:,}/{meta['expected_samples']:,} mẫu). "
            "Hãy chạy lại load-test đến khi báo SQLite đối soát rồi mới xuất."
        )
    return dict(meta)


def time_string(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec="milliseconds")


def export_archive(path, target):
    """Stream JSONL to disk without holding GPS history in memory."""
    with closing(read_only(path)) as conn:
        run = completed_run(conn)
        rows = conn.execute("""
            SELECT g.vehicle_id, g.seq, f.city, r.route_code, f.direction,
                   g.captured_ms, g.received_ms, g.lat_e6, g.lon_e6,
                   g.kf_lat_e6, g.kf_lon_e6, g.speed_est_kmh
            FROM gps AS g
            JOIN fleet AS f USING (vehicle_id)
            JOIN routes AS r USING (city, route_id)
            ORDER BY g.vehicle_id, g.seq
        """)
        names = [name for name, _, _ in FIELDS[1:-1]]
        count = 0
        file = target.open("xb")
        try:
            with file:
                with gzip.GzipFile(fileobj=file, filename="", mode="wb", mtime=0) as packed:
                    with io.TextIOWrapper(packed, encoding="utf-8", newline="\n") as output:
                        for row in rows:
                            item = dict(zip(names, row))
                            for column in ("captured_at", "received_at"):
                                item[column] = time_string(item[column])
                            item["run_id"] = run["run_id"]
                            item["data_source"] = "live_simulation"
                            output.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                            count += 1
            if count != run["stored_samples"]:
                raise ValueError("Số mẫu xuất không khớp SQLite.")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    return run



def main():
    console.enable_utf8()
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    archive = modes.add_parser("archive-local")
    archive.add_argument("--db", type=Path, required=True)
    archive.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        run = export_archive(args.db, args.out)
    except FileExistsError:
        parser.exit(1, f"Tệp {args.out} đã tồn tại, hãy chọn tên khác cho --out.\n")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"run_id": run["run_id"], "rows": run["stored_samples"]}))


if __name__ == "__main__":
    main()
