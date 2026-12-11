#!/usr/bin/env python3
"""Per-slice user-plane probe for UERANSIM UE pods.

Runs as a sidecar in a UE pod (same network namespace as nr-ue), so it can
see the UE's TUN interfaces (uesimtun0, uesimtun1, ...). Every INTERVAL
seconds it:
  * reads rx/tx byte counters of each uesimtun* interface (traffic that
    really went through the 5G user plane: UE -> gNB -> GTP-U -> UPF)
  * pings each target through each TUN interface (RTT + loss)
and serves the results in Prometheus text format on :PORT/metrics.

Standard library only, so it runs on a plain python:3-alpine image.
"""
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SLICE = os.environ.get("SLICE", "unknown")          # e.g. embb / urllc
SNSSAI = os.environ.get("SNSSAI", "")               # e.g. 1-111111
TARGETS = [t for t in os.environ.get("PING_TARGETS", "10.45.0.1").split(",") if t]
INTERVAL = float(os.environ.get("INTERVAL", "15"))
PING_COUNT = os.environ.get("PING_COUNT", "3")
MAX_PING_IFACES = int(os.environ.get("MAX_PING_IFACES", "5"))  # cap pings at high UE counts
PORT = int(os.environ.get("PORT", "9101"))

RTT_RE = re.compile(r"(?:rtt|round-trip) min/avg/max(?:/mdev)? = [\d.]+/([\d.]+)/")
LOSS_RE = re.compile(r"([\d.]+)% packet loss")

_lock = threading.Lock()
_body = b""


def tun_ifaces():
    return sorted(
        (i for i in os.listdir("/sys/class/net") if i.startswith("uesimtun")),
        key=lambda i: int(i[len("uesimtun"):] or 0),
    )


def read_counter(iface, name):
    try:
        with open(f"/sys/class/net/{iface}/statistics/{name}") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def ping(iface, target):
    """Returns (avg_rtt_ms or None, loss_ratio)."""
    try:
        out = subprocess.run(
            ["ping", "-I", iface, "-c", PING_COUNT, "-W", "2", target],
            capture_output=True, text=True, timeout=30,
        ).stdout
    except (subprocess.TimeoutExpired, OSError):
        return None, 1.0
    rtt = RTT_RE.search(out)
    loss = LOSS_RE.search(out)
    return (float(rtt.group(1)) if rtt else None,
            float(loss.group(1)) / 100 if loss else 1.0)


def lbl(**kw):
    base = {"slice": SLICE, "snssai": SNSSAI}
    base.update(kw)
    return "{" + ",".join(f'{k}="{v}"' for k, v in base.items()) + "}"


def collect():
    ifaces = tun_ifaces()
    lines = [
        "# HELP ue_tun_interfaces Number of UE TUN interfaces up (one per PDU session).",
        "# TYPE ue_tun_interfaces gauge",
        f"ue_tun_interfaces{lbl()} {len(ifaces)}",
        "# HELP ue_tun_rx_bytes_total Bytes received on the UE TUN interface (downlink).",
        "# TYPE ue_tun_rx_bytes_total counter",
        "# HELP ue_tun_tx_bytes_total Bytes sent on the UE TUN interface (uplink).",
        "# TYPE ue_tun_tx_bytes_total counter",
    ]
    for i in ifaces:
        for metric, name in (("ue_tun_rx_bytes_total", "rx_bytes"),
                             ("ue_tun_tx_bytes_total", "tx_bytes")):
            v = read_counter(i, name)
            if v is not None:
                lines.append(f"{metric}{lbl(iface=i)} {v}")

    lines += [
        "# HELP ue_probe_rtt_ms Average ICMP round trip through the 5G user plane.",
        "# TYPE ue_probe_rtt_ms gauge",
        "# HELP ue_probe_loss_ratio ICMP loss ratio through the 5G user plane (0-1).",
        "# TYPE ue_probe_loss_ratio gauge",
    ]
    for i in ifaces[:MAX_PING_IFACES]:
        for t in TARGETS:
            rtt, loss = ping(i, t)
            if rtt is not None:
                lines.append(f"ue_probe_rtt_ms{lbl(iface=i, target=t)} {rtt}")
            lines.append(f"ue_probe_loss_ratio{lbl(iface=i, target=t)} {loss}")
    return ("\n".join(lines) + "\n").encode()


def loop():
    global _body
    while True:
        started = time.time()
        body = collect()
        with _lock:
            _body = body
        time.sleep(max(1.0, INTERVAL - (time.time() - started)))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/metrics", "/"):
            self.send_response(404)
            self.end_headers()
            return
        with _lock:
            body = _body
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep pod logs quiet
        pass


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
