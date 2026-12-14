#!/bin/bash
#
# Regenerate the example traces in examples/ (JSON, SVG) and the text traces
# and EXPLAIN outputs that are shown in the README.
#
# For each query in examples/*.sql, the tracer is started (JSON and text
# output), the query is executed, and the tracer is stopped once all events
# are written. Then the EXPLAIN output is captured and the SVG is created.
#
# Usage:
#   scripts/regenerate_examples.sh -p <postgres install dir> -c <url> [options]
#
#   -p DIR     PostgreSQL installation (contains bin/postgres and bin/psql)
#   -c URL     Connection URL of the database with the test tables, also
#              used to resolve OIDs in the graphs
#              (e.g., postgresql://user@localhost/db)
#   -o DIR     Directory for the text traces and EXPLAIN outputs
#              (default: a new temporary directory)
#   --setup    Create the test tables test1 and test2 (examples/setup.sql)
#              before tracing; existing tables with these names are dropped
#   -h         Show this help
#
# Example:
#   scripts/regenerate_examples.sh -p ~/postgresql-sandbox/bin/REL_18_1_DEBUG \
#       -c postgresql://jan@localhost/jan2

set -euo pipefail

usage() {
    sed -n '3,/^$/p' "$0" | sed -e 's/^# \{0,1\}//'
    exit "${1:-0}"
}

PG_DIR=""
DB_URL=""
OUT=""
SETUP=0

while [ $# -gt 0 ]; do
    case "$1" in
        -p) PG_DIR=$2; shift 2 ;;
        -c) DB_URL=$2; shift 2 ;;
        -o) OUT=$2; shift 2 ;;
        --setup) SETUP=1; shift ;;
        -h|--help) usage 0 ;;
        *) echo "Unknown option: $1" >&2; usage 1 ;;
    esac
done

[ -n "$PG_DIR" ] && [ -n "$DB_URL" ] || usage 1

REPO=$(cd "$(dirname "$0")/.." && pwd)
EXAMPLES=$REPO/examples
POSTGRES=$PG_DIR/bin/postgres
[ -x "$POSTGRES" ] || { echo "PostgreSQL binary not found: $POSTGRES" >&2; exit 1; }
NODETAGS=$("$PG_DIR/bin/pg_config" --includedir-server)/nodes/nodetags.h
OUT=${OUT:-$(mktemp -d -t pg_plan_alternatives_examples.XXXXXX)}
mkdir -p "$OUT"

for tool in pg_plan_alternatives visualize_plan_graph; do
    command -v "$tool" > /dev/null || { echo "$tool not found in PATH" >&2; exit 1; }
done

PSQL=("$PG_DIR/bin/psql" -X -q -v ON_ERROR_STOP=1 -d "$DB_URL")

# The tracer runs as root, so keep PATH (e.g., the venv of the tool)
TRACER=(sudo env "PATH=$PATH" pg_plan_alternatives -x "$POSTGRES" -n "$NODETAGS" -v)

# Matches the tracer processes, but not a command line that contains this
# pattern (e.g., the pkill below)
TRACER_PATTERN="[p]g_plan_alternatives -x $POSTGRES"

# The tracers run in the background, where SIGINT is ignored, so they are
# stopped by SIGTERM (every event is flushed, so nothing is lost).
stop_tracers() {
    sudo pkill -TERM -f "$TRACER_PATTERN" 2> /dev/null || true
    wait 2> /dev/null || true
}
trap stop_tracers EXIT

wait_attached() {  # log file
    for _ in $(seq 1 300); do
        grep -q "Tracing plan alternatives" "$1" 2> /dev/null && return 0
        if grep -qE "Traceback|Error" "$1" 2> /dev/null; then
            echo "The tracer failed, see $1:" >&2
            tail -20 "$1" >&2
            return 1
        fi
        sleep 1
    done
    echo "Timeout while waiting for the tracer, see $1" >&2
    return 1
}

wait_written() {  # output file: wait until all events are processed
    local last=-1 current
    while current=$(stat -c %s "$1"); [ "$current" != "$last" ]; do
        last=$current
        sleep 3
    done
}

if [ "$SETUP" = 1 ]; then
    echo "===> Creating the test tables"
    "${PSQL[@]}" -f "$EXAMPLES/setup.sql"
fi

# The tracer caches the DWARF offsets in the working directory. Use a
# persistent directory, since extracting them takes several minutes.
CACHE_DIR=${XDG_CACHE_HOME:-$HOME/.cache}/pg_plan_alternatives
mkdir -p "$CACHE_DIR"
cd "$CACHE_DIR"

echo "===> Loading the BPF program (the first run extracts the DWARF offsets)"
if ! "${TRACER[@]}" --dry-run > "$OUT/dry-run.log" 2>&1; then
    tail -20 "$OUT/dry-run.log" >&2
    exit 1
fi

for sql_file in "$EXAMPLES"/*.sql; do
    name=$(basename "$sql_file" .sql)
    [ "$name" = "setup" ] && continue
    sql=$(cat "$sql_file")

    echo "===> $name: $sql"
    "${TRACER[@]}" -j -o "$OUT/$name.json" > "$OUT/$name.json.log" 2>&1 &
    "${TRACER[@]}" -o "$OUT/$name.txt" > "$OUT/$name.txt.log" 2>&1 &
    wait_attached "$OUT/$name.json.log"
    wait_attached "$OUT/$name.txt.log"

    "${PSQL[@]}" -c "$sql" > /dev/null
    wait_written "$OUT/$name.json"
    wait_written "$OUT/$name.txt"
    stop_tracers

    if grep -h "events lost" "$OUT/$name".*.log; then
        echo "Events were lost, the output of $name is incomplete" >&2
        exit 1
    fi

    # After tracing, so the EXPLAIN is not part of the trace
    "${PSQL[@]}" -c "EXPLAIN (VERBOSE, ANALYZE) $sql" > "$OUT/$name.explain"

    cp "$OUT/$name.json" "$EXAMPLES/$name.json"
    if command -v dot > /dev/null; then
        visualize_plan_graph -i "$EXAMPLES/$name.json" -o "$EXAMPLES/$name.svg" \
            --db-url "$DB_URL"
    fi

    echo "     $(wc -l < "$EXAMPLES/$name.json") events"
done

echo
echo "Updated the JSON files in $EXAMPLES"
if command -v dot > /dev/null; then
    echo "Updated the SVG files in $EXAMPLES"
else
    echo "graphviz (dot) is not installed, so the SVG files were not updated. Create them with:"
    echo "  visualize_plan_graph -i examples/<name>.json -o examples/<name>.svg --db-url <url>"
fi
echo "Text traces (*.txt) and EXPLAIN outputs (*.explain) for the README: $OUT"
