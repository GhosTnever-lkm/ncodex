"""Synthetic retained Python object overhead only, not actual device RAM."""
import pathlib, sys, time, tracemalloc
from test_ram_jobs import env, TestCompaction
fixture=TestCompaction()
N=5000
def measure(compact):
    tracemalloc.start()
    start=time.perf_counter()
    rows={}
    env['JOBS']=rows
    for i in range(N):
        j=fixture.fixture(pathlib.Path('D:/fixture/job.log'),i)
        rows[j.id]=j
        if compact: env['_compact_job_locked'](j)
    end=time.perf_counter()
    retained,peak=tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(rows)==N
    env['JOBS']={}
    return dict(records=N,retained_bytes=retained,peak_bytes=peak,ms=round((end-start)*1000,2))
if __name__=='__main__':
    a=measure(False); b=measure(True)
    print('uncompacted',a);print('compacted',b)
    print('retained reduction:',round(100*(1-b['retained_bytes']/a['retained_bytes']),2),'%')
