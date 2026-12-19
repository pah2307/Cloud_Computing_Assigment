"""Independent cloud compute worker for B2 raw GPS objects, or local mock store.
Durable per-run progress and per-vehicle filter state. No source SQLite required.
"""
import argparse, concurrent.futures, datetime, gzip, hashlib, io, json, math, re, sqlite3, time
from pathlib import Path
import numpy as np
from research_filters import Filter
from cloud_sync import LocalStore, b2_from_env, locked, log

RANGE=re.compile(r'gps_(\d{12})_(\d{12})\.jsonl\.gz$')
M_PER_DEG=111195.08
MAX_BYTES=128*1024*1024

def pack_filter(f):
    return {k:(v.tolist() if isinstance(v,np.ndarray) else v) for k,v in vars(f).items()}

def restore_filter(kind,obj):
    f=Filter(kind,1)
    for k,v in obj.items():
        old=getattr(f,k)
        setattr(f,k,np.asarray(v,dtype=old.dtype) if isinstance(old,np.ndarray) else v)
    return f

def stamp(s):
    return datetime.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def process_vehicle(job):
    kind, vehicle, state, records=job
    out=[]
    for idx,r in records:
        seq=int(r['seq']); t=stamp(r['captured_at']);trip=r.get('trip_id')
        if state and seq<=state['seq']:
            # Source already marked by contiguous input ranges; duplicated logical sample
            # in a distinct object is ignored instead of advancing Kalman again.
            continue
        if state and t<=state['stamp']:
            raise ValueError('Timestamp không tăng trong một xe')
        if state is None or trip!=state['trip']:
            state=dict(seq=0,stamp=t,trip=trip,origin=None,filter=None,dist=0.,elapsed=0.,previous=None,first=t)
        raw=(r['lat_e6'],r['lon_e6']);observed=all(a is not None for a in raw)
        if (raw[0] is None)!=(raw[1] is None):raise ValueError('GPS thiếu một trục')
        if observed and (abs(raw[0])>90e6 or abs(raw[1])>180e6):raise ValueError('GPS ngoài phạm vi')
        origin=state['origin']; p=None; speed=None
        if origin is None and observed:
            origin=[float(raw[0]),float(raw[1])];state['origin']=origin
            f=Filter(kind,1);p=f.step(np.zeros((1,2)),10)[0]
            state['filter']=pack_filter(f)
        elif origin is not None:
            f=restore_filter(kind,state['filter']); dt=t-state['stamp']
            if dt<=0:raise ValueError('Timestamp invalid')
            z=np.array([[(raw[1]-origin[1])*M_PER_DEG/1e6*math.cos(math.radians(origin[0]/1e6)),(raw[0]-origin[0])*M_PER_DEG/1e6]]) if observed else np.full((1,2),np.nan)
            p=f.step(z,dt)[0];state['filter']=pack_filter(f)
        if p is not None:
            if not np.isfinite(p).all():raise ValueError('Filter không hữu hạn')
            if state['previous'] is not None:
                dt=t-state['stamp']; delta=math.dist(p,state['previous'])
                state['dist']+=delta;state['elapsed']+=dt
                speed=delta/dt*3.6
            state['previous']=p.tolist()
            clat=round(origin[0]+p[1]/M_PER_DEG*1e6)
            clon=round(origin[1]+p[0]/(M_PER_DEG*math.cos(math.radians(origin[0]/1e6)))*1e6)
        else:clat=clon=None
        state['seq']=seq;state['stamp']=t
        out.append((idx,dict(run_id=r['run_id'],vehicle_id=vehicle,seq=seq,trip_id=trip,city=r.get('city'),route_code=r.get('route_code'),captured_at=r['captured_at'],observed=observed,
              raw_lat_e6=raw[0],raw_lon_e6=raw[1],cloud_lat_e6=clat,cloud_lon_e6=clon,cloud_speed_kmh=None if speed is None else round(speed,3),
              cloud_distance_m=round(state['dist'],3),cloud_movement_mean_kmh=round(state['dist']/state['elapsed']*3.6,3) if state['elapsed'] else None,cloud_filter=kind,processor='cloud_processor_v1')))
    return vehicle,state,out

def process_chunk(chunk):
    return [process_vehicle(job) for job in chunk]

class Source:
    def __init__(self,store):
        self.store=store
    def keys(self,prefix):
        if isinstance(self.store,LocalStore):
            base=self.store.directory/prefix
            return sorted(x.relative_to(self.store.directory).as_posix() for x in base.glob('gps_*.jsonl.gz'))
        pager=self.store.client.get_paginator('list_objects_v2')
        return sorted(x['Key'] for page in pager.paginate(Bucket=self.store.bucket,Prefix=prefix+'/') for x in page.get('Contents',[]) if RANGE.fullmatch(x['Key'].split('/')[-1]) and x['Key'].rsplit('/',1)[0]==prefix)
    def read(self,key):
        if isinstance(self.store,LocalStore):
            path=self.store.directory/key
            if path.stat().st_size>MAX_BYTES:raise ValueError('Object too large')
            payload=path.read_bytes()
        else:
            obj=self.store.client.get_object(Bucket=self.store.bucket,Key=key)
            try:payload=obj['Body'].read(MAX_BYTES+1)
            finally:obj['Body'].close()
            digest=obj.get('Metadata',{}).get('sha256')
            if not digest or hashlib.sha256(payload).hexdigest()!=digest:raise ValueError('Object checksum mismatch')
        if len(payload)>MAX_BYTES:raise ValueError('Object too large')
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as g:
            plain=g.read(MAX_BYTES+1)
        if len(plain)>MAX_BYTES:raise ValueError('Object decompressed too large')
        return [json.loads(line) for line in plain.splitlines()]

