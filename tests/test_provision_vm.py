"""deploy/oci/provision-vm.sh stays inside Oracle's Always Free tier.

The script runs against a fake ``oci`` command that keeps a small tenancy in a JSON file and logs
every call, so these tests check what the script would create, start or refuse, without an account.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "oci" / "provision-vm.sh"
TENANCY = "ocid1.tenancy.fake"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)

FAKE_OCI = r"""
import json, os, sys

state_path = os.environ["FAKE_OCI_STATE"]
with open(state_path) as f:
    state = json.load(f)
args = [a for a in sys.argv[1:]]
if args[-2:] == ["--output", "json"]:
    args = args[:-2]
with open(os.environ["FAKE_OCI_CALLS"], "a") as f:
    f.write(" ".join(args) + "\n")


def opt(name):
    return args[args.index(name) + 1] if name in args else None


def out(obj):
    print(json.dumps(obj))


def save():
    with open(state_path, "w") as f:
        json.dump(state, f)


def find(inst_id):
    return next(i for i in state["instances"] if i["id"] == inst_id)


cmd = args[:3]
if cmd == ["iam", "compartment", "list"]:
    if state["compartments"]:  # the real CLI prints nothing for an empty list
        out({"data": state["compartments"]})
elif cmd == ["compute", "instance", "list"]:
    comp, name = opt("-c"), opt("--display-name")
    rows = [
        i for i in state["instances"]
        if i["compartment-id"] == comp and (name is None or i["display-name"] == name)
    ]
    if rows:
        out({"data": rows})
elif cmd == ["compute", "instance", "get"]:
    inst = find(opt("--instance-id"))
    if opt("--wait-for-state") == "STOPPED":
        inst["lifecycle-state"] = "STOPPED"
        save()
    out({"data": inst})
elif cmd == ["compute", "instance", "action"]:
    if state.get("start_fails"):
        print("ServiceError: Out of host capacity", file=sys.stderr)
        sys.exit(1)
    find(opt("--instance-id"))["lifecycle-state"] = "RUNNING"
    save()
    out({"data": {}})
elif cmd == ["compute", "instance", "launch"]:
    shape = opt("--shape")
    cfg = json.loads(opt("--shape-config") or "{}")
    inst = {
        "id": f"ocid1.instance.new{len(state['instances'])}",
        "compartment-id": opt("-c"),
        "display-name": opt("--display-name"),
        "shape": shape,
        "shape-config": {"ocpus": float(cfg.get("ocpus", 1))},
        "lifecycle-state": "RUNNING",
    }
    state["instances"].append(inst)
    save()
    print("Action completed. Waiting until the resource has entered state: ('RUNNING',)")
    out({"data": inst})
elif cmd == ["compute", "instance", "list-vnics"]:
    out({"data": [{"public-ip": "203.0.113.7"}]})
elif cmd == ["compute", "image", "list"]:
    out({"data": [{"id": "ocid1.image." + opt("--shape")}]})
elif cmd == ["iam", "availability-domain", "list"]:
    out({"data": [{"name": "AD-1"}]})
elif args[:3] == ["network", "vcn", "get"]:
    out({"data": {"default-route-table-id": "rt", "default-security-list-id": "sl"}})
elif args[0] == "network" and args[2] == "list":
    out({"data": [{"id": "ocid1." + args[1]}]})
elif args[0] == "network":
    out({"data": {}})
elif args[:3] == ["os", "ns", "get"]:
    out({"data": "ns"})
elif args[:3] == ["os", "bucket", "get"]:
    out({"data": {}})
elif args[0] == "iam" and args[2] == "list":
    out({"data": [{"id": "ocid1." + args[1]}]})
elif args[0] == "iam":
    out({"data": {}})
else:
    print("fake oci: unhandled " + " ".join(args), file=sys.stderr)
    sys.exit(2)
