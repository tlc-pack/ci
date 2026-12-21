"""Scan both revisions and let compare() decide which findings block the PR.

Request JSON even when checks fail. Scan errors, incomplete reports and invalid
JSON must still fail the job.
"""

import json
import subprocess
import sys
from collections import Counter


def scan(*args):
    """Keep source snippets and potentially sensitive matches out of public logs."""
    return json.loads(subprocess.check_output(args))


def checkov(root):
    """Group checks by rule, file and resource, independent of line numbers."""
    reports = scan(
        "checkov",
        "--directory",
        root,
        "--output",
        "json",
        "--quiet",
        "--skip-download",
        "--soft-fail",
    )
    if isinstance(reports, dict):
        reports = [reports]
    if not reports:
        raise ValueError("Checkov returned no reports")
    for report in reports:
        checks = report["results"]["failed_checks"]
        summary = report["summary"]
        if summary["parsing_errors"] or summary["failed"] != len(checks):
            raise ValueError(f"Incomplete Checkov scan of {root}")
        for check in checks:
            yield "Checkov", check["check_id"], check["file_path"], check["resource"]


def trivy(root):
    """Match dependencies by installed version. Never print a secret match."""
    report = scan(
        "trivy",
        "fs",
        "--config",
        "/action/lib/.automation/trivy.yaml",
        "--format",
        "json",
        "--exit-code",
        "0",
        root,
    )
    if not report.get("Results"):
        raise ValueError(f"Trivy returned no results for {root}")
    for result in report["Results"]:
        path = result["Target"]
        for issue in result.get("Misconfigurations", []):
            resource = issue.get("CauseMetadata", {}).get("Resource", "")
            yield "Trivy", issue["ID"], path, resource
        for vuln in result.get("Vulnerabilities", []):
            yield (
                "Trivy",
                vuln["VulnerabilityID"],
                path,
                vuln["PkgName"],
                vuln["InstalledVersion"],
            )
        for secret in result.get("Secrets", []):
            yield "Secret", secret["RuleID"], path


def compare(base, candidate):
    """Count duplicates separately. Secrets always block, even if inherited."""
    existing = Counter(item for item in base if item[0] != "Secret")
    current = Counter(candidate)
    new = current - existing
    for label, issues in (("Existing", current - new), ("Blocking", new)):
        print(f"{label} findings {sum(issues.values())}")
        for item, count in sorted(issues.items()):
            print(f"  {count} x {json.dumps(item)}")
    return bool(new)


if __name__ == "__main__":
    before, after = sys.argv[1:]
    failed = False
    for scanner in (checkov, trivy):
        print(f"Comparing {scanner.__name__} reports", flush=True)
        failed |= compare(scanner(before), scanner(after))
    sys.exit(int(failed))
