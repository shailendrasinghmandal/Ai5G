#!/bin/bash
#
# NetSlice — Full Backend Setup Script
# Run with: sudo bash /home/shailendra/project/setup_all.sh
#
set -e

echo "╔══════════════════════════════════════════════════════╗"
echo "║         NetSlice Backend — Full Setup                ║"
echo "╚══════════════════════════════════════════════════════╝"
echo ""

# ─── Step 1: Back up original configs ─────────────────────────────────────────
echo ">>> [1/5] Backing up original configs..."
cp /etc/open5gs/amf.yaml  /etc/open5gs/amf.yaml.bak  2>/dev/null || true
cp /etc/open5gs/smf.yaml  /etc/open5gs/smf.yaml.bak  2>/dev/null || true
cp /etc/open5gs/nssf.yaml /etc/open5gs/nssf.yaml.bak 2>/dev/null || true
echo "    Backups saved (.bak)"

# ─── Step 2: Deploy updated configs ──────────────────────────────────────────
echo ">>> [2/5] Deploying updated Open5GS configs..."
cp /home/shailendra/project/amf.yaml  /etc/open5gs/amf.yaml
cp /home/shailendra/project/smf.yaml  /etc/open5gs/smf.yaml
cp /home/shailendra/project/nssf.yaml /etc/open5gs/nssf.yaml
echo "    AMF, SMF, NSSF configs deployed"

# ─── Step 3: Stop Open5GS WebUI (free port 9999) ─────────────────────────────
echo ">>> [3/5] Stopping Open5GS WebUI (freeing port 9999)..."
systemctl stop open5gs-webui 2>/dev/null || true
systemctl disable open5gs-webui 2>/dev/null || true
echo "    WebUI stopped"

# ─── Step 4: Restart Open5GS core services ───────────────────────────────────
echo ">>> [4/5] Restarting Open5GS core services..."
for svc in nrfd scpd amfd smfd upfd ausfd udmd udrd pcfd nssfd bsfd; do
  systemctl restart open5gs-${svc} 2>/dev/null && echo "    ✓ open5gs-${svc}" || echo "    ✗ open5gs-${svc} (failed)"
done

# ─── Step 5: Verify services ─────────────────────────────────────────────────
echo ">>> [5/5] Verifying critical services..."
echo ""
for svc in amfd smfd upfd nssfd nrfd; do
  status=$(systemctl is-active open5gs-${svc} 2>/dev/null)
  if [ "$status" = "active" ]; then
    echo "    ✓ open5gs-${svc}: ACTIVE"
  else
    echo "    ✗ open5gs-${svc}: $status"
  fi
done

echo ""
echo "╔══════════════════════════════════════════════════════╗"
echo "║  Open5GS configs deployed and services restarted!   ║"
echo "║                                                      ║"
echo "║  Next steps (run as regular user):                   ║"
echo "║  1. node /home/shailendra/project/server.js          ║"
echo "║  2. sudo ./build/nr-gnb -c config/gnb.yaml           ║"
echo "║  3. sudo ./build/nr-ue  -c config/ue.yaml            ║"
echo "╚══════════════════════════════════════════════════════╝"
