from contextlib import closing
from datetime import date,datetime
import gzip,json,sqlite3,tempfile,unittest
from pathlib import Path
import service_day as sd
import cloud_sync as cs
import history_dashboard as hd
import live_gps

class DayTests(unittest.TestCase):
    def test_schedule_and_hourly_gps(self):
        with tempfile.TemporaryDirectory() as t:
            d=Path(t)/"day"
            sd.build_plan(date(2026,12,17),d)
            features=json.loads((sd.ROOT/"web/demo-routes.geojson").read_text(encoding="utf-8"))["features"]
            roads={(p["city"],p["route_id"],p["direction"]):live_gps.RoadPath.from_feature(f)
                   for f in features for p in [f["properties"]]}
            with closing(hd.read_only(d/"schedule.sqlite3")) as plan:
                slots=plan.execute("SELECT start_s,end_s,path FROM slots ORDER BY start_s").fetchall()
                self.assertEqual(datetime.fromtimestamp(slots[0][0],sd.TZ).strftime("%H:%M"),"05:00")
                self.assertFalse(sd.active_rows(plan, slots[0][0]-10))
                self.assertGreater(plan.execute("SELECT COUNT(*) FROM trips").fetchone()[0],2432)
                self.assertFalse(plan.execute("""SELECT 1 FROM trips a JOIN trips b ON a.vehicle_id=b.vehicle_id
                   AND a.trip_id<b.trip_id AND a.departure_s<b.arrival_s AND b.departure_s<a.arrival_s LIMIT 1""").fetchone())
                a,b,p=slots[3]; stamp=a+10
                rows=sd.active_rows(plan,stamp)
                self.assertTrue(rows)
                with closing(sqlite3.connect(d/p)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM gps").fetchone()[0],0)
                    sd.write_tick(db,rows,stamp,roads,{})
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM gps").fetchone()[0],len(rows))
                    sd.write_tick(db,rows,stamp,roads,{})
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM cloud_queue").fetchone()[0],len(rows))
                store=cs.LocalStore(Path(t)/"cloud")
                with closing(hd.read_only(d/p)) as source:
                    info=cs.source_info(source)
                    with closing(cs.state_open(d/"checkpoint.sqlite3",info["run_id"],store.identity)) as state:
                        self.assertTrue(cs.stage(source,state,info,10000))
                        self.assertEqual(cs.deliver(state,store),len(rows))
                files=list((Path(t)/"cloud").rglob("*.jsonl.gz"))
                self.assertEqual(len(files),1)
                records=[json.loads(x) for x in gzip.open(files[0],"rt")]
                self.assertEqual(len(records),len(rows))
                self.assertTrue(all(x["trip_id"] and x["data_source"]=="service_day_simulation" for x in records))
                self.assertEqual({x["vehicle_id"]:x["direction"] for x in records},{r[1]:r[4] for r in rows})

if __name__=="__main__":
    unittest.main()
