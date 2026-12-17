import time
from datetime import datetime, timezone

print("[FIRE AZIM] Starter Python service initialized.", flush=True)
counter = 0
while True:
    counter += 1
    ts = datetime.now(timezone.utc).isoformat()
    print(f"[{ts}] Heartbeat #{counter}", flush=True)
    time.sleep(5)
