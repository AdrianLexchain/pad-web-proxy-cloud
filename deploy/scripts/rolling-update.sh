#!/usr/bin/env bash
# Rolling update of the containers on the droplets, one DW node at a time.
#   usage: deploy/scripts/rolling-update.sh <image-tag>
# Needs: terraform state (outputs), jq, an SSH key accepted by the droplets.
# The proxy keeps serving from the other DW nodes while one is restarted
# (health checks + circuit breaker skip it). The proxy itself is restarted
# last, which is a short interruption (single proxy instance).
set -euo pipefail

TAG="${1:?usage: rolling-update.sh <image-tag>}"
TF_DIR="$(cd "$(dirname "$0")/../terraform" && pwd)"
PROXY_IP="$(terraform -chdir="$TF_DIR" output -raw proxy_public_ip)"
REPO="$(terraform -chdir="$TF_DIR" output -raw image_repository)"
mapfile -t DW_IPS < <(terraform -chdir="$TF_DIR" output -json dw_private_ips | jq -r '.[]')

SSH_OPTS=(-o StrictHostKeyChecking=accept-new -o BatchMode=yes -o ConnectTimeout=10)
bastion() { ssh "${SSH_OPTS[@]}" "root@${PROXY_IP}" "$@"; }
dw() {
  local ip="$1"; shift
  ssh "${SSH_OPTS[@]}" -o ProxyCommand="ssh ${SSH_OPTS[*]} -W %h:%p root@${PROXY_IP}" "root@${ip}" "$@"
}

# Wait for cloud-init on first boot.
bastion "cloud-init status --wait >/dev/null"

for ip in "${DW_IPS[@]}"; do
  echo "== DW node ${ip}: ${REPO}/warehouse:${TAG}"
  dw "$ip" "cloud-init status --wait >/dev/null; echo '${REPO}/warehouse:${TAG}' > /etc/pad/image && /opt/pad/run.sh"
  for attempt in $(seq 1 30); do
    if bastion "curl -fsS --max-time 2 http://${ip}:8000/health/ready" >/dev/null 2>&1; then
      echo "   ready"
      break
    fi
    if [ "$attempt" -eq 30 ]; then
      echo "   DW node ${ip} is not ready after 60 s, stopping the rollout" >&2
      exit 1
    fi
    sleep 2
  done
done

echo "== proxy ${PROXY_IP}: ${REPO}/proxy:${TAG}"
bastion "echo '${REPO}/proxy:${TAG}' > /etc/pad/image && /opt/pad/run.sh"
for attempt in $(seq 1 30); do
  if curl -fsS --max-time 2 "http://${PROXY_IP}/health/ready"; then
    echo
    echo "deployed ${TAG}"
    exit 0
  fi
  sleep 2
done
echo "proxy is not ready after 60 s" >&2
exit 1
