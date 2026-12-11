#!/usr/bin/env bash
# Quick health check after syncing the ransim app: is the gNB attached, did
# each slice's UE get a PDU session, and does traffic cross the user plane?
set -uo pipefail
NS="${NS:-open5gs}"
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; }

echo "gNB"
if kubectl -n "$NS" logs deploy/ueransim-gnb -c gnb --tail=200 | grep -q "NG Setup procedure is successful"; then
  ok "NG Setup with the AMF succeeded"
else
  fail "no successful NG Setup in gNB logs (check SCTP, AMF_HOSTNAME, slice list)"
fi

for s in embb urllc; do
  echo "Slice $s"
  logs=$(kubectl -n "$NS" logs "deploy/ues-$s" -c ues --tail=300)
  grep -q "Initial Registration is successful" <<<"$logs" && ok "registration" || fail "registration (see: kubectl -n $NS logs deploy/ues-$s -c ues)"
  grep -q "PDU Session establishment is successful" <<<"$logs" && ok "PDU session" || fail "PDU session"
  if kubectl -n "$NS" exec "deploy/ues-$s" -c ues -- ping -I uesimtun0 -c 3 -W 2 10.45.0.1 >/dev/null 2>&1; then
    ok "ping through uesimtun0 to the UPF gateway"
  else
    fail "ping through uesimtun0 (GTP-U path gNB <-> UPF)"
  fi
  kubectl -n "$NS" exec "deploy/ues-$s" -c probe -- wget -qO- localhost:9101/metrics 2>/dev/null \
    | grep -q '^ue_tun_interfaces' && ok "probe exporter answering" || fail "probe exporter"
done
