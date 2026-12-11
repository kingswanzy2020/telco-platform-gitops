#!/usr/bin/env python3
"""Builds the "5G Core - Network Slices" Grafana dashboard JSON.

Kept as code so panels stay consistent; output goes into
base/slice-dashboards/5g-slices-dashboard.json. Run:
  python3 scripts/build-dashboard.py > base/slice-dashboards/5g-slices-dashboard.json
"""
import json

DS = {"type": "prometheus", "uid": "${datasource}"}
SLICE_RE = '1-111111|2-222222'
panels = []
_id = 0


def panel(kind, title, targets, x, y, w, h, unit=None, desc="", **extra):
    global _id
    _id += 1
    p = {
        "id": _id, "type": kind, "title": title, "description": desc,
        "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [dict(datasource=DS, refId=chr(65 + i), **t) for i, t in enumerate(targets)],
        "fieldConfig": {"defaults": {}, "overrides": []},
        "options": {},
    }
    if unit:
        p["fieldConfig"]["defaults"]["unit"] = unit
    p.update(extra)
    panels.append(p)


def row(title, y):
    global _id
    _id += 1
    panels.append({"id": _id, "type": "row", "title": title, "collapsed": False,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})


def t(expr, legend=""):
    return {"expr": expr, "legendFormat": legend, "range": True}


# --- Row 1: control plane health ---
row("Control plane", 0)
panel("stat", "gNBs connected", [t('sum(gnb{namespace="open5gs"})')], 0, 1, 4, 4,
      desc="AMF gauge: gNBs with a live NG Setup")
panel("stat", "UEs on the RAN", [t('sum(ran_ue{namespace="open5gs"})')], 4, 1, 4, 4,
      desc="AMF gauge: UE contexts held for connected gNBs")
panel("stat", "Registration success (15m)",
      [t('sum(increase(fivegs_amffunction_rm_reginitsucc{namespace="open5gs"}[15m]))'
         ' / clamp_min(sum(increase(fivegs_amffunction_rm_reginitreq{namespace="open5gs"}[15m])), 1)')],
      8, 1, 4, 4, unit="percentunit",
      desc="Initial registrations accepted / requested over 15 minutes (all slices; Open5GS 2.7.5 has no per-slice label on these counters)",
      fieldConfig={"defaults": {"unit": "percentunit", "min": 0, "max": 1,
                                "thresholds": {"mode": "absolute", "steps": [
                                    {"color": "red", "value": None},
                                    {"color": "orange", "value": 0.95},
                                    {"color": "green", "value": 0.99}]}},
                   "overrides": []})
panel("stat", "Auth rejects (15m)",
      [t('sum(increase(fivegs_amffunction_amf_authreject{namespace="open5gs"}[15m]))')],
      12, 1, 4, 4, desc="Usually a key/OPC mismatch between UERANSIM and the subscriber CR")
panel("stat", "UPF PFCP sessions", [t('sum(fivegs_upffunction_upf_sessionnbr{namespace="open5gs"})')],
      16, 1, 4, 4, desc="N4 sessions the UPF holds (one per PDU session)")
panel("stat", "Operator reconciles/s",
      [t('sum(rate(controller_runtime_reconcile_total{namespace="open5gs",controller="open5gs"}[5m]))')],
      20, 1, 4, 4, unit="reqps")

# --- Row 2: per-slice registration + sessions ---
row("Per slice: subscribers and PDU sessions", 5)
panel("timeseries", "Registered subscribers per slice",
      [t(f'sum by (snssai) (fivegs_amffunction_rm_registeredsubnbr{{namespace="open5gs",snssai=~"{SLICE_RE}"}})', "S-NSSAI {{snssai}}")],
      0, 6, 8, 8, desc="AMF gauge labelled by S-NSSAI (SST-SD)")
panel("timeseries", "Active PDU sessions per slice",
      [t(f'sum by (snssai) (fivegs_smffunction_sm_sessionnbr{{namespace="open5gs",snssai=~"{SLICE_RE}"}})', "S-NSSAI {{snssai}}")],
      8, 6, 8, 8, desc="SMF gauge. Needs smf.serviceMonitor: true in the Open5GS CR")
