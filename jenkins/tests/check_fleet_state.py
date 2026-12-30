"""Check a mock terraform test result. No AWS or Jenkins access."""

import base64
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml


def check_job_filters():
    """Keep PR discovery and prevent duplicate builds on feature branch pushes."""
    jobs = Path(__file__).resolve().parents[1] / "jenkins-jobs/prod"
    sources = {
        entry["job"]["name"]: entry["job"]["scm"][0]["github"]
        for repo in ("tvm", "tvm-tirx")
        for entry in yaml.safe_load((jobs / f"{repo}.yaml").read_text())
    }
    for source in sources.values():
        if source["repo"] == "tvm":
            pattern = re.compile(source["head-filter-regex"])
            assert all(
                pattern.fullmatch(branch)
                for branch in ("main", "PR-212190", "PR-213970", "PR-21399")
            )
            assert not any(
                pattern.fullmatch("PR-" + pr + suffix)
                for pr in ("21219", "21397", "21398")
                for suffix in ("", "-head", "-merge")
            )

    # Jenkins schedules a build if any top-level strategy matches.
    main_only = {"exact-name": {"name": "main", "case-sensitive": True}}
    for name in ("arm", "cpu", "docker", "gpu", "wasm", "tirx"):
        source = sources[f"tvm-{name}"]
        assert source["discover-pr-origin"] == "current"
        assert source["discover-pr-forks-strategy"] == "current"
        assert source["discover-pr-forks-trust"] == "nobody"
        assert source["build-strategies"] == [
            {"change-request": {"ignore-target-only-changes": True}},
            {"named-branches": [main_only]},
        ], name
    return sorted(name for name, source in sources.items() if source["repo"] == "tvm")


def main(state_file):
    """Check the rendered fleet and hand its mock state to the hook tests."""
    tvm_jobs = check_job_filters()
    state = json.loads(state_file.read_text())
    outputs = state["outputs"]
    cfg = outputs["fleet_guard"]["value"]
    clouds = yaml.safe_load(outputs["fleet_config"]["value"])["jenkins"]["clouds"]
    by_name = {row["ec2Fleet"]["name"]: row["ec2Fleet"] for row in clouds}
    assert len(clouds) == len(by_name) == 9
    assert len(cfg["groups"]) == 6
    assert len(cfg["catalog"]) == 13
    root = state["root_module"]
    check_grants(root, cfg)
    check_pools(root, cfg, by_name)
    check_sessions(cfg)
    (state_file.parent / "jenkins/fleet_guard.json").write_text(json.dumps(cfg))
    (state_file.parent / "jenkins/tvm-jobs.txt").write_text("\n".join(tvm_jobs))
    print("PASS fleet settings, worker boot, role and session boundaries")


def check_grants(root, cfg):
    """Check worker, broker and stage policies against the access boundaries."""
    resources = {r["address"]: r["values"] for r in root["resources"]}
    trust = json.loads(resources["aws_iam_role.stage"]["assume_role_policy"])
    assert len(json.dumps(trust, separators=(",", ":"))) <= 2048
    grants = {
        k: json.loads(resources["aws_iam_role_policy." + k]["policy"])
        for k in ("stage", "docs", "prepare", "broker", "autoscalers")
    }
    for name in ("prepare", "autoscalers"):
        assert grants[name]["Statement"] == [
            {"Effect": "Deny", "NotAction": "sts:GetCallerIdentity", "Resource": "*"}
        ]
    assert (
        sum(
            len(json.dumps(grants[k], separators=(",", ":"))) for k in ("stage", "docs")
        )
        <= 10240
    )
    assert all(
        t["Condition"]["ArnEquals"]["ec2:SourceInstanceARN"] for t in trust["Statement"]
    )
    assert len(trust["Statement"]) == 4
    for repo, path in (("tvm", "tvm"), ("tirx", "tvm/tvm-tirx")):
        conditions = [s["Condition"] for s in trust["Statement"]]
        docs = next(
            c["StringLike"]
            for c in conditions
            if c["StringLike"]["aws:RequestTag/TvmStage"] == repo + ".deploy"
        )
        assert docs["aws:RequestTag/TvmRun"] == path + "/main/?*"
        builds = next(
            c
            for c in conditions
            if c["StringLike"]["aws:RequestTag/TvmRun"]
            == [path + "/PR-?*/?*", path + "/main/?*"]
        )
        assert builds["StringNotLike"]["aws:RequestTag/TvmRun"] == path + "/PR-21219/*"
        stages = builds["StringLike"]["aws:RequestTag/TvmStage"]
        assert all("*" not in key and "?" not in key for key in stages)
        assert set(stages) == {
            key
            for key, row in cfg["catalog"].items()
            if (row["job"] == "tvm-tirx") == (repo == "tirx")
        }
    tvm_docs = [
        s
        for s in grants["stage"]["Statement"]
        if s["Effect"] == "Allow"
        and s["Condition"]["StringEquals"]["aws:PrincipalTag/TvmStage"] == "tvm.deploy"
    ]
    assert len(tvm_docs) == 1 and tvm_docs[0]["Action"] == "s3:GetObject"
    assert tvm_docs[0]["Resource"].endswith("/${aws:PrincipalTag/TvmRun}/docs/docs.tgz")
    assert tvm_docs[0]["Condition"]["StringLike"] == {
        "aws:PrincipalTag/TvmRun": "tvm/main/?*"
    }
    assert [
        s["Action"] for s in grants["docs"]["Statement"] if s["Effect"] == "Allow"
    ] == ["s3:ListBucket", "s3:GetObject"]
    assert grants["docs"]["Statement"][-1]["Resource"].endswith(
        "/${aws:PrincipalTag/TvmRun}/docs/docs.tgz"
    )


