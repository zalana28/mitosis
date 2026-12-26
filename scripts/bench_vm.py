"""Quick CPU/memory benchmark: nested host vs a Virtax microVM (same code)."""
import json
import os
import subprocess
import time

import virtax

CODE = r"""
import time, hashlib
t=time.perf_counter()
s=0
for i in range(3_000_000): s+=i
loop=(time.perf_counter()-t)*1000
t=time.perf_counter(); hashlib.shake_256(b'x').digest(32*1024*1024); shake=(time.perf_counter()-t)*1000
t=time.perf_counter(); hashlib.blake2b(b'x'*4*1024*1024, digest_size=16).digest(); b2=(time.perf_counter()-t)*1000
print("BENCH", round(loop,1), round(shake,1), round(b2,1), s)
"""

print("HOST", subprocess.run(["python3", "-c", CODE], capture_output=True, text=True).stdout.strip(), flush=True)

c = virtax.Client()
net = c.network.create(name="mitosis-bench", labels={"app": "mitosis", "mitosis.role": "bench"})
image = c.image.oci("docker.io/library/python:3.12-slim", labels={"app": "mitosis", "mitosis.role": "bench"})
m = c.machine.create(
    image, name="mitosis-bench-vm", cpus=1, memory=virtax.MiB * 512,
    command=["/bin/sh"], args=["-c", "sleep 300"],
    devices=[virtax.NetDevice(network=net.id, name="main")],
    labels={"app": "mitosis", "mitosis.role": "bench"},
)
placed = c.machine.until(m, "running")
print("VM", placed.id, "cpuinfo:", flush=True)
vx = os.path.expanduser("~/mitosis/vx")
code_arg = "import time,hashlib\n" + CODE
out = subprocess.run([vx, "machine", "exec", placed.id, "--", "python3", "-c", code_arg], capture_output=True, text=True)
print("VM-OUT", out.stdout.strip(), out.stderr.strip()[:300], flush=True)
out = subprocess.run([vx, "machine", "exec", placed.id, "--", "sh", "-c", "nproc; grep -m1 'model name' /proc/cpuinfo; grep -m1 flags /proc/cpuinfo | cut -c1-120"], capture_output=True, text=True)
print("VM-INFO", out.stdout.strip(), flush=True)
c.machine.stop(placed.id, force=True, wait=True)
c.machine.remove(placed.id, disks="all")
c.network.remove(net)
c.close()
print("done")
