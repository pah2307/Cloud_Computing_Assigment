"""Real-clock service-day simulator (Vietnam UTC+7), hourly SQLite partitions."""
import argparse
from contextlib import closing
from datetime import datetime, date, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from uuid import uuid4, uuid5, UUID

import cloud_sync
import console
import live_gps
import load_demo
import route_catalog
import history_dashboard

TZ = timezone(timedelta(hours=7))
ROOT = Path(__file__).resolve().parent
INTERVAL = 10
TURNAROUND = 300
DAYS = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]


def window(text, day):
    text = text or ""
    times = re.search(r"(\d\d):(\d\d)\s*-\s*(\d\d):(\d\d)", text)
    if not times:
        return None
    listed = re.findall(r"\b(?:T[2-7]|CN)\b", text)
    if listed and DAYS[day.weekday()] not in listed:
        return None
    h,m,h2,m2 = map(int,times.groups())
    start, end = h*3600+m*60,h2*3600+m2*60
    if end < start:
        end += 86400
    return max(18000,start), end


def build_plan(day, directory):
    directory.mkdir(parents=True, exist_ok=False)
    midnight = int(datetime.combine(day, datetime.min.time(), TZ).timestamp())
    catalog = route_catalog.routes_by_city(ROOT / "route_catalog.sqlite3")
    entries = list(load_demo.fleet_entries((load_demo.HCMC,), catalog))
    features=json.loads((ROOT/"web/demo-routes.geojson").read_text(encoding="utf-8"))["features"]
    roads={(p["city"],p["route_id"],p["direction"]):live_gps.RoadPath.from_feature(f)
           for f in features for p in [f["properties"]]}
    with closing(sqlite3.connect(ROOT/"route_catalog.sqlite3")) as c:
        variants={(city,r,d):(s,h) for city,r,d,s,h in c.execute(
            "SELECT city,route_id,direction,schedule,headway FROM published_variants WHERE is_map_variant=1")}
    fleet=[]; trip=[]; route_rows=[]
    for city,routes in catalog.items():
        for r,route in routes.items():
            route_rows.append((city,r,route.code,route.name))
    for vehicle,city,r,_,wave in entries:
        direction="outbound" if wave%2==0 else "inbound"
        fleet.append((vehicle,city,r,direction))
        def spec(d):
            road=roads.get((city,r,d))
            v=variants.get((city,r,d))
            w=window(v[0],day) if v else None
            if road is None or w is None or w[0]>w[1]:
                return None
            h=re.findall(r"\d+",v[1] or "")
            return (*w, max(60,round(road.duration_s)), max(60,int(h[0])*60) if h else 600)
        specs={d:spec(d) for d in ("outbound","inbound")}
        if specs[direction] is None:
            direction="inbound" if direction=="outbound" else "outbound"
        spec0=specs[direction]
        if not spec0:
            continue
        now=spec0[0]+(wave//2)*spec0[3]
        while True:
            current=specs[direction]
            if not current:
                break
            start=max(now,current[0])
            if start>current[1]:
                break
            end=start+current[2]
            trip.append((len(trip)+1,vehicle,city,r,direction,midnight+start,midnight+end))
            other="inbound" if direction=="outbound" else "outbound"
            if specs[other] and max(end+TURNAROUND,specs[other][0])<=specs[other][1]:
                direction=other
                now=end+TURNAROUND
            else:
                # Untracked return/deadhead before another same-direction trip.
                now=end+TURNAROUND+current[2]
    last=max([midnight+18000]+[t[-1] for t in trip])
    hours=range(midnight+18000, max(midnight+21600, ((last+3599)//3600)*3600),3600)
    with closing(sqlite3.connect(directory/"schedule.sqlite3")) as c, c:
        c.executescript("""CREATE TABLE plan(id TEXT PRIMARY KEY, service_date TEXT);
            CREATE TABLE routes(city TEXT,route_id INTEGER,route_code TEXT,route_name TEXT,PRIMARY KEY(city,route_id));
            CREATE TABLE fleet(vehicle_id INTEGER PRIMARY KEY,city TEXT,route_id INTEGER,direction TEXT);
            CREATE TABLE trips(trip_id INTEGER PRIMARY KEY,vehicle_id INTEGER,city TEXT,route_id INTEGER,
                direction TEXT,departure_s INTEGER,arrival_s INTEGER);
            CREATE INDEX trips_time ON trips(departure_s,arrival_s);
            CREATE TABLE slots(start_s INTEGER PRIMARY KEY,end_s INTEGER,path TEXT UNIQUE);""")
        plan_id=uuid4().hex
        c.execute("INSERT INTO plan VALUES(?,?)",(plan_id,str(day)))
        c.executemany("INSERT INTO routes VALUES(?,?,?,?)",route_rows)
        c.executemany("INSERT INTO fleet VALUES(?,?,?,?)",fleet)
        c.executemany("INSERT INTO trips VALUES(?,?,?,?,?,?,?)",trip)
        for start in hours:
            name=datetime.fromtimestamp(start,TZ).strftime("%Y%m%d_%H%M")+".sqlite3"
            path=directory/name
            with closing(sqlite3.connect(path)) as out, out:
                out.execute("PRAGMA journal_mode=WAL")
                out.executescript("""CREATE TABLE gps(vehicle_id INTEGER,seq INTEGER,captured_ms INTEGER,
                    lat_e6 INTEGER,lon_e6 INTEGER,kf_lat_e6 INTEGER,kf_lon_e6 INTEGER,
                    received_ms INTEGER,speed_est_kmh REAL,trip_id INTEGER,direction TEXT,
                    PRIMARY KEY(vehicle_id,seq)) WITHOUT ROWID;
                    CREATE INDEX gps_by_time ON gps(captured_ms);
                    CREATE TABLE run_info(run_id TEXT PRIMARY KEY,scenario TEXT,mode TEXT,created_ms INTEGER,
                    interval_s INTEGER,expected_samples INTEGER,state TEXT,stored_samples INTEGER);
                    CREATE TABLE routes(city TEXT,route_id INTEGER,route_code TEXT,route_name TEXT,PRIMARY KEY(city,route_id));
                    CREATE TABLE fleet(vehicle_id INTEGER PRIMARY KEY,city TEXT,route_id INTEGER,direction TEXT);
                    CREATE TABLE trips(trip_id INTEGER PRIMARY KEY,vehicle_id INTEGER,city TEXT,route_id INTEGER,
                    direction TEXT,departure_s INTEGER,arrival_s INTEGER);
                    CREATE INDEX trips_time ON trips(departure_s,arrival_s);
                    CREATE TABLE slot(start_s INTEGER,end_s INTEGER);""")
                out.execute("INSERT INTO run_info VALUES(?,?,?,?,10,0,'waiting',NULL)",
                            (uuid5(UUID(plan_id),str(start)).hex,"service-day","live_simulation",start*1000))
                out.execute("INSERT INTO slot VALUES(?,?)",(start,start+3600))
                out.executemany("INSERT INTO routes VALUES(?,?,?,?)",route_rows)
                out.executemany("INSERT INTO fleet VALUES(?,?,?,?)",fleet)
                out.executemany("INSERT INTO trips VALUES(?,?,?,?,?,?,?)",
                                (t for t in trip if t[5]<start+3600 and t[6]>start))
                cloud_sync.enable_queue(out)
            c.execute("INSERT INTO slots VALUES(?,?,?)",(start,start+3600,name))
    print(f"Đã tạo {len(trip):,} chuyến dự kiến, {len(fleet):,} xe, {len(hours)} DB theo giờ.",flush=True)


def active_rows(c, stamp):
    return c.execute("""SELECT t.trip_id,t.vehicle_id,t.city,t.route_id,t.direction,t.departure_s,t.arrival_s,
                        r.route_code,r.route_name FROM trips t JOIN routes r USING(city,route_id)
                        WHERE departure_s<=? AND arrival_s>? ORDER BY vehicle_id""",(stamp,stamp)).fetchall()


def write_tick(conn, rows, stamp, roads, tracks):
    start=conn.execute("SELECT start_s FROM slot").fetchone()[0]
    seq=(stamp-start)//INTERVAL+1
    received=live_gps.now_ms()
    values=[]
    for trip,vehicle,city,route,direction,departure,arrival,*_ in rows:
        road=roads[(city,route,direction)]
        lat,lon=map(round,road.position(min(1,(stamp-departure)/(arrival-departure))))
        # Same deterministic GPS dropout/noise pattern as original simulator.
        import random
        rng=random.Random((vehicle<<32)+stamp)
        if 12 <= (seq+vehicle%7)%27 <=16:
            lat=lon=None
        else:
            lat=round(lat+rng.gauss(0,135)); lon=round(lon+rng.gauss(0,135))
        previous_id,previous=tracks.get(vehicle,(None,None))
        if previous_id!=trip or previous is None:
            previous=live_gps.Track(0,0,None,None)
        current=previous.advance(seq,stamp*1000,lat,lon)
        filtered=(round(current.lat.position),round(current.lon.position)) if current.lat is not None else (None,None)
        speed=None
        if previous.observed and current.observed:
            speed=history_dashboard.distance_speed_kmh((previous.lat.position,previous.lon.position),filtered,stamp*1000-previous.stamp)
        tracks[vehicle]=(trip,current)
        values.append((vehicle,seq,stamp*1000,lat,lon,*filtered,received,speed,trip,direction))
    with conn:
        conn.executemany("INSERT OR IGNORE INTO gps VALUES(?,?,?,?,?,?,?,?,?,?,?)",values)
        conn.execute("UPDATE run_info SET state='running'")
    return len(values)


def serve(directory, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path=="/":
                payload=(ROOT/"web/service_day.html").read_bytes(); mime="text/html; charset=utf-8"
            elif self.path in load_demo.MAP_ASSETS:
                name,mime=load_demo.MAP_ASSETS[self.path]
                payload=(ROOT/"web"/name).read_bytes()
            elif self.path=="/api/day":
                now=int(time.time())
                with closing(history_dashboard.read_only(directory/"schedule.sqlite3")) as c:
                    active=active_rows(c,now)
                    slots=c.execute("SELECT start_s,end_s,path FROM slots ORDER BY start_s").fetchall()
                    plan=c.execute("SELECT service_date FROM plan").fetchone()[0]
                    current=next((s for s in slots if s[0]<=now<s[1]),None)
                    counts=[]
                    for a,b,p in slots:
                        with closing(history_dashboard.read_only(directory/p)) as db:
                            counts.append([a,b,p,db.execute("SELECT COALESCE(MAX(id),0) FROM cloud_queue").fetchone()[0]])
                    positions=[]
                    if current:
                        with closing(history_dashboard.read_only(directory/current[2])) as db:
                            latest=db.execute("SELECT MAX(captured_ms) FROM gps").fetchone()[0]
                            if latest is not None and now*1000-latest<=30000:
                                positions=db.execute("""SELECT vehicle_id,kf_lat_e6,kf_lon_e6,trip_id
                                    FROM gps WHERE captured_ms=? AND kf_lat_e6 IS NOT NULL""",(latest,)).fetchall()
                    payload=json.dumps(dict(now=now,date=plan,active=len(active),trips=active,slot=current,slots=counts,positions=positions),ensure_ascii=False).encode()
                mime="application/json; charset=utf-8"
            else:
                self.send_error(404);return
            self.send_response(200);self.send_header("Content-Type",mime);self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(payload)));self.end_headers();self.wfile.write(payload)
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    print(f"Dashboard theo giờ thực: http://127.0.0.1:{server.server_port}",flush=True)
    return server


def realtime(directory,port):
    features=json.loads((ROOT/"web/demo-routes.geojson").read_text(encoding="utf-8"))["features"]
    roads={(p["city"],p["route_id"],p["direction"]):live_gps.RoadPath.from_feature(f)
           for f in features for p in [f["properties"]]}
    server=serve(directory,port)
    tracks={}; last_tick=None
    try:
        with closing(history_dashboard.read_only(directory/"schedule.sqlite3")) as plan:
            slots=plan.execute("SELECT start_s,end_s,path FROM slots ORDER BY start_s").fetchall()
            finalized=set()
            while True:
                now=int(time.time()); stamp=now//INTERVAL*INTERVAL
                for a,b,p in slots:
                    if now>=b and p not in finalized:
                        with closing(sqlite3.connect(directory/p)) as db, db:
                            n=db.execute("SELECT COUNT(*) FROM gps").fetchone()[0]
                            db.execute("UPDATE run_info SET state='done',expected_samples=?,stored_samples=?",(n,n))
                        finalized.add(p)
                current=next((s for s in slots if s[0]<=stamp<s[1]),None)
                if current and stamp!=last_tick:
                    active=active_rows(plan,stamp)
                    with closing(sqlite3.connect(directory/current[2])) as db:
                        # Avoid re-emitting current tick after restarting.
                        if not db.execute("SELECT 1 FROM gps WHERE captured_ms=? LIMIT 1",(stamp*1000,)).fetchone():
                            values=write_tick(db,active,stamp,roads,tracks)
                            cloud_sync.log(f"{current[2]} | {values:,} xe đang chạy")
                    last_tick=stamp
                time.sleep(.25)
    except KeyboardInterrupt:
        print("Dừng mô phỏng. Chạy lại cùng thư mục để tiếp tục ở giờ hiện tại.",flush=True)
    finally:
        server.shutdown();server.server_close()


def main():
    console.enable_utf8()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--date",type=date.fromisoformat,default=datetime.now(TZ).date())
    p.add_argument("--output",type=Path)
    p.add_argument("--prepare",action="store_true",help="Chỉ tạo lịch và DB rỗng, không phát GPS")
    p.add_argument("--port",type=int,default=8083)
    a=p.parse_args()
    directory=a.output or Path("service_days")/str(a.date)
    if not directory.exists(): build_plan(a.date,directory)
    if not a.prepare: realtime(directory,a.port)


if __name__=="__main__":
    main()
