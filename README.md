<p align="center">
  <img src="https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/main/docs/pg_plan_alternatives.png" alt="pg_plan_alternatives logo" width="300">
</p>

# pg_plan_alternatives: A PostgreSQL Plan Alternatives Tracer
[![Basic Integration Tests](https://github.com/jnidzwetzki/pg_plan_alternatives/actions/workflows/integration_tests.yml/badge.svg)](https://github.com/jnidzwetzki/pg_plan_alternatives/actions/workflows/integration_tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI](https://img.shields.io/pypi/v/pg_plan_alternatives?color=green)](https://pypi.org/project/pg_plan_alternatives/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/pg-plan-alternatives)](https://pypi.org/project/pg_plan_alternatives/)
[![Release date](https://img.shields.io/github/release-date/jnidzwetzki/pg_plan_alternatives)](https://github.com/jnidzwetzki/pg_plan_alternatives/)
[![GitHub Repo stars](https://img.shields.io/github/stars/jnidzwetzki/pg_plan_alternatives?style=social)](https://github.com/jnidzwetzki/pg_plan_alternatives/)

An eBPF-based tool designed to show **all query plans** that are considered by PostgreSQL during query planning, not just the final chosen plan as shown in `EXPLAIN` output. 

## 🎯 Overview

PostgreSQL uses a cost-based optimizer to determine the most efficient way to execute a query. When PostgreSQL plans a query, it considers many different execution paths and chooses the one with the lowest estimated cost. The standard `EXPLAIN` command only shows the final chosen plan. `pg_plan_alternatives` reveals all the alternative plans that were considered, along with their costs, giving you a complete picture of the optimizer's reasoning.

Key features:
- **`pg_plan_alternatives`**: eBPF-based tracer that captures all query plans considered during planning
- **`visualize_plan_graph`**: Creates interactive graph visualizations from trace output
- Supports PostgreSQL 17, 18, and 19
- Resolves planner struct offsets and enums (e.g., `JoinType` and `NodeTag`) automatically from the DWARF debug information of PostgreSQL
- Works with debug builds and (experimental) with production builds, such as the packages of the Linux distributions with their debug symbols
- JSON output format for easy processing
- Shows cost estimates (startup and total) for each alternative
- Highlights which plan was ultimately chosen

**Note:** This tool relies on [eBPF](https://ebpf.io/) (_Extended Berkeley Packet Filter_) technology and requires root privileges to run. The DWARF debug information of PostgreSQL must be available, either in the binary (a build with `-g`), as a separate debug symbols package (e.g., `postgresql-17-dbgsym`), or on a [debuginfod](https://sourceware.org/elfutils/Debuginfod.html) server, see [PostgreSQL Build](#postgresql-build).

> [!IMPORTANT]
> Early prototype implementation not intended for production use (see limitations below)

## ⚡ Quickstart

1. Install the tool:

```bash
pip install pg_plan_alternatives
```

2. Identify your PostgreSQL server binary (e.g., `/usr/lib/postgresql/17/bin/postgres`) and make sure its debug information is available (e.g., `sudo apt install postgresql-17-dbgsym` for the packages of [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt), see [PostgreSQL Build](#postgresql-build))

3. Start tracing (requires root privileges):

```bash
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p <PID>
```

4. Run your queries in PostgreSQL

5. View the trace output showing all considered plans

## 📊 Usage Examples

### Basic Tracing

```bash
# Trace all PostgreSQL processes using the binary
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres

# Trace a specific PostgreSQL backend process
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p 1234

# Trace multiple processes
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p 1234 -p 5678

# Output in JSON format
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p 1234 -j

# Save output to file
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p 1234 -j -o plans.json

# Verbose mode
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres -p 1234 -v

# Use a larger buffer for the events (in MiB, default: 32)
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres --buffer-size 128

# Download the debug symbols (only for Debian's own packages, see Debuginfod)
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres --debuginfod-urls https://debuginfod.debian.net
```


### Creating Visualizations

```bash
# Create a PNG graph from trace output
visualize_plan_graph -i plans.json -o plans.png

# Create an interactive HTML visualization
visualize_plan_graph -i plans.json -o plans.html

# Create an SVG graph
visualize_plan_graph -i plans.json -o plans.svg

# Create separate graphs for each PID
visualize_plan_graph -i plans.json -o plans.png --group-by-pid

# Resolve table OIDs by connecting to the database
visualize_plan_graph -i plans.json -o plans.png --db-url postgres://user:pass@host/db
```

## 📄 Example Usage

### Preparing the Environment

To see the tool in action, you can set up a simple PostgreSQL environment with some test data (see also `examples/setup.sql`):

```sql
CREATE TABLE test1(id INTEGER PRIMARY KEY);
CREATE TABLE test2(id INTEGER PRIMARY KEY);

INSERT INTO test1 SELECT generate_series(1, 1000);
INSERT INTO test2 SELECT generate_series(1, 1000);

ANALYZE;
```

### SELECT

The following examples were recorded with the PostgreSQL 18 package of [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt) for Debian 12 and its debug symbols (`postgresql-18-dbgsym`), i.e., a production build.

In the first example, we will run a simple `SELECT` query and trace the planning process to see all the alternatives considered by the optimizer. To capture the planning of this query, we can run the following command:

```
$ sudo pg_plan_alternatives -x /usr/lib/postgresql/18/bin/postgres
```

In another terminal, we execute the query:

```sql
SELECT * FROM test1;
```

The output from `pg_plan_alternatives` will show all the paths that were considered for this query, including sequential scans, index scans, and bitmap heap scans, along with their estimated costs. The chosen plan will be highlighted in the output with a `[CHOSEN]` tag.

```
================================================================================
PostgreSQL Plan Alternatives Tracer
Binary: /usr/lib/postgresql/18/bin/postgres
Tracing all PostgreSQL processes
================================================================================
[12:34:20.349] [PID 96513] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:20.350] [PID 96513] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:20.350] [PID 96513] ADD_PATH: T_BitmapHeapScan [T_BitmapHeapPath] (startup=25.52, total=40.52, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:20.350] [PID 96513] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_oid=16474)
[12:34:20.350] [PID 96513] CREATE_PLAN: T_SeqScan [T_Path] (startup=0.00, total=15.00) [CHOSEN]
```

When we run `EXPLAIN (VERBOSE, ANALYZE)` on the same query, we can see that the chosen plan was a sequential scan, which matches the output from our tracer. Also the costs and estimated rows align with what was reported in the trace output.

```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT * FROM test1;
                                                   QUERY PLAN
----------------------------------------------------------------------------------------------------------------
 Seq Scan on public.test1  (cost=0.00..15.00 rows=1000 width=4) (actual time=0.082..0.468 rows=1000.00 loops=1)
   Output: id
   Buffers: shared hit=5
 Planning:
   Buffers: shared hit=55
 Planning Time: 2.115 ms
 Execution Time: 0.982 ms
(7 rows)
```

To visualize the alternatives, we can save the trace output to a JSON file and then create an SVG graph:

```
$ sudo pg_plan_alternatives -x /usr/lib/postgresql/18/bin/postgres -j -o examples/select.json
```

From this JSON file, we can generate a graph visualization. The `--db-url` option allows the tool to connect to the database and resolve OIDs to human-readable table names, which makes the graph easier to understand.

```
$ visualize_plan_graph -i examples/select.json -o examples/select.svg --db-url psql://localhost/jan2 -v 
```

![Select plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/select.svg)

### SELECT with a simple WHERE clause

In the next example, we will run a `SELECT` query with a `WHERE` clause that filters for a specific ID. 

```
SELECT * FROM test1 WHERE id = 5;
```

The trace output shows the following alternatives being considered by the optimizer:

```
[12:34:39.536] [PID 96578] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=17.50, rows=1, parent_rti=1, parent_oid=16474)
[12:34:39.538] [PID 96578] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=1, parent_oid=16474)
[12:34:39.538] [PID 96578] ADD_PATH: T_BitmapHeapScan [T_BitmapHeapPath] (startup=4.28, total=8.30, rows=1, parent_rti=1, parent_oid=16474)
[12:34:39.538] [PID 96578] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_oid=16474)
[12:34:39.538] [PID 96578] CREATE_PLAN: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29) [CHOSEN]
```

This time the optimizer has chosen the `Index Only Scan` plan, which has the lowest estimated cost. When we run `EXPLAIN (VERBOSE, ANALYZE)` on this query, we can confirm that the chosen plan matches what was reported in the trace output.

```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT * FROM test1 WHERE id = 5;
                                                           QUERY PLAN
---------------------------------------------------------------------------------------------------------------------------------
 Index Only Scan using test1_pkey on public.test1  (cost=0.28..8.29 rows=1 width=4) (actual time=0.142..0.146 rows=1.00 loops=1)
   Output: id
   Index Cond: (test1.id = 5)
   Heap Fetches: 1
   Index Searches: 1
   Buffers: shared hit=3
 Planning:
   Buffers: shared hit=61
 Planning Time: 2.209 ms
 Execution Time: 0.376 ms
(10 rows)
```

The visualization of the alternatives for this query looks like this:

![Select plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/select_where.svg)

## SELECT with ORDER BY

When an `ORDER BY` clause is added to the query, the optimizer considers additional plans that involve sorting the results. For example:

```sql
SELECT * FROM test1 ORDER BY id;
```

The tracer output shows the following alternatives being considered by the optimizer:

```
[12:34:01.152] [PID 96446] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:01.152] [PID 96446] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:01.152] [PID 96446] ADD_PATH: T_Sort [T_SortPath] (startup=64.83, total=67.33, rows=1000, outer_rti=1, outer_oid=16474)
[12:34:01.152] [PID 96446] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:34:01.152] [PID 96446] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_oid=16474)
[12:34:01.152] [PID 96446] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_oid=16474)
[12:34:01.152] [PID 96446] CREATE_PLAN: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27) [CHOSEN]
```

This indicates that regular sequential scans, index only scans, and sorting plans are all considered by the optimizer.

```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT * FROM test1 ORDER BY id;
                                                               QUERY PLAN
----------------------------------------------------------------------------------------------------------------------------------------
 Index Only Scan using test1_pkey on public.test1  (cost=0.28..43.27 rows=1000 width=4) (actual time=0.306..1.364 rows=1000.00 loops=1)
   Output: id
   Heap Fetches: 1000
   Index Searches: 1
   Buffers: shared hit=9
 Planning:
   Buffers: shared hit=64
 Planning Time: 2.292 ms
 Execution Time: 1.685 ms
(9 rows)
```

![Select plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/select_order.svg)

In the final plan, the optimizer chose an `Index Only Scan` and delivered the tuples in the correct order, with an estimated cost of `43.27`. The visualization of the alternatives shows that using a sequential scan with a sort would have a much higher estimated cost of `67.33`.

### SELECT with an aggregate function and GROUP BY

When an aggregate function is added to the query, the optimizer considers additional plans that involve aggregation. For example:

```sql
SELECT COUNT(*) FROM test1 GROUP BY id;
```

The tracer output shows the following alternatives being considered by the optimizer:

```
[12:33:42.064] [PID 96377] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_Agg [T_AggPath] (startup=64.83, total=82.33, rows=1000)
[12:33:42.066] [PID 96377] ADD_PATH: T_Sort [T_SortPath] (startup=64.83, total=67.33, rows=1000, outer_rti=1, outer_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_Agg [T_AggPath] (startup=0.28, total=58.27, rows=1000, outer_rti=1, outer_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_Agg [T_AggPath] (startup=20.00, total=30.00, rows=1000, outer_rti=1, outer_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_Agg [T_AggPath] (startup=20.00, total=30.00, rows=1000, outer_rti=1, outer_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_Agg [T_AggPath] (startup=0.28, total=58.27, rows=1000, outer_rti=1, outer_oid=16474)
[12:33:42.066] [PID 96377] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:42.066] [PID 96377] CREATE_PLAN: T_Agg [T_AggPath] (startup=20.00, total=30.00) [CHOSEN]
[12:33:42.066] [PID 96377] CREATE_PLAN: T_SeqScan [T_Path] (startup=0.00, total=15.00) [CHOSEN]
```

The query plan in PostgreSQL for this query looks like this:

```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT COUNT(*) FROM test1 GROUP BY id;
                                                      QUERY PLAN
----------------------------------------------------------------------------------------------------------------------
 HashAggregate  (cost=20.00..30.00 rows=1000 width=12) (actual time=0.972..1.242 rows=1000.00 loops=1)
   Output: count(*), id
   Group Key: test1.id
   Batches: 1  Memory Usage: 121kB
   Buffers: shared hit=5
   ->  Seq Scan on public.test1  (cost=0.00..15.00 rows=1000 width=4) (actual time=0.058..0.263 rows=1000.00 loops=1)
         Output: id
         Buffers: shared hit=5
 Planning:
   Buffers: shared hit=70
 Planning Time: 1.077 ms
 Execution Time: 1.755 ms
(12 rows)
```

And the tracer shows a few alternatives for the aggregation, like performing sorting or using an index scan instead of a sequential scan. 

![Select with aggregate plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/select_group.svg)

### JOIN

To give a more complex example, we can run a `JOIN` query that combines data from both `test1` and `test2`:

```sql
SELECT * FROM test1 LEFT JOIN test2 ON (test1.id = test2.id);
```

Now far more alternatives are considered by the optimizer, including different join strategies (merge join, hash join, nested loop) and different scan methods for each table. Wrapper paths such as `T_Material` (a materialized inner side for a nested loop) are shown together with the path they wrap (`outer_rti`/`outer_oid`).

```
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=0.33, rows=1, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_BitmapHeapScan [T_BitmapHeapPath] (startup=0.30, total=4.32, rows=1, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_MergeJoin [T_MergePath] (startup=129.66, total=149.66, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.00, total=27487.55, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.00, total=15017.53, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_Material [T_MaterialPath] (startup=0.00, total=20.00, rows=1000, parent_rti=2, parent_oid=16480, outer_rti=2, outer_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.28, total=27515.83, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.28, total=15045.80, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_Material [T_MaterialPath] (startup=0.00, total=20.00, rows=1000, parent_rti=2, parent_oid=16480, outer_rti=2, outer_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_MergeJoin [T_MergePath] (startup=65.10, total=125.60, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_MergeJoin [T_MergePath] (startup=0.55, total=101.55, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=43.27, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_HashJoin [T_HashPath] (startup=27.50, total=45.14, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_HashJoin [T_HashPath] (startup=27.50, total=45.14, rows=1000, join=JOIN_RIGHT, outer_rti=2, outer_oid=16480, inner_rti=1, inner_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_HashJoin [T_HashPath] (startup=27.50, total=45.14, rows=1000, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=1, parent_oid=16474)
[12:33:03.817] [PID 96241] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=15.00, rows=1000, parent_rti=2, parent_oid=16480)
[12:33:03.817] [PID 96241] CREATE_PLAN: T_HashJoin [T_HashPath] (startup=27.50, total=45.14) [CHOSEN]
[12:33:03.817] [PID 96241] CREATE_PLAN: T_SeqScan [T_Path] (startup=0.00, total=15.00) [CHOSEN]
[12:33:03.817] [PID 96241] CREATE_PLAN: T_SeqScan [T_Path] (startup=0.00, total=15.00) [CHOSEN]
```

According to the trace output, the optimizer has chosen a `Hash Join` strategy for the join operation, and sequential scans for both tables. When we run `EXPLAIN (VERBOSE, ANALYZE)` on this query, we can confirm that the chosen plan matches what was reported in the trace output.

```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT * FROM test1 LEFT JOIN test2 ON (test1.id = test2.id);
                                                         QUERY PLAN
----------------------------------------------------------------------------------------------------------------------------
 Hash Left Join  (cost=27.50..45.14 rows=1000 width=8) (actual time=1.078..1.893 rows=1000.00 loops=1)
   Output: test1.id, test2.id
   Inner Unique: true
   Hash Cond: (test1.id = test2.id)
   Buffers: shared hit=10
   ->  Seq Scan on public.test1  (cost=0.00..15.00 rows=1000 width=4) (actual time=0.053..0.279 rows=1000.00 loops=1)
         Output: test1.id
         Buffers: shared hit=5
   ->  Hash  (cost=15.00..15.00 rows=1000 width=4) (actual time=0.905..0.906 rows=1000.00 loops=1)
         Output: test2.id
         Buckets: 1024  Batches: 1  Memory Usage: 44kB
         Buffers: shared hit=5
         ->  Seq Scan on public.test2  (cost=0.00..15.00 rows=1000 width=4) (actual time=0.031..0.276 rows=1000.00 loops=1)
               Output: test2.id
               Buffers: shared hit=5
 Planning:
   Buffers: shared hit=190
 Planning Time: 3.765 ms
 Execution Time: 2.224 ms
(19 rows)
```

The visualization of the alternatives for this query looks like this:

![Select plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/join.svg)


### JOIN with a WHERE clause

As the last example, we run a `JOIN` query with a `WHERE` clause that filters for a specific ID in the first table:

```sql
SELECT * FROM test1 LEFT JOIN test2 ON (test1.id = test2.id) WHERE test1.id=123;
```

The trace output shows that the optimizer has just a few join strategies to consider. 

```
[12:33:22.897] [PID 96310] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=17.50, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.897] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.897] [PID 96310] ADD_PATH: T_BitmapHeapScan [T_BitmapHeapPath] (startup=4.28, total=8.30, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.897] [PID 96310] ADD_PATH: T_SeqScan [T_Path] (startup=0.00, total=17.50, rows=1, parent_rti=2, parent_oid=16480)
[12:33:22.897] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=2, parent_oid=16480)
[12:33:22.897] [PID 96310] ADD_PATH: T_BitmapHeapScan [T_BitmapHeapPath] (startup=4.28, total=8.30, rows=1, parent_rti=2, parent_oid=16480)
[12:33:22.897] [PID 96310] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.55, total=16.60, rows=1, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:22.898] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.898] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=2, parent_oid=16480)
[12:33:22.898] [PID 96310] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.55, total=16.60, rows=1, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:22.898] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.898] [PID 96310] ADD_PATH: T_Material [T_MaterialPath] (startup=0.28, total=8.30, rows=1, parent_rti=2, parent_oid=16480, outer_rti=2, outer_oid=16480)
[12:33:22.898] [PID 96310] ADD_PATH: T_NestLoop [T_NestPath] (startup=0.55, total=16.60, rows=1, join=JOIN_LEFT, outer_rti=1, outer_oid=16474, inner_rti=2, inner_oid=16480)
[12:33:22.898] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=1, parent_oid=16474)
[12:33:22.898] [PID 96310] ADD_PATH: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29, rows=1, parent_rti=2, parent_oid=16480)
[12:33:22.898] [PID 96310] CREATE_PLAN: T_NestLoop [T_NestPath] (startup=0.55, total=16.60) [CHOSEN]
[12:33:22.898] [PID 96310] CREATE_PLAN: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29) [CHOSEN]
[12:33:22.898] [PID 96310] CREATE_PLAN: T_IndexOnlyScan [T_IndexPath] (startup=0.28, total=8.29) [CHOSEN]
```

This time, the optimizer has chosen a `Nested Loop Join` strategy for the join operation, and index scans for both tables. When we run `EXPLAIN (VERBOSE, ANALYZE)` on this query, we can confirm that the chosen plan matches what was reported in the trace output.


```
jan2=# EXPLAIN (VERBOSE, ANALYZE) SELECT * FROM test1 LEFT JOIN test2 ON (test1.id = test2.id) WHERE test1.id=123;
                                                              QUERY PLAN
---------------------------------------------------------------------------------------------------------------------------------------
 Nested Loop Left Join  (cost=0.55..16.60 rows=1 width=8) (actual time=0.208..0.211 rows=1.00 loops=1)
   Output: test1.id, test2.id
   Inner Unique: true
   Buffers: shared hit=6
   ->  Index Only Scan using test1_pkey on public.test1  (cost=0.28..8.29 rows=1 width=4) (actual time=0.114..0.115 rows=1.00 loops=1)
         Output: test1.id
         Index Cond: (test1.id = 123)
         Heap Fetches: 1
         Index Searches: 1
         Buffers: shared hit=3
   ->  Index Only Scan using test2_pkey on public.test2  (cost=0.28..8.29 rows=1 width=4) (actual time=0.090..0.090 rows=1.00 loops=1)
         Output: test2.id
         Index Cond: (test2.id = 123)
         Heap Fetches: 1
         Index Searches: 1
         Buffers: shared hit=3
 Planning:
   Buffers: shared hit=162
 Planning Time: 2.018 ms
 Execution Time: 0.378 ms
(20 rows)
```

The visualization of the alternatives for this query looks like this:

![Select plan alternatives](https://raw.githubusercontent.com/jnidzwetzki/pg_plan_alternatives/refs/heads/main/examples/join_where.svg)

## 🎨 Visualization

The `visualize_plan_graph` tool creates visual representations of the query plans:

- **Green nodes**: Plans that were chosen for execution
- **Blue nodes**: Alternative plans that were considered but not selected
- **Node labels**: Show path type, costs, and estimated rows
- **Blue edges**: Outer input of a join, or the input (subpath) of a single-child path such as `T_Sort`, `T_Agg`, `T_Material`, `T_Gather`, or `T_Limit`
- **Orange edges**: Inner input of a join
- **Black edges**: Progression between paths of the same relation
- **Dashed clusters**: Paths grouped by base relation or join
- **Statistics**: Summary showing total plans considered, cheapest and most expensive plans


## 🔧 How It Works

The tool uses eBPF (Extended Berkeley Packet Filter) to instrument the `add_path()` function in PostgreSQL's query planner. This function is called every time the optimizer considers a new execution path. By capturing these calls, we can see all the alternatives that were evaluated.

The tool also instruments the `create_plan()` function to identify which path was ultimately chosen for execution.

Key instrumented functions:
- **`add_path()`**: Called when a new query plan alternative is considered
- **`create_plan()`**: Called when the chosen plan is converted to an execution plan
- **`set_rel_pathlist()`**: Called for each base relation; used to map `RelOptInfo` pointers to relation OIDs

The functions are probed on their symbols and, if the debug information lists further copies (e.g., inlined copies in optimized builds), at these copies as well (see [Production Builds](#production-builds-experimental)).

### Path Detection Algorithm

The main challenge of this tool is reconstructing path relationships (for example, determining which paths are children of a join path) from `add_path()` and `create_plan()` events.

The implementation uses pointer-based tracking plus timestamp/type disambiguation (since pointers can be reused by PostgreSQL across different paths):

1. **Capture path identity in BPF (`add_path`)**
      - For each event, runtime identities are emitted:
        - `path_ptr`: pointer of the current `Path`
        - `parent_rel_ptr`: pointer of `Path.parent` (`RelOptInfo*`)
        - `outer_path_ptr` / `inner_path_ptr`: child path pointers; for join paths the outer/inner input, for single-child paths (e.g., `SortPath`, `AggPath`, `MaterialPath`, `GatherPath`, `LimitPath`) the `subpath` in `outer_path_ptr`
        - `outer_path_type` / `inner_path_type`: expected child `pathtype` values for disambiguation
      - Child pointers are decoded based on the concrete path struct (`Path.type`, e.g., `T_MaterialPath`) and not on the plan node type (`Path.pathtype`), since different structs share the same plan node type (e.g., `ProjectionPath`, `GroupResultPath`, and `MinMaxAggPath` all produce a `T_Result`). The `subpath` offsets are read from DWARF and passed to the BPF program in a map.
      - Relation metadata is also emitted (`parent_rti`, relation OIDs, join type, inner/outer RTIs). The `JoinType` values are read from DWARF, since they differ between PostgreSQL versions.

2. **Emit immediate children**
      - After emitting the main `ADD_PATH` event, the tracer emits snapshots of the immediate children (outer/inner or subpath) as additional `ADD_PATH` events.
      - This ensures wrapper nodes such as `T_Material` appear in the trace, even when PostgreSQL does not emit a standalone `add_path()` call for that wrapper at that moment.
      - Only one level is emitted: the child of a child snapshot does not get its own event.

3. **Record the selected plan (`create_plan`)**
      - `CREATE_PLAN` events carry the same pointer fields.
      - A bounded DFS in BPF walks the selected path tree through join inputs and single-child paths (up to 32 nodes, see limitations).

4. **Build user-space candidate sets**
      - The visualizer indexes candidates by `(pid, path_ptr)` and stores `(timestamp, node_id, path_type)`.
      - Event deduplication includes pointer/type information to avoid collapsing distinct alternatives that have similar costs.

5. **Resolve child edges with pointer + type + time**
      - Join and subpath edges are resolved from `outer_path_ptr` / `inner_path_ptr`.
      - If a pointer maps to multiple candidates (pointer reuse), resolution is:
        1) filter by expected child type (`outer_path_type_name` / `inner_path_type_name`) when available,
        2) choose the closest timestamp candidate,
        3) allow a small forward window for child snapshots emitted just after the parent join event.

6. **Render base access paths separately from wrappers**
      - Base relation access paths (scan variants) are grouped inside RTI relation clusters.
      - Non-base wrappers (for example `T_Material`) are rendered outside those relation clusters.
      - Edge styling:
        - dashed gray `alt` edges for scan-to-scan alternatives,
        - plain black progression edges when a transition involves a non-base wrapper,
        - blue edges for join outer inputs and subpaths, orange edges for join inner inputs.

## ⚠️ Known Limitations
- Only some node types are currently supported. Paths with multiple children besides joins (e.g., `T_Append`, `T_MergeAppend`) are not linked to their children.
- Requires the DWARF debug information of PostgreSQL, provided by a build with `-g`, the debug symbols package, or a debuginfod server (see [PostgreSQL Build](#postgresql-build)).
- The support for production builds is experimental (see [Production Builds](#production-builds-experimental)).
- Partial (parallel) path alternatives are not captured, since the `add_partial_path()` function is not instrumented. A chosen parallel plan is still shown completely, including the paths below `T_Gather`.
- The chosen plan tree is followed for up to 32 nodes, a limit imposed by the number of eBPF tail calls. Larger trees are truncated; in verbose mode (`-v`), a warning is printed when the tracer is stopped.
- Path pointers are reused by PostgreSQL (e.g., after a rejected path is freed), so edges are resolved heuristically (see the path detection algorithm above).

## 📋 Requirements

- Linux with eBPF support (kernel 5.8+)
- Python 3.11+
- Root privileges (required for eBPF)
- PostgreSQL 17, 18, or 19 with debug information (a build with `-g`, a debug symbols package such as `postgresql-17-dbgsym`, or a debuginfod server)
- BCC (BPF Compiler Collection)
- graphviz (for visualization)
- psycopg2 (required for OID resolution)
- libdebuginfod (optional, to download debug symbols)

### Installing Dependencies

#### Ubuntu/Debian

```bash
# Install BCC
sudo apt-get install bpfcc-tools python3-bpfcc

# Install graphviz
sudo apt-get install graphviz

# Optional: install the debuginfod client library to download debug symbols
# (libdebuginfod1 on Debian 12 and Ubuntu 22.04)
sudo apt-get install libdebuginfod1t64

# Install the tool
pip install pg_plan_alternatives
```

#### Virtual Environment

The tool can be installed system-wide or in a dedicated [virtual environment](https://docs.python.org/3/library/venv.html). The BPF Python package of BCC is not available via `pip`, so it has to be copied from the Linux distribution into the virtual environment:

```shell
cd <installation directory>
python3 -m venv .venv
source .venv/bin/activate

# Copy the distribution Python BCC packages into this environment
cp -av /usr/lib/python3/dist-packages/bcc* $(python -c "import sysconfig; print(sysconfig.get_path('platlib'))")

pip install pg_plan_alternatives
```

To install the latest development snapshot, use `pip install git+https://github.com/jnidzwetzki/pg_plan_alternatives`. Want to work on the tool itself? See [CONTRIBUTING.md](https://github.com/jnidzwetzki/pg_plan_alternatives/blob/main/CONTRIBUTING.md) for the development setup.

## PostgreSQL Build
The software is tested with PostgreSQL versions 17, 18, and 19: with debug builds, optimized builds (`-O2`), and the packages of [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt) on x86_64 and arm64.

`pg_plan_alternatives` reads the layout of the planner structs (e.g. `Path`), the `JoinType` and `NodeTag` enums and the copies of the traced functions from the [DWARF](https://dwarfstd.org/) debug info. It looks in the debug info in the binary itself (if the binary was compiled with `-g`), in `/usr/lib/debug/.build-id/`, in the file referenced by the `.gnu_debuglink` section, and optionally on [debuginfod](#debuginfod) servers. Debug info compressed with `dwz` (as in the debug symbols packages for Debian and Ubuntu) is supported. The struct offsets are cached in the file `.pg_dwarf_cache` in the current directory.

To compile PostgreSQL for development, the following CFLAGS are recommended: `CFLAGS="-ggdb -Og -g3 -fno-omit-frame-pointer"`.

### Production Builds (Experimental)

> [!WARNING]
> `pg_plan_alternatives` now supports experimental optimized production builds on x86_64 and arm64 (aarch64), such as the packages of the Linux distributions. In these builds, the compiler can inline functions into their callers, and a _uprobe_ on the function symbol will not detect calls to these inlined copies. See [this](https://jnidzwetzki.github.io/2026/12/12/tracing-postgresql-production-builds-ebpf-dwarf.html) blog post for more information.

The binaries of production builds (e.g., the packages of the Linux distributions) are optimized and stripped. To trace them, install the debug symbols of PostgreSQL. For the packages of [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt), use the following command:

```shell
sudo apt install postgresql-17-dbgsym
```

#### Debuginfod

If the debug symbols are not installed, `pg_plan_alternatives` can download them from [debuginfod](https://sourceware.org/elfutils/Debuginfod.html) servers. Many distributions provide such a server for their own packages (e.g., `https://debuginfod.debian.net` for Debian):

```shell
sudo pg_plan_alternatives -x /usr/lib/postgresql/17/bin/postgres --debuginfod-urls https://debuginfod.debian.net
```

* The remote servers are contacted only when `--debuginfod-urls` or the `DEBUGINFOD_URLS` environment variable is set. Because `sudo` usually does not preserve this variable, you will need the option in most cases. Separate multiple URLs with spaces.
* The `libdebuginfod` client library is required, for example through the `libdebuginfod1t64` or `libdebuginfod1` package. It caches downloaded files, for example in `/root/.cache/debuginfod_client`. Further environment variables for its configuration are described in [debuginfod-find(1)](https://manpages.debian.org/debuginfod-find.1).
* Packages from [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt) are not available through Debian's debuginfod server. Install the corresponding `-dbgsym` package instead.

#### Limitations

Known limitations of production builds:
* If a parameter is optimized out at an inlined copy, `pg_plan_alternatives` prints a warning at startup. The calls of this copy are traced incompletely (e.g., without the relation OIDs if the `rte` of `set_rel_pathlist` is unknown).
* Each inlined copy is probed at its entry address only. If the compiler duplicates the code of an inlined copy into several paths, calls on the other paths are not traced.
* On arm64, uprobes cannot be placed on some instructions. If an inlined copy starts with such an instruction, it is not probed, and a warning is printed at startup.

## 📝 License

MIT License - see [LICENSE](LICENSE) file for details.
