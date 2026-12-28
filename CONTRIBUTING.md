# Contributing

## Development Setup

To work on the tools, clone the repository and install the package in editable mode together with the development dependencies (`pytest` and `ruff`). The BPF Python package of BCC is not available via `pip`, so it is copied from the Linux distribution into the virtual environment (on Debian and Ubuntu: `apt install python3-bpfcc`):

```shell
git clone https://github.com/jnidzwetzki/pg_plan_alternatives
cd pg_plan_alternatives
python3 -m venv .venv
source .venv/bin/activate

# Copy the distribution Python BCC packages into this environment
cp -av /usr/lib/python3/dist-packages/bcc* $(python -c "import sysconfig; print(sysconfig.get_path('platlib'))")

pip install -e . -r requirements_dev.txt
```

## Tests and Linters

The tests, the linter, and the formatters can be executed as follows:

```shell
pytest
ruff check src tests
ruff format src tests
clang-format -i src/pg_plan_alternatives/bpf/*.c
```

Some tests compile small C programs to test the reading of the DWARF debug information. They need `gcc`; the tests with `dwz` and with arm64 binaries (`gcc-aarch64-linux-gnu`) are skipped if these tools are not installed. The download of debug information with debuginfod is tested with a local server and needs `libdebuginfod`.

The integration tests (see `.github/workflows/integration_tests.yml`) trace a query with debug builds, optimized builds, and the packages of [apt.postgresql.org](https://wiki.postgresql.org/wiki/Apt) using `.github/scripts/trace_query.sh`.

## Regenerating the Examples

The traces and graphs in `examples/` can be regenerated with `scripts/regenerate_examples.sh` (e.g., after changing the tracer or for a new PostgreSQL version). The script traces each query in `examples/*.sql`, stores the JSON traces and SVG graphs in `examples/`, and writes the text traces and the `EXPLAIN` outputs shown in the README to an output directory. With `--setup`, the test tables are created first (`examples/setup.sql`).

```shell
scripts/regenerate_examples.sh -p /usr/lib/postgresql/18 -c postgresql://user@localhost/db --setup
```
