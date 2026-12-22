import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from wcapi import tokens
from wcapi.admin import backend

DEPLOY = Path(__file__).parent.parent / "deploy"
ONE_SHOTS = ["wcapi-fetch", "wcapi-update", "wcapi-rollback", "wcapi-apply"]


def unit(name: str) -> str:
    return (DEPLOY / f"{name}.service").read_text()


def test_services_read_settings_from_etc_wcapi():
    assert re.findall(r"^EnvironmentFile=(.*)$", unit("esi-api"), re.M) == [
        "/etc/wcapi/esi-api.env"
    ]
    assert re.findall(r"^EnvironmentFile=(.*)$", unit("wcapi-sync"), re.M) == [
        "/etc/wcapi/esi-api.env",
        "/etc/wcapi/wcapi-sync.env",
    ]
    assert tokens.DEFAULT_ENV_FILE == Path("/etc/wcapi/esi-api.env")


@pytest.mark.parametrize("name", ONE_SHOTS)
def test_one_shots_have_a_timeout_and_take_no_parameters(name: str):
    text = unit(name)
    assert "Type=oneshot" in text and re.search(r"^TimeoutStartSec=\d+$", text, re.M)
    assert "%" not in text and "@" not in name
    assert "[Install]" not in text  # never enabled; only started on request


def test_only_apply_runs_as_root_and_only_systemd_starts_it():
    for name in ["wcapi-fetch", "wcapi-update", "wcapi-rollback"]:
        assert "User=api" in unit(name)
    assert "User=" not in unit("wcapi-apply")
    for name in ["wcapi-update", "wcapi-rollback"]:
        assert "OnSuccess=wcapi-apply.service" in unit(name)
    assert "wcapi-apply" not in (DEPLOY / "48-wcapi-admin.rules").read_text()


def test_api_unit_keeps_the_jobs_last_result_loaded():
    # systemd unloads a finished one-shot that no loaded unit references, and with it the
    # result and end time the Update screen reads. The always-loaded API unit references the
    # two jobs (and, through their OnSuccess=, wcapi-apply), so their last result stays.
    orders = re.findall(r"^Before=(.*)$", unit("esi-api"), re.M)
    assert [o.split() for o in orders] == [["wcapi-update.service", "wcapi-rollback.service"]]
    assert "wcapi-apply" not in unit("esi-api")  # apply restarts the API: no ordering on it
    assert "WantedBy=multi-user.target" in unit("esi-api")  # enabled, so never unloaded


def test_put_back_queues_behind_a_running_update():
    orders = re.findall(r"^After=(.*)$", unit("wcapi-rollback"), re.M)
    assert [o.split() for o in orders] == [["wcapi-update.service", "wcapi-apply.service"]]
    assert "wcapi-rollback" not in unit("wcapi-update")  # no ordering cycle


def test_apply_uses_fixed_commands_only():
    commands = re.findall(r"^ExecStart=(\S+)", unit("wcapi-apply"), re.M)
    assert commands == ["/usr/bin/find", "/usr/bin/systemctl", "/usr/bin/systemctl"]
    assert " -type f " in unit("wcapi-apply")
    assert "/bin/sh" not in unit("wcapi-apply") and "bash" not in unit("wcapi-apply")


def test_update_never_discards_local_changes():
    text = unit("wcapi-update") + unit("wcapi-rollback")
    assert "--hard" not in text and "clean" not in text and "--ff-only" in text


def test_polkit_rule_names_exactly_the_units_the_tool_uses():
    rule = (DEPLOY / "48-wcapi-admin.rules").read_text()
    assert set(re.findall(r'"([\w-]+\.service)"', rule)) == {
        backend.API_UNIT,
        backend.SYNC_UNIT,
        backend.FETCH_UNIT,
        backend.UPDATE_UNIT,
        backend.ROLLBACK_UNIT,
    }
    assert set(re.findall(r'verb === "(\w+)"', rule)) == {"start", "restart"}
    assert 'subject.isInGroup("wcapi-admin")' in rule
    assert "polkit.Result.NO" not in rule.replace("NOT_HANDLED", "")


def test_caddy_passes_the_real_client_address():
    """The API trusts X-Forwarded-For from Caddy. If Caddy appended to the header instead of
    replacing it, the API would log Cloudflare's address."""
    text = (DEPLOY / "Caddyfile").read_text()
    assert re.search(r"^\s*client_ip_headers CF-Connecting-IP$", text, re.M)
    assert re.search(r"^\s*header_up X-Forwarded-For \{client_ip\}$", text, re.M)


def test_rate_limit_covers_every_path_of_the_api_host():
    host = re.search(r"^(\S+) \{$", (DEPLOY / "Caddyfile").read_text(), re.M)
    [rule] = json.loads((DEPLOY / "cloudflare-rate-limit.json").read_text())["rules"]
    assert host and rule["expression"] == f'(http.host eq "{host[1]}")'


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd-analyze")
def test_units_pass_systemd_analyze_verify():
    done = subprocess.run([str(DEPLOY / "verify-units.sh")], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd-analyze")
def test_verify_units_fails_on_a_broken_unit(tmp_path: Path):
    for path in DEPLOY.glob("*.service"):
        shutil.copy(path, tmp_path / path.name)
    broken = tmp_path / "wcapi-fetch.service"
    broken.write_text(broken.read_text().replace("ProtectSystem=strict", "ProtectSystem=stict"))
    done = subprocess.run(
        [str(DEPLOY / "verify-units.sh"), str(tmp_path)], capture_output=True, text=True
    )
    assert done.returncode != 0 and "stict" in done.stderr
