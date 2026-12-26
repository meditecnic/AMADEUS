"""One process, one way of loading: what the local model takes. python measure/memory.py MODEL_DIR OUT.npy"""
import asyncio, ctypes, os, sys, tempfile, time
from pathlib import Path
os.environ["AMADEUS_DATA_DIR"] = tempfile.mkdtemp()
import numpy as np
import psutil
sys.path.insert(0, str(Path("backend").resolve()))
from app.services.memory import EmbeddingAdapter

me = psutil.Process()
def now(label):
    m, f = me.memory_info(), me.memory_full_info()
    commit = getattr(m, "private", None)
    print(f"{label:34} working set {m.rss >> 20:4} MB | private to it {f.uss >> 20:4} MB" + (f" | committed {commit >> 20:4} MB" if commit else ""), flush=True)
    if os.name == "nt" and label.startswith("after"):
        import subprocess
        q = f"(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process -Filter 'IDProcess={os.getpid()}').WorkingSetPrivate"
        print("    Task Manager's column (private working set):", int(subprocess.run(["powershell", "-NoProfile", "-Command", q], capture_output=True, text=True).stdout.strip() or 0) >> 20, "MB", flush=True)

LINES = ["今天从地铁口过来，他跑我走。", "The cat from downstairs only comes on Tuesdays.", "走る方が濡れないと言ったのは私よ。", "饺子皮买多了，还剩一袋。"] * 12
async def main():
    a = EmbeddingAdapter(model_dir=Path(sys.argv[1]))
    now("before"); t = time.perf_counter(); await a.encode_query("一"); print(f"loaded and first line: {time.perf_counter() - t:.2f} s"); now("loaded")
    ms, out = [], []
    for x in LINES:
        t = time.perf_counter(); out.append(await a.encode_passage(x)); ms.append((time.perf_counter() - t) * 1000)
    now("after 48 lines"); await a.encode_passage("今天从地铁口过来，他跑我走。" * 60); now("after a long one")
    print(f"a line: median {np.median(ms):.0f} ms, p90 {np.percentile(ms, 90):.0f} ms")
    if os.name == "nt":
        k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessWorkingSetSize(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.c_size_t(-1), ctypes.c_size_t(-1)); time.sleep(2); now("after the system took pages back")
        t = time.perf_counter(); await a.encode_query("二"); print(f"next line after that: {(time.perf_counter() - t) * 1000:.0f} ms"); now("and again")
    np.save(sys.argv[2], np.array(out))
asyncio.run(main())