"""


def vm(
    name: str,
    shape: str = "VM.Standard.A1.Flex",
    ocpus: float = 2.0,
    state: str = "RUNNING",
    comp: str = TENANCY,
    n: int = 0,
) -> dict:
    return {
        "id": f"ocid1.instance.{name}{n}",
        "compartment-id": comp,
        "display-name": name,
        "shape": shape,
        "shape-config": {"ocpus": ocpus},
        "lifecycle-state": state,
    }


def run(tmp_path: Path, instances: list[dict], compartments=None, **extra):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    oci = bin_dir / "oci"
    oci.write_text(f"#!{sys.executable}\n{FAKE_OCI}")
    oci.chmod(0o755)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"instances": instances, "compartments": compartments or [], **extra}))
    calls = tmp_path / "calls.log"
    calls.touch()
    pub = tmp_path / "id.pub"
    pub.write_text("ssh-ed25519 AAAA test\n")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "OCI_CLI_TENANCY": TENANCY,
        "SSH_PUBKEY_FILE": str(pub),
        "FAKE_OCI_STATE": str(state_file),
        "FAKE_OCI_CALLS": str(calls),
    }
    bash = shutil.which("bash")
    assert bash is not None
    proc = subprocess.run([bash, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return proc, calls.read_text().splitlines(), json.loads(state_file.read_text())


def launches(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("compute instance launch")]


def starts(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("compute instance action")]


def writes(calls: list[str]) -> list[str]:
    """Anything that would create or change a resource."""
    verbs = (" create ", " update ", " launch ", " action ")
    return [c for c in calls if any(v in f" {c} " for v in verbs)]


def test_running_vm_is_reused(tmp_path):
    proc, calls, _ = run(tmp_path, [vm("pulse-api")])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "203.0.113.7"
    assert not launches(calls) and not starts(calls)


def test_stopped_vm_is_started_not_replaced(tmp_path):
    proc, calls, state = run(tmp_path, [vm("pulse-api", state="STOPPED")])
    assert proc.returncode == 0, proc.stderr
    assert not launches(calls)
    assert len(starts(calls)) == 1 and "--action START" in starts(calls)[0]
    assert [i["lifecycle-state"] for i in state["instances"]] == ["RUNNING"]
    assert proc.stdout.strip() == "203.0.113.7"


def test_stopping_vm_is_waited_for_then_started(tmp_path):
    proc, calls, _ = run(tmp_path, [vm("pulse-api", state="STOPPING")])
    assert proc.returncode == 0, proc.stderr
    assert any("--wait-for-state STOPPED" in c for c in calls)
    assert len(starts(calls)) == 1 and not launches(calls)


def test_failed_restart_never_launches_a_second_vm(tmp_path):
    proc, calls, state = run(tmp_path, [vm("pulse-api", state="STOPPED")], start_fails=True)
    assert proc.returncode != 0
    assert "no new VM was created" in proc.stderr
    assert not launches(calls)
    assert len(state["instances"]) == 1


def test_empty_tenancy_launches_one_free_arm_vm(tmp_path):
    proc, calls, state = run(tmp_path, [])
    assert proc.returncode == 0, proc.stderr
    assert len(launches(calls)) == 1
    assert "--shape VM.Standard.A1.Flex" in launches(calls)[0]
    assert '"ocpus":2' in launches(calls)[0]
    assert len(state["instances"]) == 1


def test_free_arm_cores_used_elsewhere_falls_back_to_micro(tmp_path):
    other = vm("other-app", comp="ocid1.compartment.sub")
    sub = [{"id": "ocid1.compartment.sub", "lifecycle-state": "ACTIVE"}]
    proc, calls, _ = run(tmp_path, [other], compartments=sub)
    assert proc.returncode == 0, proc.stderr
    assert [("A1.Flex" in c) for c in launches(calls)] == [False]
    assert "--shape VM.Standard.E2.1.Micro" in launches(calls)[0]


@pytest.mark.parametrize(
    ("instances", "message"),
    [
        ([vm("pulse-api"), vm("other-app")], "more than the 2 that Always Free covers"),
        ([vm("pulse-api", ocpus=4.0)], "more than the 2 that Always Free covers"),
        (
            [vm("pulse-api", state="STOPPED"), vm("other-app", ocpus=1.0, state="STOPPED")],
            "more than the 2 that Always Free covers",
        ),
        ([vm("pulse-api", ocpus=1.0), vm("pulse-api", ocpus=1.0, n=1)], "found 2 VMs named"),
        (
            [vm(f"m{n}", shape="VM.Standard.E2.1.Micro", ocpus=1.0, n=n) for n in range(3)],
            "VM.Standard.E2.1.Micro VMs, more than",
        ),
        (
            [
                vm("other-app"),
                vm("m", shape="VM.Standard.E2.1.Micro", ocpus=1.0),
                vm("m", shape="VM.Standard.E2.1.Micro", ocpus=1.0, n=1),
            ],
            "no Always Free VM shape is left",
        ),
    ],
)
def test_over_free_tier_fails_loudly_and_changes_nothing(tmp_path, instances, message):
    proc, calls, state = run(tmp_path, instances)
    assert proc.returncode != 0
    assert "::error::" in proc.stderr and message in proc.stderr
    assert writes(calls) == []
    assert state["instances"] == instances


def test_terminated_vms_do_not_count(tmp_path):
    gone = vm("pulse-api", ocpus=4.0, state="TERMINATED")
    proc, calls, _ = run(tmp_path, [gone, vm("pulse-api", n=1)])
    assert proc.returncode == 0, proc.stderr
    assert not launches(calls) and not starts(calls)
