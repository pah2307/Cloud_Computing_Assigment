"""Assess sampling with recovered published stop coordinates, not live MultiGo vehicle traces."""
import argparse,csv,json,math,statistics,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def distance(a,b):
    x,y,u,v=map(math.radians,(*a,*b));h=math.sin((u-x)/2)**2+math.cos(x)*math.cos(u)*math.sin((v-y)/2)**2
    return 6371008.8*2*math.asin(math.sqrt(min(1,h)))
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,default=ROOT/'research_results');a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(ROOT/'route_catalog.sqlite3')
    rows=c.execute("""SELECT s.route_id,s.variant_id,s.sequence,s.name,s.latitude,s.longitude FROM published_stops s JOIN published_variants v USING(city,route_id,variant_id) WHERE s.city='TP.HCM' AND v.is_map_variant=1 ORDER BY s.route_id,s.variant_id,s.sequence""").fetchall();c.close()
    pairs=[];zero=missing=outlier=0;variants=set()
    for x,y in zip(rows,rows[1:]):
        if x[:2]!=y[:2]:continue
        if y[2]!=x[2]+1 or any(z is None for z in (*x[-2:],*y[-2:])):missing+=1;continue
        m=distance(x[-2:],y[-2:])
        if m<1:zero+=1;continue
        if m>20000:outlier+=1;continue
        variants.add(x[:2]);pairs.append(dict(route_id=x[0],variant_id=x[1],stop_a=x[3],stop_b=y[3],distance_m=m))
    ds=[x['distance_m'] for x in pairs];cuts=[50,100,150,200,300,500,1000]
    stats=dict(source='Snapshot BTL/eBMS 11/12/2026, không phải live MultiGo',stops=len(rows),variants=len(variants),pairs=len(pairs),duplicate_coordinate_excluded=zero,missing_or_gap=missing,outlier_gt20km=outlier,median_m=statistics.median(ds),mean_m=statistics.mean(ds),p10_m=statistics.quantiles(ds,n=10)[0],p90_m=statistics.quantiles(ds,n=10)[8],thresholds=[dict(m=k,count=sum(x<=k for x in ds),share=sum(x<=k for x in ds)/len(ds)) for k in cuts])
    scenarios=[]
    for v in (20,30,40):
        for dt in (1,2,5,10,30):
            # ideal random-phase periodic sampling, centered circular geofence,
            # straight pass, no GPS error, no dwell; NOT field detection probability.
            window=60/(v/3.6)
            scenarios.append(dict(speed_kmh=v,interval_s=dt,distance_m=v/3.6*dt,samples_per_hour=3600/dt,geofence_window_s=window,ideal_crossing_detection=min(1,window/dt),ideal_5s_dwell_detection=min(1,5/dt),expected_delay_s=dt/2))
    stats['scenarios']=scenarios
    (a.output/'stops_analysis.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf8')
    for name,rs in [('stop_pairs.csv',pairs),('stop_sampling.csv',scenarios)]:
        with (a.output/name).open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=rs[0].keys());w.writeheader();w.writerows(rs)
    print(json.dumps(stats,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
