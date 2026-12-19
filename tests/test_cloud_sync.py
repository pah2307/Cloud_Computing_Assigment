import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from cloud_sync import B2Store, enable_queue, source_info, state_open, stage, deliver, progress
from history_dashboard import read_only


class Missing(Exception):
    response = {"ResponseMetadata": {"HTTPStatusCode": 404}, "Error": {"Code": "404"}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = 0
        self.offline = False
        self.lose_ack = False

    def head_object(self, Bucket, Key):
        if self.offline:
            raise TimeoutError("offline")
        if Key not in self.objects:
            raise Missing()
        body, metadata = self.objects[Key]
        return {"ContentLength": len(body), "Metadata": metadata}

    def put_object(self, Bucket, Key, Body, ContentType, Metadata):
        if self.offline:
            raise TimeoutError("offline")
        self.puts += 1
        self.objects[Key] = (Body, Metadata)
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError("ACK lost after upload")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "gps.sqlite3"
        self.state_path = self.db.with_suffix(".state")
        self.writer = sqlite3.connect(self.db)
        self.addCleanup(self.writer.close)
        self.writer.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE gps(vehicle_id INTEGER, seq INTEGER, captured_ms INTEGER,
                lat_e6 INTEGER, lon_e6 INTEGER, kf_lat_e6 INTEGER, kf_lon_e6 INTEGER,
                received_ms INTEGER, speed_est_kmh REAL, PRIMARY KEY(vehicle_id,seq)) WITHOUT ROWID;
            CREATE TABLE run_info(run_id TEXT, mode TEXT, created_ms INTEGER, state TEXT);
            INSERT INTO run_info VALUES ('0123456789abcdef0123456789abcdef','live_simulation', 1700000000000,'waiting');
            CREATE TABLE fleet(vehicle_id INTEGER PRIMARY KEY, city TEXT, route_id INTEGER, direction TEXT);
            INSERT INTO fleet VALUES(1,'HCM',1,'outbound'),(2,'HCM',1,'inbound');
            CREATE TABLE routes(city TEXT, route_id INTEGER, route_code TEXT, PRIMARY KEY(city,route_id));
            INSERT INTO routes VALUES('HCM',1,'01');
        """)
        enable_queue(self.writer)
        self.reader = read_only(self.db)
        self.addCleanup(self.reader.close)
        self.info = source_info(self.reader)
        self.fake = FakeS3()
        self.store = B2Store(self.fake, "mock", "https://mock")

    def insert(self, vehicle, seq):
        self.writer.execute("INSERT INTO gps VALUES (?,?,?,?,?,?,?,?,?)",
                            (vehicle,seq,1700000000000+seq*10000,None,None,10,20,1700000000000,12.5))

    def open_state(self):
        return state_open(self.state_path, self.info["run_id"], self.store.identity)

    def test_network_failure_restart_and_lost_ack(self):
        with self.writer:
            self.insert(2,1)
            self.insert(1,1)
        with closing(self.open_state()) as state:
            self.assertTrue(stage(self.reader,state,self.info,10))
            self.fake.offline = True
            with self.assertRaises(TimeoutError):
                deliver(state,self.store)
            self.assertEqual(progress(state),(0,0))
        # New record arrives before worker restarts; existing pending must stay byte-identical.
        with self.writer:
            self.insert(1,2)
        self.fake.offline = False
        self.fake.lose_ack = True
        with closing(self.open_state()) as state:
            self.assertTrue(stage(self.reader,state,self.info,1))
            with self.assertRaises(TimeoutError):
                deliver(state,self.store)
            self.assertEqual(progress(state),(0,0))
        with closing(self.open_state()) as state:
            self.assertEqual(deliver(state,self.store),2)
            self.assertEqual(self.fake.puts,1)
            self.assertTrue(stage(self.reader,state,self.info,10))
            self.assertEqual(deliver(state,self.store),1)
            self.assertEqual(progress(state),(3,3))
            self.assertFalse(stage(self.reader,state,self.info,10))
        data = [json.loads(line) for body, _ in self.fake.objects.values()
                for line in gzip.decompress(body).splitlines()]
        self.assertEqual({(x["vehicle_id"],x["seq"]) for x in data},{(2,1),(1,1),(1,2)})
        self.assertEqual(len(data),3)
        self.assertIsNone(data[0]["lat_e6"])

    def test_uncommitted_and_duplicate_rollback(self):
        self.insert(1,1)
        with closing(self.open_state()) as state:
            self.assertFalse(stage(self.reader,state,self.info,10))
            self.writer.rollback()
            with self.writer:
                self.insert(1,1)
            with self.assertRaises(sqlite3.IntegrityError):
                with self.writer:
                    self.insert(1,1)
            self.assertTrue(stage(self.reader,state,self.info,10))
            self.assertEqual(deliver(state,self.store),1)
            self.assertFalse(stage(self.reader,state,self.info,10))

    def test_conflict_does_not_overwrite(self):
        with self.writer:
            self.insert(1,1)
        with closing(self.open_state()) as state:
            stage(self.reader,state,self.info,10)
            key = state.execute("SELECT object_key FROM pending").fetchone()[0]
            self.fake.objects[key] = (b"wrong", {"sha256":"wrong"})
            with self.assertRaises(ValueError):
                deliver(state,self.store)
            self.assertEqual(progress(state),(0,0))
            self.assertEqual(self.fake.puts,0)
            self.assertTrue(state.execute("SELECT 1 FROM pending").fetchone())

    def test_destination_binding(self):
        with closing(self.open_state()):
            pass
        with self.assertRaises(ValueError):
            state_open(self.state_path,self.info["run_id"],"different")


if __name__ == "__main__":
    unittest.main()