panel("timeseries", "PDU session setup success per slice (5m)",
      [t(f'sum by (snssai) (increase(fivegs_smffunction_sm_pdusessioncreationsucc{{namespace="open5gs",snssai=~"{SLICE_RE}"}}[5m]))'
         f' / clamp_min(sum by (snssai) (increase(fivegs_smffunction_sm_pdusessioncreationreq{{namespace="open5gs",snssai=~"{SLICE_RE}"}}[5m])), 1)',
         "S-NSSAI {{snssai}}")],
      16, 6, 8, 8, unit="percentunit")

# --- Row 3: per-slice user plane (probe sidecars) ---
row("Per slice: user plane (measured from the UE side)", 14)
panel("timeseries", "Throughput per slice (downlink + uplink)",
      [t('sum by (slice) (rate(ue_tun_rx_bytes_total[1m])) * 8', "{{slice}} downlink"),
       t('sum by (slice) (rate(ue_tun_tx_bytes_total[1m])) * 8', "{{slice}} uplink")],
      0, 15, 12, 8, unit="bps",
      desc="Bytes through the UEs' uesimtunX interfaces, i.e. traffic that crossed gNB -> GTP-U -> UPF")
panel("timeseries", "User-plane RTT per slice (UE -> UPF gateway)",
      [t('avg by (slice) (ue_probe_rtt_ms)', "{{slice}} avg"),
       t('max by (slice) (ue_probe_rtt_ms)', "{{slice}} worst UE")],
      12, 15, 8, 8, unit="ms")
panel("stat", "Probe loss per slice",
      [t('avg by (slice) (ue_probe_loss_ratio)', "{{slice}}")],
      20, 15, 4, 8, unit="percentunit")
panel("timeseries", "UE tunnels up per slice",
      [t('sum by (slice) (ue_tun_interfaces)', "{{slice}}")],
      0, 23, 8, 7, desc="One uesimtunX per established PDU session")

# --- Row 3b: UPF N3 ---
panel("timeseries", "UPF N3 GTP-U packets/s",
      [t('sum(rate(fivegs_ep_n3_gtp_indatapktn3upf{namespace="open5gs"}[1m]))', "in (from gNB)"),
       t('sum(rate(fivegs_ep_n3_gtp_outdatapktn3upf{namespace="open5gs"}[1m]))', "out (to gNB)")],
      8, 23, 8, 7, unit="pps")
panel("timeseries", "UPF N3 volume by QoS flow",
      [t('sum by (qfi) (rate(fivegs_ep_n3_gtp_indatavolumeqosleveln3upf{namespace="open5gs"}[1m])) * 8', "in qfi={{qfi}}"),
       t('sum by (qfi) (rate(fivegs_ep_n3_gtp_outdatavolumeqosleveln3upf{namespace="open5gs"}[1m])) * 8', "out qfi={{qfi}}")],
      16, 23, 8, 7, unit="bps",
      desc="Both slices share one UPF and QFI in operator 1.0.7, so this is the total, not per slice")

# --- Row 4: resources ---
row("Network function resources", 30)
panel("timeseries", "CPU per NF pod",
      [t('sum by (pod) (rate(container_cpu_usage_seconds_total{namespace="open5gs",container!="",container!="POD"}[2m]))', "{{pod}}")],
      0, 31, 12, 8, unit="cores")
panel("timeseries", "Memory per NF pod",
      [t('sum by (pod) (container_memory_working_set_bytes{namespace="open5gs",container!="",container!="POD"})', "{{pod}}")],
      12, 31, 12, 8, unit="bytes")

dash = {
    "uid": "open5gs-slices",
    "title": "5G Core - Network Slices",
    "tags": ["open5gs", "5g", "slicing"],
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 1,
    "refresh": "15s",
    "time": {"from": "now-1h", "to": "now"},
    "templating": {"list": [{
        "name": "datasource", "label": "Data source", "type": "datasource",
        "query": "prometheus", "current": {}, "hide": 0,
    }]},
    "annotations": {"list": []},
    "panels": panels,
}
print(json.dumps(dash, indent=2))
