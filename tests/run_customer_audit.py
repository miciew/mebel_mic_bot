"""Run the complete offline suite and save reproducible audit evidence."""
from contextlib import redirect_stdout, redirect_stderr
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class AuditResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())


if __name__ == "__main__":
    report = ROOT / "docs" / "customer_behavior_audit_output.txt"
    with report.open("w", encoding="utf-8") as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
            result = unittest.TextTestRunner(stream=stream, verbosity=2, resultclass=AuditResult).run(suite)
    summary = {
        "tests_run": result.testsRun,
        "passed": result.passed,
        "failures": [{"test": test.id(), "traceback": tb} for test, tb in result.failures],
        "errors": [{"test": test.id(), "traceback": tb} for test, tb in result.errors],
        "skipped": [(test.id(), reason) for test, reason in result.skipped],
    }
    (ROOT / "docs" / "customer_behavior_audit_results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Tests: {result.testsRun}; passed: {len(result.passed)}; "
          f"failures: {len(result.failures)}; errors: {len(result.errors)}")
    for test, tb in result.failures + result.errors:
        print(test.id(), "->", tb.strip().splitlines()[-1])
    sys.exit(0 if result.wasSuccessful() else 1)