def open_state(path,identity,prefix,kind):
    c=sqlite3.connect(path,timeout=30)
    c.execute('PRAGMA synchronous=FULL')
    with locked(c):
        c.execute('CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT,prefix TEXT,kind TEXT,last_id INTEGER,rows_done INTEGER,duplicates INTEGER)')
        c.execute('CREATE TABLE IF NOT EXISTS states(vehicle INTEGER PRIMARY KEY,data TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS pending(id INTEGER PRIMARY KEY CHECK(id=1),last_id INTEGER,rows_done INTEGER,duplicates INTEGER,key TEXT,digest TEXT,payload BLOB)')
        c.execute('INSERT OR IGNORE INTO meta VALUES(1,?,?,?,0,0,0)',(identity,prefix,kind))
        if tuple(c.execute('SELECT identity,prefix,kind FROM meta').fetchone())!=(identity,prefix,kind):raise ValueError('Checkpoint bound to another source/run/model')
    return c

def deliver(c,store):
    with locked(c):
        p=c.execute('SELECT last_id,rows_done,duplicates,key,digest,payload FROM pending').fetchone()
        if p is None:return False
        last,count,duplicates,key,digest,payload=p
        if hashlib.sha256(payload).hexdigest()!=digest:raise ValueError('Pending checksum mismatch')
        store.ensure(key,payload,digest,count)
        c.execute('UPDATE meta SET last_id=?,rows_done=rows_done+?,duplicates=duplicates+? WHERE id=1',(last,count,duplicates));c.execute('DELETE FROM pending')
    log(f'COMPUTE OK: {count:,} rows | duplicates {duplicates} | {key}');return True

def stage(c,src,prefix,key,kind,pool,workers):
    with locked(c):
        if c.execute('SELECT 1 FROM pending').fetchone():return False
        prev=c.execute('SELECT last_id FROM meta').fetchone()[0]
        first,last=map(int,RANGE.fullmatch(key.split('/')[-1]).groups())
        if last<=prev:return False
        if first!=prev+1:raise ValueError(f'Input gap: expected {prev+1}, got {first}')
        rows=src.read(key)
        if len(rows)!=last-first+1:raise ValueError('Object row count mismatch')
        groups={}
        for i,row in enumerate(rows):
            if row['run_id']!=prefix.split('/')[-1]:raise ValueError('Input run ID mismatch')
            groups.setdefault(int(row['vehicle_id']),[]).append((i,row))
        jobs=[]
        for vid,recs in sorted(groups.items()):
            s=c.execute('SELECT data FROM states WHERE vehicle=?',(vid,)).fetchone()
            jobs.append((kind,vid,json.loads(s[0]) if s else None,recs))
        start=time.perf_counter()
        if pool:
            chunks=[jobs[i::workers] for i in range(workers)];results=[x for g in pool.map(process_chunk,chunks) for x in g]
        else:results=process_chunk(jobs)
        elapsed=time.perf_counter()-start;out=[]
        for vid,state,part in results:
            c.execute('INSERT INTO states VALUES(?,?) ON CONFLICT(vehicle) DO UPDATE SET data=excluded.data',(vid,json.dumps(state,separators=(',',':'),allow_nan=False)))
            out.extend(part)
        out.sort(key=lambda z:z[0]);payload=gzip.compress((''.join(json.dumps(r,separators=(',',':'),ensure_ascii=False,allow_nan=False)+'\n' for _,r in out)).encode(),mtime=0)
        target=f'processed/{kind}/{key}';digest=hashlib.sha256(payload).hexdigest()
        c.execute('INSERT INTO pending VALUES(1,?,?,?,?,?,?)',(last,len(out),len(rows)-len(out),target,digest,payload))
        log(f'CPU/compute {len(rows):,} mẫu, {elapsed:.3f}s, process={workers}; pending đã commit')
    return True

def loop(args):
    if not re.fullmatch(r'(live/\d{4}-\d{2}-\d{2}|service-day/\d{4}-\d{2}-\d{2}/\d{4})/[0-9a-f]{32}',args.prefix):raise ValueError('Chọn prefix đầy đủ gồm ngày + run_id (không có tên file)')
    store=LocalStore(args.local_dir) if args.local_dir else b2_from_env()
    c=open_state(args.state,store.identity,args.prefix,args.algorithm);src=Source(store)
    pool=concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) if args.workers>1 else None
    try:
        while True:
            try:
                deliver(c,store)
                last=c.execute('SELECT last_id FROM meta').fetchone()[0]
                for key in src.keys(args.prefix):
                    if int(RANGE.fullmatch(key.split('/')[-1]).group(2))<=last:continue
                    stage(c,src,args.prefix,key,args.algorithm,pool,args.workers);deliver(c,store)
                    last=c.execute('SELECT last_id FROM meta').fetchone()[0]
                log('Compute checkpoint '+str(c.execute('SELECT last_id,rows_done,duplicates FROM meta').fetchone()))
                if args.once:break
            except ValueError:raise
            except Exception as ex:
                log(f'COMPUTE RETRY: {type(ex).__name__}; pending preserved')
                if args.once:raise
            time.sleep(args.interval)
    finally:
        if pool:pool.shutdown()
        c.close()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prefix',required=True);p.add_argument('--state',type=Path,required=True)
    p.add_argument('--algorithm',choices=['cv','ca','ekf'],default='cv')
    p.add_argument('--workers',type=int,default=1);p.add_argument('--interval',type=float,default=10);p.add_argument('--local-dir',type=Path);p.add_argument('--once',action='store_true')
    a=p.parse_args()
    if not 1<=a.workers<=32 or a.interval<1:p.error('workers 1..32, interval >=1')
    loop(a)
if __name__=='__main__':main()
