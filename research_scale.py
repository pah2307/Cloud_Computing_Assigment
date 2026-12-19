"""Bounded-memory CPU stress test (synthetic straight vehicles): process vehicle shards.
Not end-to-end ingestion or a continuous 1.2M real-time fleet; state is freed per shard.
"""
import argparse, concurrent.futures, csv, json, math, time
from pathlib import Path
import numpy as np
from research_filters import Filter

def task(job):
    number,n,rounds,dt,kind=job; rng=np.random.default_rng(2026+number); f=Filter(kind,n)
    vel=rng.uniform(3,9,(n,2));pos=np.zeros((n,2));sumerr=0.;count=0;beg=time.perf_counter()
    for i in range(rounds):
        truth=pos+i*dt*vel;z=truth+rng.normal(0,15,truth.shape)
        if i: z[rng.random(n)<.15]=np.nan
        p=f.step(z,dt);sumerr+=float(np.sum((p-truth)**2));count+=n
    return count,sumerr,time.perf_counter()-beg,f.arrays()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--vehicles',type=int,default=1200000);p.add_argument('--rounds',type=int,default=3);p.add_argument('--interval',type=int,default=10);p.add_argument('--shard',type=int,default=50000);p.add_argument('--workers',type=int,nargs='+',default=[1,2,4]);p.add_argument('--algorithm',choices=['cv','ca','ekf'],default='cv');p.add_argument('--output',type=Path,default=Path('research_results/scale.csv'));a=p.parse_args()
    if min(a.vehicles,a.rounds,a.interval,a.shard,*a.workers)<1 or max(a.workers)>32 or a.shard>100000 or a.vehicles*a.rounds>50_000_000:p.error('Bounds exceeded')
    jobs=[(i,min(a.shard,a.vehicles-start),a.rounds,a.interval,a.algorithm) for i,start in enumerate(range(0,a.vehicles,a.shard))]
    rows=[]
    for w in a.workers:
        st=time.perf_counter()
        if w==1:out=list(map(task,jobs))
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=w) as pool:out=list(pool.map(task,jobs,chunksize=1))
        total=time.perf_counter()-st;n=sum(x[0] for x in out)
        rows.append(dict(vehicles=a.vehicles,rounds=a.rounds,interval_s=a.interval,algorithm=a.algorithm,workers=w,shard=a.shard,samples=n,wall_seconds=total,throughput=n/total,rmse_m=math.sqrt(sum(x[1] for x in out)/n),state_bytes_per_shard=max(x[3] for x in out),state_bytes_upper_all_shards=sum(x[3] for x in out)))
        print(rows[-1],flush=True)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with a.output.open('w',newline='',encoding='utf-8-sig') as f:
        wr=csv.DictWriter(f,fieldnames=rows[0].keys());wr.writeheader();wr.writerows(rows)
if __name__=='__main__':main()
