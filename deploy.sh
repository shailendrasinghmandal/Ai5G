#!/bin/bash
# NetSlice backend setup script — deploy configs, restart services, register subscriber
set -e

echo "=== Step 1: Backing up original configs ==="
cp /etc/open5gs/amf.yaml /etc/open5gs/amf.yaml.bak 2>/dev/null || true
cp /etc/open5gs/smf.yaml /etc/open5gs/smf.yaml.bak 2>/dev/null || true
cp /etc/open5gs/nssf.yaml /etc/open5gs/nssf.yaml.bak 2>/dev/null || true

echo "=== Step 2: Deploying updated configs ==="
cp /home/shailendra/project/amf.yaml /etc/open5gs/amf.yaml
cp /home/shailendra/project/smf.yaml /etc/open5gs/smf.yaml
cp /home/shailendra/project/nssf.yaml /etc/open5gs/nssf.yaml
echo "Configs deployed."

echo "=== Step 3: Stopping Open5GS WebUI (freeing port 9999) ==="
systemctl stop open5gs-webui 2>/dev/null || true
systemctl disable open5gs-webui 2>/dev/null || true
echo "WebUI stopped."

echo "=== Step 4: Restarting Open5GS core services ==="
systemctl restart open5gs-nrfd
systemctl restart open5gs-scpd
systemctl restart open5gs-amfd
systemctl restart open5gs-smfd
systemctl restart open5gs-upfd
systemctl restart open5gs-ausfd
systemctl restart open5gs-udmd
systemctl restart open5gs-udrd
systemctl restart open5gs-pcfd
systemctl restart open5gs-nssfd
systemctl restart open5gs-bsfd
echo "All Open5GS services restarted."

echo "=== Step 5: Verifying services ==="
systemctl is-active open5gs-amfd open5gs-smfd open5gs-upfd open5gs-nssfd

echo "=== DONE ==="
