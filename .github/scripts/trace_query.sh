#!/bin/bash
#
# Trace a query with pg_plan_alternatives and check the trace: the plan
# alternatives (ADD_PATH) and the chosen plan (CREATE_PLAN) are traced, the
# chosen plan contains the join, and its scans have the OIDs of the tables.
#
# Usage: trace_query.sh <postgres binary> <psql command> [tracer options]
#
# The psql command connects to the database of the test (e.g.,
# 'sudo -u postgres psql'). The test tables of examples/setup.sql are created.
###############################################

set -euo pipefail

POSTGRES=$1
read -r -a PSQL <<< "$2"
shift 2

OUT=$(mktemp -d)
QUERY="SELECT * FROM test1 LEFT JOIN test2 ON (test1.id = test2.id) ORDER BY test1.id"

# Matches the tracer, but not the command line of pkill itself
TRACER_PATTERN="[p]g_plan_alternatives -x $POSTGRES"

# Read by the shell, the database user might not have access to the file
"${PSQL[@]}" -X -q -v ON_ERROR_STOP=1 < examples/setup.sql
OIDS=$("${PSQL[@]}" -X -At -c "SELECT string_agg(oid::text, ',') FROM pg_class WHERE relname IN ('test1', 'test2')")

# The tracer runs in the background, where SIGINT is ignored, so it is
# stopped by SIGTERM (the events are written immediately)
sudo env "PATH=$PATH" pg_plan_alternatives -x "$POSTGRES" -v -j -o "$OUT/trace.json" "$@" > "$OUT/tracer.log" 2>&1 &
TRACER=$!

for _ in $(seq 1 300); do
    grep -q "Tracing plan alternatives" "$OUT/tracer.log" && break
    # Not kill -0: the tracer (sudo) runs as root, and signaling it is not
    # permitted, which kill -0 reports like a stopped process
    if ! ps -p "$TRACER" > /dev/null; then
        status=0
        wait "$TRACER" || status=$?
        cat "$OUT/tracer.log"
        echo "The tracer stopped (exit code $status)" >&2
        exit 1
    fi
    sleep 1
done

"${PSQL[@]}" -X -q -c "$QUERY" > /dev/null

# Wait until all events are written
last=-1
while current=$(stat -c %s "$OUT/trace.json"); [ "$current" != "$last" ]; do
    last=$current
    sleep 3
done

sudo pkill -TERM -f "$TRACER_PATTERN"
wait "$TRACER" || true

grep -v "^DWARF offset" "$OUT/tracer.log"

python - "$OUT/trace.json" "$OIDS" "$OUT/tracer.log" <<'EOF'
import json
import sys

events = [json.loads(line) for line in open(sys.argv[1])]
oids = {int(oid) for oid in sys.argv[2].split(",")}
log = open(sys.argv[3]).read()

assert "events lost" not in log, "events were lost"

add_paths = [e for e in events if e["event_type"] == "ADD_PATH"]
chosen = [e for e in events if e["event_type"] == "CREATE_PLAN"]
print(f"{len(add_paths)} ADD_PATH events, {len(chosen)} CREATE_PLAN events")
for event in chosen:
    print(
        f"  {event['path_type']} ({event['path_node_type_name']}) "
        f"rel {event['parent_rel_oid']} {event['join_type_name']} "
        f"cost {event['total_cost']:.2f}"
    )

assert add_paths, "no plan alternatives traced"
assert any(e["join_type_name"] == "JOIN_LEFT" for e in chosen), "no left join"

# The tables are resolved by the probe of set_rel_pathlist
scanned = {e["parent_rel_oid"] for e in chosen if e["parent_rel_oid"]}
assert scanned == oids, f"scanned relations {scanned}, expected {oids}"

print("Trace OK")
EOF
