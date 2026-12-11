#!/usr/bin/env bash
# Slice load test: steps both UE deployments through STAGES UEs per slice,
# times how long until every UE has a PDU session (a uesimtunX interface),
# reads AMF/SMF counter deltas from Prometheus, then runs iperf3 (downlink)
# and ping through the 5G user plane on each slice at the same time.
#
# Needs: kubectl (context pointing at the cluster), curl, jq, and
# Prometheus reachable at $PROM, e.g.
#   kubectl -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090 &
#
# Usage: loadtest/run.sh                # stages 1 10 25 50
#        STAGES="1 5" loadtest/run.sh
# Output: loadtest/results/<timestamp>.csv (one row per stage per slice)
#
# Note: this patches the UE Deployments directly, so ArgoCD shows the ransim
# app OutOfSync while it runs. The script puts the Git value (1 UE) back at
# the end; a sync of the ransim app does the same.
set -euo pipefail

NS="${NS:-open5gs}"
PROM="${PROM:-http://localhost:9090}"
STAGES="${STAGES:-1 10 25 50}"
TIMEOUT="${TIMEOUT:-300}"        # seconds to wait for all UEs in a stage
SETTLE="${SETTLE:-35}"           # wait for probe interval + scrape before reading counters
IPERF_SECS="${IPERF_SECS:-20}"
SLICES=(embb urllc)
declare -A SNSSAI=([embb]="1-111111" [urllc]="2-222222")
declare -A IPERF_PORT=([embb]=5201 [urllc]=5202)

OUT_DIR="$(dirname "$0")/results"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/$(date +%Y%m%d-%H%M%S).csv"
echo "stage_ues,slice,snssai,tunnels_up,secs_to_all_up,reg_req,reg_succ,auth_reject,pdu_req,pdu_succ,dl_mbps,rtt_avg_ms,rtt_max_ms" > "$OUT"

prom() { # instant query -> first value or 0
  curl -sf --get --data-urlencode "query=$1" "$PROM/api/v1/query" \
    | jq -r '.data.result[0].value[1] // "0"'
}
counter() { prom "sum($1{namespace=\"$NS\"$2})"; }

set_ues() { # slice count
  kubectl -n "$NS" patch deploy "ues-$1" --type=json -p \
    "[{\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/args\",\"value\":[\"ue\",\"-n\",\"$2\"]}]" >/dev/null
}

tunnels() { # slice -> number of uesimtunX in the UE pod
  kubectl -n "$NS" exec "deploy/ues-$1" -c ues -- \
    sh -c 'ls /sys/class/net | grep -c "^uesimtun" || true' 2>/dev/null || echo 0
}

restore() {
  echo "Restoring 1 UE per slice (the value in Git)"
  for s in "${SLICES[@]}"; do set_ues "$s" 1 || true; done
}
trap restore EXIT

curl -sf "$PROM/-/ready" >/dev/null || { echo "Prometheus not reachable at $PROM" >&2; exit 1; }

for N in $STAGES; do
  echo "=== Stage: $N UEs per slice"
  reg_req0=$(counter fivegs_amffunction_rm_reginitreq "")
  reg_succ0=$(counter fivegs_amffunction_rm_reginitsucc "")
  rej0=$(counter fivegs_amffunction_amf_authreject "")
  declare -A pdu_req0 pdu_succ0 up secs
  for s in "${SLICES[@]}"; do
    f=",snssai=\"${SNSSAI[$s]}\""
    pdu_req0[$s]=$(counter fivegs_smffunction_sm_pdusessioncreationreq "$f")
    pdu_succ0[$s]=$(counter fivegs_smffunction_sm_pdusessioncreationsucc "$f")
  done

  start=$(date +%s)
  for s in "${SLICES[@]}"; do set_ues "$s" "$N"; done
  for s in "${SLICES[@]}"; do kubectl -n "$NS" rollout status "deploy/ues-$s" --timeout=120s >/dev/null; done

  for s in "${SLICES[@]}"; do up[$s]=0; secs[$s]=""; done
  while :; do
    now=$(date +%s); done_all=1
    for s in "${SLICES[@]}"; do
      [[ -n "${secs[$s]}" ]] && continue
      up[$s]=$(tunnels "$s")
      if (( up[$s] >= N )); then secs[$s]=$(( now - start )); else done_all=0; fi
    done
    (( done_all )) && break
    if (( now - start > TIMEOUT )); then
      echo "Timeout: embb=${up[embb]}/$N urllc=${up[urllc]}/$N"; break
    fi
    sleep 1
  done

  echo "Waiting ${SETTLE}s for metrics to be scraped"
  sleep "$SETTLE"
  reg_req=$(jq -n "$(counter fivegs_amffunction_rm_reginitreq "") - $reg_req0")
  reg_succ=$(jq -n "$(counter fivegs_amffunction_rm_reginitsucc "") - $reg_succ0")
  rej=$(jq -n "$(counter fivegs_amffunction_amf_authreject "") - $rej0")

  # Traffic on both slices at the same time, from each slice's first UE
  for s in "${SLICES[@]}"; do
    (
      kubectl -n "$NS" exec "deploy/ues-$s" -c ues -- sh -c "
        ip=\$(ip -4 -o addr show uesimtun0 | awk '{print \$4}' | cut -d/ -f1)
        iperf3 -c iperf3.$NS.svc.cluster.local -p ${IPERF_PORT[$s]} -B \$ip -t $IPERF_SECS -R -J" \
        > "/tmp/iperf-$s.json" 2>/dev/null || echo '{}' > "/tmp/iperf-$s.json"
    ) &
    (
      kubectl -n "$NS" exec "deploy/ues-$s" -c ues -- \
        ping -I uesimtun0 -c 50 -i 0.2 10.45.0.1 > "/tmp/ping-$s.txt" 2>/dev/null || true
    ) &
  done
  wait

  for s in "${SLICES[@]}"; do
    f=",snssai=\"${SNSSAI[$s]}\""
    pdu_req=$(jq -n "$(counter fivegs_smffunction_sm_pdusessioncreationreq "$f") - ${pdu_req0[$s]}")
    pdu_succ=$(jq -n "$(counter fivegs_smffunction_sm_pdusessioncreationsucc "$f") - ${pdu_succ0[$s]}")
    dl=$(jq -r '((.end.sum_received.bits_per_second // 0) / 1e6 * 100 | round) / 100' "/tmp/iperf-$s.json")
    rtt=$(sed -nE 's#.*= [0-9.]+/([0-9.]+)/([0-9.]+).*#\1,\2#p' "/tmp/ping-$s.txt")
    echo "$N,$s,${SNSSAI[$s]},${up[$s]},${secs[$s]:-timeout},$reg_req,$reg_succ,$rej,$pdu_req,$pdu_succ,$dl,${rtt:-,}" | tee -a "$OUT"
  done
done

echo "Results: $OUT"
echo "Note: reg_req/reg_succ/auth_reject are AMF totals for both slices (no per-slice label in Open5GS 2.7.5)."
