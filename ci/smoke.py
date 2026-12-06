import platform, subprocess, time, urllib.request
print("platform:", platform.platform())
print("cpu:", subprocess.run("grep -m1 'model name' /proc/cpuinfo; nproc; grep MemTotal /proc/meminfo", shell=True, capture_output=True, text=True).stdout.strip().replace("\n", " | "))
for u in ["https://huggingface.co/api/models/berkay123001/turnike-jev-4b", "https://pypi.org/simple/torch/"]:
    t = time.time()
    try:
        r = urllib.request.urlopen(u, timeout=20)
        print(f"egress OK {r.status} {time.time()-t:.1f}s {u}")
    except Exception as e:
        print(f"egress FAIL {u}: {e}")
