"""Reproducible dynamic GPS stress test; route snapshot plus synthetic motion."""
import argparse, csv, json, math, os, time, statistics, concurrent.futures, platform
from pathlib import Path
import numpy as np
from research_filters import Filter
import live_gps

ROOT=Path(__file__).resolve().parent
LABELS={"raw":"GPS thô","hold":"Giữ vị trí cuối","linear":"Ngoại suy tuyến tính","ma":"Moving Average (3)","median":"Median (3)","ema":"EMA (0,5)","legacy":"CV-KF gốc","cv":"CV-KF vector hóa","ca":"CA-KF","ekf":"EKF hướng/rẽ"}
M_PER_DEG=111195.08

def dataset(n, seconds, scenario, seed=2026, hanoi_vehicles=None):
    rng=np.random.default_rng(seed)
    features=json.loads((ROOT/'web/demo-routes.geojson').read_text(encoding='utf-8'))['features']
    cities={c:[f for f in features if f["properties"]["city"]==c] for c in ("TP.HCM","Hà Nội")}
    n_hn=(round(n*2239/4671) if hanoi_vehicles is None else hanoi_vehicles) if scenario=='hanoi_hcm_all' else 0
    if not 0<=n_hn<=n:raise ValueError('Hanoi count invalid')
    timegrid=np.arange(seconds+1)[:,None]
    phase=rng.integers(0,60,n)[None,:]
    speedcap=rng.uniform(5.0,9.5,n)
    # 60-second dwell, acceleration, cruise, braking. Acceleration around 1 m/s².
    t=(timegrid+phase)%60
    speed=np.minimum(np.clip(t-8,0,None),speedcap)
    speed=np.minimum(speed,np.clip((52-t)*1.25,0,None))
    distance=np.cumsum(speed,axis=0)-speed[0]
    truth=np.empty((seconds+1,n,2),dtype=np.float32)
    base_lat=np.empty(n);base_lon=np.empty(n)
    # Recovered road snapshot in local tangent meters; 20% are explicit synthetic corners.
    for i in range(n):
        hn=i>=n-n_hn; city="Hà Nội" if hn else "TP.HCM"; city_features=cities[city]; p=np.asarray(city_features[i%len(city_features)]['geometry']['coordinates'],float)
        lat,lon=p[0,1],p[0,0]
        base_lat[i]=lat;base_lon[i]=lon
        if i%5==0:
            xy=np.array([[0,0],[90,0],[90,130],[250,130],[250,-80],[420,-80],[420,150],[620,150],[620,400],[850,400]],float)
            if i%2: xy[:,0]*=-1
        else:
            xy=np.column_stack(((p[:,0]-lon)*M_PER_DEG*math.cos(math.radians(lat)),(p[:,1]-lat)*M_PER_DEG))
        s=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(xy,axis=0),axis=1))];keep=np.r_[True,np.diff(s)>1e-9];s=s[keep];xy=xy[keep]
        # Ping-pong at endpoints; stress-test sharp reversals; avoid zero length.
        if s[-1]<=0:raise ValueError('Empty route')
        phase_dist=(distance[:,i]+float(rng.uniform(0,min(s[-1],250))))%(2*s[-1])
        q=np.minimum(phase_dist,2*s[-1]-phase_dist)
        truth[:,i,0]=np.interp(q,s,xy[:,0]);truth[:,i,1]=np.interp(q,s,xy[:,1])
    raw=truth+rng.normal(0,15,truth.shape).astype(np.float32)
    # same time-based outages across sampling intervals: 20 s every 120 s.
    mask=((timegrid+rng.integers(0,120,n)[None,:])%120>=100)
    mask[0]=False;raw[mask]=np.nan
    return truth,raw,base_lat,base_lon,speed.astype(np.float32),n_hn

def evaluate(kind, raw, truth, lat, lon, dt):
    n=raw.shape[1]; measured=~np.isnan(raw[:,:,0])
    if kind=='legacy':
        tracks=[live_gps.Track(0,0,None,None) for _ in range(n)]
        fac=M_PER_DEG*np.cos(np.radians(lat))/1e6
        obs=np.empty_like(raw,dtype=np.float64);obs[:,:,0]=raw[:,:,1]/(M_PER_DEG/1e6)+lat*1e6;obs[:,:,1]=raw[:,:,0]/fac+lon*1e6
        output=np.empty_like(raw);start=time.perf_counter()
        for j,frame in enumerate(obs):
            for i,(a,b) in enumerate(frame):
                tracks[i]=tracks[i].advance(j+1,j*dt*1000,None if np.isnan(a) else float(a),None if np.isnan(b) else float(b))
                f=tracks[i]
                output[j,i,0]=(f.lon.position-lon[i]*1e6)*fac[i]
                output[j,i,1]=(f.lat.position-lat[i]*1e6)*M_PER_DEG/1e6
        elapsed=time.perf_counter()-start
        state_bytes=None
    else:
        f=Filter(kind,n); output=np.empty_like(raw)
        start=time.perf_counter()
        for j,frame in enumerate(raw):output[j]=f.step(frame.astype(float),dt)
        elapsed=time.perf_counter()-start;state_bytes=f.arrays()
    err=np.sum((output-truth)**2,axis=2)
    def rmse(mask):
        a=err[mask & np.isfinite(err)];return float(np.sqrt(np.mean(a))) if len(a) else None
    return dict(seconds=elapsed,rmse_gps=rmse(measured),rmse_missing=rmse(~measured),rmse_all=rmse(np.ones_like(measured)),coverage=float(np.isfinite(err).mean()),state_bytes=state_bytes)

