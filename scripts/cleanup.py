import virtax
c = virtax.Client()
label = {"app": "mitosis"}
for m in c.machine.list(labels=label):
    try:
        if m.phase not in ("stopped", "hibernated"):
            c.machine.stop(m, force=True, wait=True)
        c.machine.remove(m, disks="all")
        print("removed machine", m.name)
    except Exception as e:
        print("machine err", m.name, e)
for p in c.port.list(labels=label):
    try: c.port.release(p); print("released port", p.id)
    except Exception as e: print("port err", e)
for p in c.point.list(labels=label):
    try: c.point.remove(p); print("removed point", p.id)
    except Exception as e: print("point err", e)
for n in c.network.list(labels=label):
    try: c.network.remove(n); print("removed network", n.id)
    except Exception as e: print("net err", e)
for d in c.disk.list(labels=label):
    try: c.disk.remove(d); print("removed disk", d.id)
    except Exception as e: print("disk err", e)
print("inventory", len(c.machine.list(labels=label)), len(c.point.list(labels=label)), len(c.network.list(labels=label)), len(c.disk.list(labels=label)), len(c.port.list(labels=label)))
c.close()
