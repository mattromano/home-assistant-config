# Service failure alerts

When a watched service fails, systemd runs `unit-failed-notify@<unit>.service`. That calls
`script.notify_matt` in Home Assistant with the service name and its last log lines. Each service alerts at
most once every 6 hours, so a timer that keeps failing doesn't flood the bell.

Watched: quake-events, quake-sequence, quake-views, station-relay, seismo-influx.

Install (as root):

    cp unit-failed-notify /usr/local/bin/ && chmod 755 /usr/local/bin/unit-failed-notify
    cp unit-failed-notify@.service /etc/systemd/system/
    for u in quake-events quake-sequence quake-views station-relay seismo-influx; do
      mkdir -p /etc/systemd/system/$u.service.d && cp notify-on-failure.conf /etc/systemd/system/$u.service.d/
    done
    systemctl daemon-reload

Needs the HA token in /etc/kitchen-ha/api_token. To watch another service, give it the same drop-in.
