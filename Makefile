PYTHON ?= python3

.PHONY: verify test evidence bft stamp replay compile clean

verify: compile test evidence

compile:
	$(PYTHON) -m compileall -q src scripts tests demo

test:
	$(PYTHON) -m unittest discover -s tests -v

evidence:
	$(PYTHON) scripts/verify_evidence.py

# Offline replay dashboard from evidence (no Virtax, no network needed).
replay:
	$(PYTHON) demo/replay_server.py --port 4748

# Rebuild evidence/MANIFEST.sha256 and request a fresh RFC 3161 timestamp
# (needs network + OpenSSL with CA bundle). Run after changing evidence.
stamp:
	$(PYTHON) scripts/stamp_evidence.py

# Signed 4-replica Byzantine protocol proof (no Virtax cluster needed).
# Rewrites evidence/quorum_bft_demo.json.
bft:
	$(PYTHON) scripts/quorum_bft_demo.py

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
