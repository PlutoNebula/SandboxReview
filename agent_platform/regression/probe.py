"""Standalone pytest probe uploaded into each sandbox."""
import json
import os
import platform
import random
import sys
from importlib.metadata import distributions
from pathlib import Path


def probe() -> int:
    import pytest

    output = Path(os.environ["EVIDENCE_DIR"])
    random.seed(int(os.environ["REGRESSION_SEED"]))
    data = {"collected": [], "collection_errors": [], "cases": {}}

    def case(nodeid):
        return data["cases"].setdefault(nodeid, {"phases": {}, "assertions": {}})

    class Evidence:
        def pytest_collection_finish(self, session):
            data["collected"] = [item.nodeid for item in session.items]

        def pytest_collectreport(self, report):
            if report.failed or report.skipped:
                data["collection_errors"].append({
                    "nodeid": report.nodeid, "outcome": report.outcome, "detail": report.longreprtext,
                })

        @pytest.fixture
        def regression_check(self, request):
            """Assert equality and record an explicit ID, actual value and expected value."""
            assertions = case(request.node.nodeid)["assertions"]

            def check(assertion_id, actual, expected):
                if not isinstance(assertion_id, str) or not assertion_id or assertion_id in assertions:
                    raise ValueError("Assertion ID must be unique and non-empty")
                values = json.loads(json.dumps({"actual": actual, "expected": expected}, allow_nan=False))
                assertions[assertion_id] = {**values, "passed": actual == expected}
                assert assertions[assertion_id]["passed"], f"Regression assertion {assertion_id!r}"

            return check

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            hook = yield
            report = hook.get_result()
            row = {"outcome": report.outcome, "duration_seconds": report.duration,
                   "expected_failure": bool(getattr(report, "wasxfail", False))}
            target = case(item.nodeid)
            if report.failed and call.excinfo is not None:
                error = call.excinfo
                row.update(error_type=f"{error.type.__module__}.{error.type.__qualname__}",
                           message=error.exconly()[:2000],
                           assertion=error.errisinstance(AssertionError) or error.errisinstance(pytest.fail.Exception))
                if row["assertion"] and report.when == "call":
                    failed_ids = [name for name, values in target["assertions"].items() if not values["passed"]]
                    frame = next((frame for frame in reversed(error.traceback)
                                  if Path(str(frame.path)).name == "test_subject.py"), None)
                    if failed_ids:
                        row["assertion_id"] = failed_ids[-1]
                    elif frame is not None:
                        row["assertion_id"] = f"test_subject.py:{frame.lineno + 1}"
            target["phases"][report.when] = row

    write_json(output / "environment.json", {
        "python": platform.python_version(), "architecture": platform.machine(),
        "packages": sorted({(package.metadata["Name"], package.version) for package in distributions()
                            if package.metadata["Name"]}),
    })
    try:
        exit_code = int(pytest.main(sys.argv[1:], plugins=[Evidence()]))
        data["pytest_exit_code"] = exit_code
    finally:
        write_json(output / "actual.json", data)
    return exit_code


def write_json(path: Path, data: dict) -> None:
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    staged.replace(path)


if __name__ == "__main__":
    sys.exit(probe())