def _task(a):return evaluate(*a)

def benchmark(args):
    n=args.vehicles or (4671 if args.scenario=='hanoi_hcm_all' else 2432)
    st=time.perf_counter();truth,raw,lat,lon,speed,hn=dataset(n,args.duration,args.scenario,args.seed,args.hanoi_vehicles);gen=time.perf_counter()-st
    rows=[];scale=[]
    intervals=args.intervals
    for dt in intervals:
        rr,tt=raw[::dt],truth[::dt];count=rr.shape[0]*n
        for kind in args.algorithms:
            runs=[evaluate(kind,rr,tt,lat,lon,dt) for _ in range(args.repeat)]
            r=runs[0].copy();r['seconds']=statistics.median(a['seconds'] for a in runs)
            r.update(scenario=args.scenario,vehicles=n,hanoi_vehicles=hn,interval_s=dt,samples=count,missing=int(np.isnan(rr[:,:,0]).sum()),algorithm=kind,throughput=count/r['seconds'],raw_estimate_mb=count*200/1e6)
            rows.append(r);print(f"{dt}s {kind:7s}: {count:,} samples | {r['seconds']:.3f}s | RMSE {r['rmse_all']:.2f}m",flush=True)
    # Full wall time, pool startup + IPC included; same model & data, shards by vehicle.
    dt=10 if 10 in intervals else intervals[0];rr,tt=raw[::dt],truth[::dt]
    for w in args.processes:
        chunks=np.array_split(np.arange(n),min(w,n)); jobs=[('ekf',rr[:,ix],tt[:,ix],lat[ix],lon[ix],dt) for ix in chunks]
        start=time.perf_counter()
        if w==1:out=[_task(jobs[0])]
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=w) as pool:out=list(pool.map(_task,jobs))
        elapsed=time.perf_counter()-start
        scale.append(dict(workers=w,seconds=elapsed,samples=rr.shape[0]*n,throughput=rr.shape[0]*n/elapsed,rmse_all=math.sqrt(sum(o['rmse_all']**2*len(ix) for o,ix in zip(out,chunks))/n)))
        print('EKF process',w,round(elapsed,3),flush=True)
    args.output.mkdir(parents=True,exist_ok=True)
    summary=dict(scenario=args.scenario,hcm_vehicles=n-hn,hanoi_vehicles=hn,simulation_seconds=args.duration,seed=args.seed,repeat=args.repeat,generation_s=gen,host=platform.platform(),logical_cpu=os.cpu_count(),truth_speed_mean_kmh=float(speed.mean()*3.6),truth_speed_max_kmh=float(speed.max()*3.6),rows=rows,parallel=scale,labels=LABELS)
    (args.output/'benchmark.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf8')
    for name,table in [('benchmark.csv',rows),('parallel.csv',scale)]:
        with (args.output/name).open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=table[0].keys());writer.writeheader();writer.writerows(table)
    # Small trajectory showing stops and sharp turns, all samples, with raw and EKF.
    filter=Filter('ekf',1);trace=[]
    for i in range(len(raw)):
        p=filter.step(raw[i,:1].astype(float),1)[0]
        trace.append(dict(t=i,x=float(truth[i,0,0]),y=float(truth[i,0,1]),speed_kmh=float(speed[i,0]*3.6),raw_x=None if np.isnan(raw[i,0,0]) else float(raw[i,0,0]),raw_y=None if np.isnan(raw[i,0,1]) else float(raw[i,0,1]),ekf_x=float(p[0]),ekf_y=float(p[1])))
    (args.output/'trace.json').write_text(json.dumps(trace),encoding='utf8')
    from research_report import make_report
    make_report(args.output)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scenario',choices=['hcm-all','hanoi_hcm_all'],default='hanoi_hcm_all')
    p.add_argument('--vehicles',type=int);p.add_argument('--hanoi-vehicles',type=int);p.add_argument('--duration',type=int,default=180)
    p.add_argument('--intervals',type=int,nargs='+',default=[1,5,10,30]);p.add_argument('--algorithms',nargs='+',choices=list(LABELS),default=list(LABELS))
    p.add_argument('--repeat',type=int,default=2);p.add_argument('--processes',type=int,nargs='+',default=[1,2,4]);p.add_argument('--seed',type=int,default=2026);p.add_argument('--output',type=Path,default=Path('research_results'))
    a=p.parse_args()
    if a.duration<30 or a.duration>3600 or (a.vehicles is not None and a.vehicles<1) or min(a.intervals)<1 or max(a.intervals)>a.duration or not 1<=a.repeat<=10 or min(a.processes)<1 or max(a.processes)>32:p.error('Invalid benchmark bounds')
    n=a.vehicles or (4671 if a.scenario=='hanoi_hcm_all' else 2432)
    if (a.duration+1)*n>5_000_000:p.error('Limit 5M base samples; use separate shards/scenario or cloud streaming.')
    benchmark(a)
if __name__=='__main__': main()