def check_pools(root, cfg, by_name):
    """Match Terraform groups, launch templates and startup data to Jenkins clouds."""
    seen = set()
    for module in root["child_modules"]:
        items = {r["type"]: r["values"] for r in module["resources"]}
        if "aws_autoscaling_group" not in items:
            continue
        group = items["aws_autoscaling_group"]
        name = group["name"]
        cloud = by_name[name]
        seen.add(name)
        spec = items["aws_launch_template"]
        assert group["max_size"] == cloud["maxSize"]
        if cloud["labelString"] == "ARM":
            assert set(group["suspended_processes"]) == {"Launch", "Terminate"}
            continue
        meta = spec["metadata_options"][0]
        assert (
            meta["http_tokens"] == "required"
            and meta["http_put_response_hop_limit"] == 1
        )
        assert meta["http_protocol_ipv6"] == "disabled"
        assert spec["iam_instance_profile"][0]["name"] == cfg["profile"].split("/")[-1]
        boot = base64.b64decode(spec["user_data"])
        assert len(boot) <= 16384 and b"169.254.169.254/32" in boot
        subprocess.run(["bash", "-n"], input=boot, check=True)
        if name not in cfg["groups"]:
            assert cloud["labelString"] in ("CPU-SMALL", "CPU-SMALL-SPOT")
            assert hashlib.sha256(boot).hexdigest() == (
                "9562fc573e252cca475a361d12d28a5c68e78720c00cd2b03e8bc4078e03b2af"
            )
            continue
        assert set(group["vpc_zone_identifier"]) == set(cfg["subnets"])
        assert spec["vpc_security_group_ids"] == [cfg["sg"]]
        assert hashlib.sha256(boot).hexdigest() == cfg["bootSha256"]
        assert cfg["groups"][name] == {
            "template": spec["id"],
            "label": cloud["labelString"],
        }
        launch = group["mixed_instances_policy"][0]["launch_template"][0]
        selected = launch["launch_template_specification"][0]
        assert selected["launch_template_id"] == spec["id"]
        assert selected["version"] == str(spec["latest_version"])
        assert re.fullmatch("ami-[0-9a-f]{17}", spec["image_id"])
        assert cloud["restrictUsage"] and cloud["privateIpUsed"]
        assert cloud["numExecutors"] == cloud["maxTotalUses"] == 1
        assert (
            cloud["computerConnector"]["sSHConnector"]["prefixStartSlaveCmd"]
            == "exit 73 && "
        )
        assert b"TVM-FLEET-%s" in boot and b"/run/tvm-stage" in boot
        for route in cfg["catalog"].values():
            assert (route["repository"] + "@" + route["digest"]).encode() in boot
    assert seen == set(by_name)


def check_sessions(cfg):
    """Check the session size and allowed operations for each pipeline stage."""
    for name, route in cfg["catalog"].items():
        policy = json.dumps(route["policy"], separators=(",", ":"))
        assert (
            len(policy.replace("__ROOT__", "tvm/tvm-tirx/PR-1234567890/2147483647"))
            <= 2048
        ), name
        allowed = [
            rule for rule in route["policy"]["Statement"] if rule["Effect"] == "Allow"
        ]
        actions = {
            a
            for s in allowed
            for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
        }
        assert "ecr:BatchGetImage" in actions and "ecr:PutImage" not in actions
        assert ("s3:PutObject" in actions) == bool(route["write"])
        assert ("s3:GetObject" in actions) == bool(route["read"])
        assert all(
            "__ROOT__/" in s["Resource"]
            for s in allowed
            if s["Action"] in ("s3:PutObject", "s3:GetObject")
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
