# tradeguide / sre: log monitoring (config only)

Loki + Grafana Alloy + Grafana in Docker Desktop. Reads tradelogger.log and
asgboom.log READ-ONLY. tradeguide (Flask, ASGBOOM, Telegram) is not changed.
Not needed on Senthil's PC.

## Start / stop (from this folder)
    docker compose up -d        # start
    docker compose ps           # status
    docker compose logs alloy   # if logs do not appear
    docker compose down         # stop (data kept in Docker volumes)

## Use
- Grafana: http://localhost:3000  (first login admin/admin, then change it)
- Explore -> Loki:
    {job="tradelogger"} |= "ERROR"
    {job="tradelogger", level="ERROR"}
    {job="tradelogger"} |= "TG alerts"
    {job="asgboom"} |= "Sent:"
- Alloy status: http://localhost:12345

## Notes
- Only new log lines are collected (tail_from_end), starting from first start.
- Times are IST (log timestamps parsed as Asia/Kolkata).
- prometheus.yml / metrics will be added later, only if /metrics is added to app.py.
