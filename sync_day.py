"""Sync every hourly partition independently, including backlog after restart."""
import argparse
from contextlib import closing
from pathlib import Path
import time
import cloud_sync as cs
import history_dashboard
import console

def main():
    console.enable_utf8()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--day-dir",type=Path,required=True)
    p.add_argument("--local-dir",type=Path)
    p.add_argument("--interval",type=float,default=10)
    a=p.parse_args()
    if a.interval<1: p.error("interval >= 1")
    store=cs.LocalStore(a.local_dir) if a.local_dir else cs.b2_from_env()
    try:
        while True:
            start=time.monotonic()
            with closing(history_dashboard.read_only(a.day_dir/"schedule.sqlite3")) as plan:
                paths=[a.day_dir/r[0] for r in plan.execute("SELECT path FROM slots ORDER BY start_s")]
            for path in paths:
                with closing(history_dashboard.read_only(path)) as source:
                    info=cs.source_info(source)
                    if not source.execute("SELECT 1 FROM cloud_queue LIMIT 1").fetchone():
                        continue
                    suffix=".local-sync.sqlite3" if a.local_dir else ".b2-sync.sqlite3"
                    with closing(cs.state_open(path.with_name(path.name+suffix),info["run_id"],store.identity)) as state:
                        # One bounded chunk per slot per cycle, so a big backlog cannot starve newer slots.
                        try:
                            for _ in range(4):
                                if not cs.stage(source,state,info,10000): break
                                cs.deliver(state,store)
                        except ValueError:
                            raise
                        except Exception as error:
                            cs.log(f"SYNC RETRY {path.name}: {type(error).__name__}; dữ liệu vẫn ở SQLite.")
            time.sleep(max(0,a.interval-(time.monotonic()-start)))
    except KeyboardInterrupt:
        cs.log("Đã dừng; chạy lại để tiếp tục.")

if __name__=="__main__":
    main()
