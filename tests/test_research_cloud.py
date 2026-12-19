import unittest, tempfile, pathlib, json, gzip, hashlib
import numpy as np
from research_filters import Filter
from cloud_processor import Source, open_state, stage, deliver
from cloud_sync import LocalStore
from live_gps import RoadPath, DynamicRoad, StationRoad

PREFIX='live/2026-12-17/'+'a'*32
def row(seq,lat,lon,vehicle=1):
    return dict(run_id='a'*32,vehicle_id=vehicle,seq=seq,captured_at=f'2026-12-17T00:00:{seq*5:02d}+00:00',lat_e6=lat,lon_e6=lon,city='TP.HCM',route_code='01')
def write(store,first,rows):
    key=f'{PREFIX}/gps_{first:012d}_{first+len(rows)-1:012d}.jsonl.gz';b=gzip.compress(('\n'.join(json.dumps(r) for r in rows)+'\n').encode(),mtime=0)
    store.ensure(key,b,hashlib.sha256(b).hexdigest(),len(rows));return key

class ResearchTests(unittest.TestCase):
    def test_models_missing_and_finite(self):
        for model in ('cv','ca','ekf','hold','linear','ma','median','ema'):
            f=Filter(model,2);f.step(np.array([[0.,0.],[10.,20.]]),10)
            f.step(np.array([[10.,0.],[20.,30.]]),10)
            result=f.step(np.full((2,2),np.nan),10)
            self.assertTrue(np.isfinite(result).all(),model)
    def test_dynamic_stop_accel(self):
        road=RoadPath(((0.,0.),(10000.,0.)),(0.,10000.),100)
        d=DynamicRoad(road)
        self.assertEqual(d.progress_at(8,0,1),0)
        self.assertGreater(d.progress_at(20,0,1),d.progress_at(15,0,1))
        self.assertAlmostEqual(d.progress_at(56,0,1),d.progress_at(60,0,1))
        station=StationRoad(road,[(.005,0)])
        self.assertEqual(len(station.stops),3)
        self.assertEqual(station.progress_at(8,0,1),0)
        self.assertGreater(station.progress_at(20,0,1),0)
        self.assertEqual(station.progress_at(10000,0,1),1)
    def test_compute_recovery_and_duplicate(self):
        for kind in ('cv','ca','ekf'):
            with tempfile.TemporaryDirectory() as tmp:
                p=pathlib.Path(tmp);store=LocalStore(p/'store');source=Source(store)
                k1=write(store,1,[row(1,10700000,106000000),row(2,10700100,106000100)])
                k2=write(store,3,[row(2,10700100,106000100),row(3,None,None),row(4,10700600,106000500)])
                c=open_state(p/'state.db',store.identity,PREFIX,kind)
                stage(c,source,PREFIX,k1,kind,None,1)
                # simulate successful write before ACK/local checkpoint commit
                pending=c.execute('SELECT key,digest,payload,rows_done FROM pending').fetchone()
                store.ensure(pending[0],pending[2],pending[1],pending[3]);c.close()
                c=open_state(p/'state.db',store.identity,PREFIX,kind);self.assertTrue(deliver(c,store))
                self.assertFalse(stage(c,source,PREFIX,k1,kind,None,1))
                self.assertTrue(stage(c,source,PREFIX,k2,kind,None,1));deliver(c,store)
                self.assertEqual(c.execute('SELECT last_id,rows_done,duplicates FROM meta').fetchone(),(5,4,1))
                data=gzip.decompress((store.directory/f'processed/{kind}/{k2}').read_bytes()).decode().splitlines()
                self.assertEqual(len(data),2);self.assertIsNotNone(json.loads(data[0])['cloud_lat_e6'])
                self.assertFalse(deliver(c,store));c.close()
    def test_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=pathlib.Path(tmp);store=LocalStore(p/'store');source=Source(store);k=write(store,2,[row(1,10700000,106000000)])
            c=open_state(p/'state.db',store.identity,PREFIX,'cv')
            with self.assertRaisesRegex(ValueError,'gap'):stage(c,source,PREFIX,k,'cv',None,1)
            c.close()
if __name__=='__main__':unittest.main()
