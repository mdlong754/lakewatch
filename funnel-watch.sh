#!/bin/bash
# Lakewatch phone-app watchdog.
# Every 5 minutes: checks that the phone app answers from the internet through
# Tailscale Funnel, and restarts Funnel (then Tailscale itself) if it doesn't.
#
# Install once (asks for your Pi password):
#   curl -fsSL https://raw.githubusercontent.com/mdlong754/lakewatch/main/funnel-watch.sh -o /tmp/fw.sh && sudo bash /tmp/fw.sh install
# See what it has done:
#   journalctl -t lakewatch-watch --since today

PORT=8090
TAG=lakewatch-watch

if [ "$1" = "install" ]; then
    [ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
    install -m 755 "$0" /usr/local/bin/lakewatch-funnel-watch
    cat > /etc/systemd/system/lakewatch-funnel-watch.service <<EOF
[Unit]
Description=Lakewatch phone app watchdog (Tailscale Funnel)
After=network-online.target tailscaled.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/lakewatch-funnel-watch
EOF
    cat > /etc/systemd/system/lakewatch-funnel-watch.timer <<EOF
[Unit]
Description=Check the Lakewatch phone app every 5 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable --now lakewatch-funnel-watch.timer
    echo "Watchdog installed. It checks the phone app every 5 minutes."
    exit 0
fi

# Our public address, e.g. stbweatherstation.tailfd964a.ts.net
HOST=$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null)
[ -n "$HOST" ] || { logger -t $TAG "Tailscale not answering; restarting it"; systemctl restart tailscaled; sleep 20; tailscale funnel --bg $PORT >/dev/null; exit 0; }

# Look the address up on the public internet (the Pi's own Tailscale would answer
# with its private address and skip the path phones actually use).
public_ip() {
    curl -s -m 10 -H 'accept: application/dns-json' "https://cloudflare-dns.com/dns-query?name=$HOST&type=A" |
        python3 -c 'import json,sys; a=[x["data"] for x in json.load(sys.stdin).get("Answer",[]) if x.get("type")==1]; print(a[0] if a else "")' 2>/dev/null
}
check() {
    local ip; ip=$(public_ip)
    [ -n "$ip" ] || return 1
    [ "$(curl -s -o /dev/null -m 20 -w '%{http_code}' --resolve "$HOST:443:$ip" "https://$HOST/login")" = "200" ]
}

# Don't blame Funnel when the house's internet is simply down.
curl -s -o /dev/null -m 10 https://www.google.com || exit 0

check && exit 0
sleep 30
check && exit 0

logger -t $TAG "Phone app not reachable from the internet; restarting Tailscale Funnel"
tailscale funnel --bg $PORT >/dev/null 2>&1
sleep 20
if check; then logger -t $TAG "Fixed by restarting Funnel"; exit 0; fi

logger -t $TAG "Still unreachable; restarting Tailscale"
systemctl restart tailscaled
sleep 25
tailscale funnel --bg $PORT >/dev/null 2>&1
sleep 20
if check; then logger -t $TAG "Fixed by restarting Tailscale"; else logger -t $TAG "Still unreachable; will try again in 5 minutes"; fi
