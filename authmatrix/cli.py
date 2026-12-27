"""CLI with stable exit codes and secret-free error messages."""
import argparse
from contextlib import contextmanager
import json
import os

from .core import ConfigError, compare, run, validate
from .json_checks import strict_json
from .deadlines import DEFAULT_REQUEST_TIMEOUT, DEFAULT_RUN_TIMEOUT
from .contracts import get_schema, SCHEMA_FILES
from .junit import junit_xml
from . import __version__


MATRIX_LIMIT = 1_000_000
# 200 cases with 500 statuses and 32 assertion results each fit with indentation.
EVIDENCE_LIMIT = 4_000_000


def load(path, limit=MATRIX_LIMIT):
    with open(path, "rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ConfigError("Input exceeds the size limit")
    return strict_json(data.decode("utf-8"))


@contextmanager
def private_output(path):
    # Reserve the final name before dispatch, including across concurrent runs.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    identity = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as out:
            yield out
    except BaseException:
        try:
            if os.path.samestat(identity, os.lstat(path)):
                os.unlink(path)
        except FileNotFoundError:
            pass
        raise


def write_report(out, report):
    out.write((json.dumps(report, indent=2) + "\n").encode("utf-8"))


def save(path, report):
    with private_output(path) as out:
        write_report(out, report)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="authmatrix")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    contract = sub.add_parser("schema", help="Print a bundled JSON Schema without network access")
    contract.add_argument("kind", choices=SCHEMA_FILES)
    lint = sub.add_parser("validate", help="Validate a matrix without network access")
    lint.add_argument("matrix")
    execute = sub.add_parser("run")
    execute.add_argument("matrix")
    execute.add_argument("--authorized", action="store_true", help="Confirm permission for this target")
    execute.add_argument("--output", required=True)
    execute.add_argument("--ca-file", help="PEM CA bundle for verified HTTPS (default: system trust)")
    execute.add_argument("--request-timeout", type=float, default=DEFAULT_REQUEST_TIMEOUT,
                         help="Wall-clock seconds per request (default: 10; maximum: 3600)")
    execute.add_argument("--run-timeout", type=float, default=DEFAULT_RUN_TIMEOUT,
                         help="Wall-clock seconds for the run (default: 120; maximum: 3600)")
    diff = sub.add_parser("compare")
    diff.add_argument("before")
    diff.add_argument("after")
    diff.add_argument("--matrix", required=True, help="Source matrix used by both runs")
    junit = sub.add_parser("junit", help="Export validated evidence as JUnit XML offline")
    junit.add_argument("evidence")
    junit.add_argument("--matrix", required=True, help="Source matrix used by this run")
    junit.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "schema":
            print(json.dumps(get_schema(args.kind), indent=2))
            return 0
        if args.command == "validate":
            validate(load(args.matrix))
            print("Matrix valid (no requests sent)")
            return 0
        if args.command == "junit":
            report = load(args.evidence, EVIDENCE_LIMIT)
            document = junit_xml(report, load(args.matrix))
            with private_output(args.output) as out:
                out.write(document)
            counts = {state: sum(c["outcome"] == state for c in report["cases"])
                      for state in ("pass", "fail", "error")}
            print(json.dumps(counts))
            return 2 if counts["error"] else 1 if counts["fail"] else 0
        if args.command == "run":
            if not args.authorized:
                raise ConfigError("Explicit --authorized confirmation is required")
            matrix = load(args.matrix)
            with private_output(args.output) as out:
                report = run(matrix, request_timeout=args.request_timeout,
                             run_timeout=args.run_timeout, ca_file=args.ca_file)
                write_report(out, report)
            counts = {state: sum(c["outcome"] == state for c in report["cases"])
                      for state in ("pass", "fail", "error")}
            print(json.dumps(counts))
            return 2 if counts["error"] else 1 if counts["fail"] else 0
        result = compare(load(args.before, EVIDENCE_LIMIT), load(args.after, EVIDENCE_LIMIT),
                         load(args.matrix))
        print(json.dumps(result))
        return 0 if result["proof_of_fix"] else 1
    except (ConfigError, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Do not echo user inputs, URL, credentials, HTTP headers or exception details.
        print("Input, target, credential or evidence error; check documentation and configuration")
        return 2
