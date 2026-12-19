"""Show latest cloud-computed batch without reading the source SQLite."""
import argparse, json, statistics
from pathlib import Path
from cloud_sync import LocalStore,b2_from_env
from cloud_processor import Source

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prefix',required=True);p.add_argument('--algorithm',choices=['cv','ca','ekf'],default='cv')
    p.add_argument('--local-dir',type=Path);p.add_argument('--output',type=Path)
    a=p.parse_args();store=LocalStore(a.local_dir) if a.local_dir else b2_from_env();s=Source(store)
    keys=s.keys(f'processed/{a.algorithm}/{a.prefix}')
    if not keys:raise SystemExit('Chưa có lô đã tính toán.')
    rows=s.read(keys[-1]);speeds=[r['cloud_speed_kmh'] for r in rows if r['cloud_speed_kmh'] is not None]
    result=dict(latest_object=keys[-1],batch_rows=len(rows),vehicles=len({r['vehicle_id'] for r in rows}),missing_gps=sum(not r['observed'] for r in rows),mean_sample_speed_kmh=round(statistics.mean(speeds),3) if speeds else None,examples=rows[:5])
    # For demonstration only, sample mean of latest batch is not trip mean.
    text=json.dumps(result,ensure_ascii=False,indent=2)
    print(text)
    if a.output:a.output.write_text(text,encoding='utf-8')
if __name__=='__main__': main()
