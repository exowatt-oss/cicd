"""Dagger engine hosts on the Now page: config parsing, agent mapping, host metrics, today's usage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.services import engines as E


def test_parse_engine_hosts_forms() -> None:
    specs = E.parse_engine_hosts(
        "192.0.2.18, VM 154=192.0.2.19:9100;agents=dagger-ci-2-, http://192.0.2.5:9200/metrics,,192.0.2.18"
    )
    assert [(s.key, s.label, s.url, s.agents_prefix) for s in specs] == [
        ("vm153", "VM 153", "http://192.0.2.18:9100/metrics", None),
        ("vm154", "VM 154", "http://192.0.2.19:9100/metrics", "dagger-ci-2-"),
        ("vm192", "192.0.2.5", "http://192.0.2.5:9200/metrics", None),
    ]
    assert [s.label for s in E.parse_engine_hosts(["dagger-ci-154=192.0.2.20"])] == ["dagger-ci-154"]


def test_parse_engine_hosts_mac_mini_health_off() -> None:
    specs = E.parse_engine_hosts(
        "VM 153=192.0.2.18,VM 154=192.0.2.19,Mac mini=192.0.2.30:9101;agents=dagger-ci-mini-;health=0"
    )
    mini = specs[2]
    assert (mini.key, mini.label, mini.url, mini.agents_prefix, mini.vmid, mini.health) == (
        "192-0-2-30",
        "Mac mini",
        "http://192.0.2.30:9101/metrics",
        "dagger-ci-mini-",
        None,
        False,
    )
    assert [s.health for s in specs] == [True, True, False]
    assert E.agent_engine("dagger-ci-mini-1", specs) == mini.key
    assert E.agent_engine("dagger-ci-153-2", specs) == "vm153"
    assert E.agent_engine("rr-macos-1", specs) is None  # the macOS agent is not a Dagger engine's
    assert E.parse_engine_hosts("192.0.2.5;health=no")[0].health is False
    assert E.parse_engine_hosts("192.0.2.5;health=1")[0].health is True


def test_engine_specs_precedence() -> None:
    base = {"cicd_demo_mode": False, "engine_node_exporter_url": "http://192.0.2.18:9100"}
    specs, origin = E.engine_specs(SimpleNamespace(**base, engine_hosts="VM 153=192.0.2.18,VM 154=192.0.2.19"))
    assert origin == "ENGINE_HOSTS" and [s.key for s in specs] == ["vm153", "vm154"]
    specs, origin = E.engine_specs(SimpleNamespace(**base))  # no ENGINE_HOSTS attribute at all
    assert origin == "ENGINE_NODE_EXPORTER_URL" and [s.label for s in specs] == ["VM 153"]
    specs, origin = E.engine_specs(SimpleNamespace(cicd_demo_mode=False, engine_node_exporter_url="", engine_hosts=""))
    assert origin == "default" and specs[0].url == E.DEFAULT_URL


def test_agent_engine_mapping() -> None:
    two = E.parse_engine_hosts("VM 153=192.0.2.18,VM 154=192.0.2.19")
    assert E.agent_engine("dagger-ci-153-1", two) == "vm153"
    assert E.agent_engine("dagger-ci-154-2", two) == "vm154"
    assert E.agent_engine("other-agent", two) is None
    # A short number in a label is not a VM id: "dagger-ci-2" must not claim dagger-ci-153-2.
    named = E.parse_engine_hosts("dagger-ci=192.0.2.18,dagger-ci-2=192.0.2.19;agents=dagger-ci-2-")
    assert E.agent_engine("dagger-ci-153-2", named) == "vm153"
    assert E.agent_engine("dagger-ci-2-1", named) == named[1].key
    one = E.parse_engine_hosts("192.0.2.5")
    assert E.agent_engine("anything", one) == one[0].key
    # A single engine with a VM id takes agents without one, never another VM's agents.
    vm153 = E.parse_engine_hosts("192.0.2.18")
    assert E.agent_engine("woodpecker-agent-1", vm153) == "vm153"
    assert E.agent_engine("dagger-ci-154-1", vm153) is None
    assert [s.label for s in E.parse_engine_hosts("154=192.0.2.19")] == ["VM 154"]


NODE = """# HELP node_cpu_seconds_total x
node_cpu_seconds_total{cpu="0",mode="idle"} 100
node_cpu_seconds_total{cpu="0",mode="user"} 50
node_cpu_seconds_total{cpu="0",mode="iowait"} 10
node_cpu_seconds_total{cpu="1",mode="idle"} 100
node_cpu_seconds_total{cpu="1",mode="user"} 50
node_cpu_seconds_total{cpu="1",mode="iowait"} 10
node_memory_MemTotal_bytes 1000
node_memory_MemAvailable_bytes 250
node_filesystem_size_bytes{mountpoint="/"} 500
node_filesystem_avail_bytes{mountpoint="/"} 200
node_filesystem_size_bytes{mountpoint="/srv/dagger"} 300
node_filesystem_avail_bytes{mountpoint="/srv/dagger"} 100
node_load1 3.5
node_boot_time_seconds 1000
node_time_seconds 4600
node_uname_info{nodename="dagger-ci"} 1
node_systemd_unit_state{name="dagger-engine.service",state="active"} 1
node_systemd_unit_state{name="woodpecker-agent@1.service",state="active"} 1
node_systemd_unit_state{name="woodpecker-agent@2.service",state="active"} 1
node_systemd_unit_state{name="woodpecker-agent@3.service",state="failed"} 1
dagger_engine_up 1
dagger_engine_sessions 3
dagger_engine_execs 7
dagger_engine_start_time_seconds 4000
dagger_engine_dagql_cache_entries 8023
dagger_engine_memory_bytes{scope="container"} 400
dagger_engine_memory_bytes{scope="exec"} 9
dagger_engine_memory_max_bytes{scope="container"} 800
dagger_engine_oom_kills_total{scope="container"} 1
dagger_engine_oom_kills_total{scope="exec"} 5
dagger_ci_vm_oom_kills{window="24h",kind="memcg"} 1
dagger_ci_vm_oom_kills{window="7d",kind="memcg"} 2
dagger_ci_vm_oom_kills{window="24h",kind="global"} 0
dagger_ci_vm_oom_kills{window="7d",kind="global"} 1
dagger_ci_vm_last_oom_kill_timestamp_seconds 4500
"""


def test_host_sample_and_cpu_rate() -> None:
    h = E.host_sample(NODE)
    assert h["ncpu"] == 2 and h["cpu_total"] == 320 and h["cpu_idle"] == 200
    assert h["mem_total"] == 1000 and h["mem_avail"] == 250
    assert h["disk_used"] == 300 and h["disk_total"] == 500
    assert h["cache_disk_used"] == 200 and h["cache_disk_total"] == 300
    assert h["engine_active"] is True and h["agents_units"] == 2 and h["nodename"] == "dagger-ci"
    assert (h["sessions"], h["execs"], h["engine_start"], h["cache_entries"]) == (3, 7, 4000, 8023)
    assert (h["engine_mem"], h["engine_mem_max"], h["oom_kills"]) == (400, 800, 1)
    # Kernel OOM kills summed over kinds per window (survive an engine restart).
    assert (h["vm_oom_kills_24h"], h["vm_oom_kills_7d"], h["last_oom_kill"]) == (1, 3, 4500)
    assert "vm_oom_kills_7d" not in E.host_sample("dagger_engine_up 1\n")
    assert E.host_sample(NODE.replace("dagger_engine_up 1", "dagger_engine_up 0"))["engine_active"] is False
    # 100 more CPU-seconds, 25 of them idle and 5 iowait → 75% busy, 5% iowait.
    later = {"cpu_total": 420.0, "cpu_idle": 225.0, "cpu_iowait": 25.0}
    assert E.cpu_between((0.0, 320.0, 200.0, 20.0), later) == (75.0, 5.0)
    assert E.cpu_between((0.0, 420.0, 225.0, 25.0), later) is None


def test_today_usage_per_engine() -> None:
    now = datetime(2026, 10, 7, 18, 0, tzinfo=UTC)
    since = datetime(2026, 10, 7, 5, 0, tzinfo=UTC)
    s = since.timestamp()
    rows = [
        # Today, 10 min on agent 1 (VM 153) + 5 min on agent 2 (VM 154).
        {
            "created": since + timedelta(hours=1),
            "status": "success",
            "workflows": [
                {"ag": 1, "a": s + 3600, "f": s + 4200, "s": "success"},
                {"ag": 2, "a": s + 4200, "f": s + 4500, "s": "success"},
            ],
        },
        # Failed today, 2 min on agent 1.
        {
            "created": since + timedelta(hours=2),
            "status": "failure",
            "workflows": [{"ag": 1, "a": s + 7200, "f": s + 7320}],
        },
        # Started yesterday, finished 1 min into today: counts 1 min, not a pipeline of today.
        {
            "created": since - timedelta(minutes=5),
            "status": "success",
            "workflows": [{"ag": 1, "a": s - 240, "f": s + 60}],
        },
        # Yesterday entirely.
        {
            "created": since - timedelta(hours=3),
            "status": "success",
            "workflows": [{"ag": 1, "a": s - 9000, "f": s - 8000}],
        },
    ]
    total, per = E.today_usage(rows, since, now, {1: "vm153", 2: "vm154"})
    assert (total.pipelines, total.failed, total.minutes, total.wall_minutes) == (2, 1, 18.0, 18.0)
    assert (per["vm153"].pipelines, per["vm153"].minutes) == (2, 13.0)
    assert (per["vm154"].pipelines, per["vm154"].minutes) == (1, 5.0)


def test_today_usage_wall_vs_slot_and_ghost_workflows() -> None:
    """Live 2026-10-09: six workflows of pipelines killed on 10-07 were still 'running' in
    Woodpecker and each added (now - midnight) to VM 153's day: 69 h over 1.8 h of real work."""
    now = datetime(2026, 10, 9, 16, 30, tzinfo=UTC)
    since = datetime(2026, 10, 9, 5, 0, tzinfo=UTC)
    s = since.timestamp()
    two_days_ago = s - 2 * 86400
    rows = [
        # Two parallel workflows of one pipeline, 10 min each: 10 min wall, 20 min of slots.
        {
            "created": since + timedelta(hours=1),
            "status": "success",
            "workflows": [
                {"ag": 1, "a": s + 3600, "f": s + 4200, "s": "success"},
                {"ag": 2, "a": s + 3600, "f": s + 4200, "s": "success"},
            ],
        },
        # Ghost: pipeline killed two days ago, its workflow never got a finish time.
        {
            "created": since - timedelta(days=2),
            "status": "killed",
            "finished": datetime.fromtimestamp(two_days_ago + 1080, UTC),
            "workflows": [{"ag": 1, "a": two_days_ago, "f": None, "s": "running"}],
        },
        # Ghost with no pipeline finish time either: not counted at all.
        {
            "created": since - timedelta(days=2),
            "status": "killed",
            "workflows": [{"ag": 2, "a": two_days_ago, "f": None, "s": "running"}],
        },
        # Still running now (pipeline active): counted up to now.
        {
            "created": now - timedelta(minutes=4),
            "status": "running",
            "workflows": [{"ag": 1, "a": now.timestamp() - 180, "f": None, "s": "running"}],
        },
        # Hung: pipeline active, workflow open for 5 h: counted 2 h and flagged.
        {
            "created": now - timedelta(hours=5),
            "status": "running",
            "workflows": [{"ag": 2, "a": now.timestamp() - 5 * 3600, "f": None, "s": "running"}],
        },
    ]
    total, per = E.today_usage(rows, since, now, {1: "vm153", 2: "vm154"})
    assert (total.pipelines, total.minutes, total.wall_minutes, total.hung) == (3, 143.0, 133.0, 1)
    assert (per["vm153"].pipelines, per["vm153"].minutes, per["vm153"].wall_minutes) == (2, 13.0, 13.0)
    vm154 = per["vm154"]
    assert (vm154.pipelines, vm154.minutes, vm154.wall_minutes, vm154.hung) == (2, 130.0, 130.0, 1)


def test_engines_demo(auth_client: TestClient) -> None:
    E._PREV.clear()
    E._HOST_CACHE.clear()
    since = (datetime.now(UTC) - timedelta(hours=6)).isoformat()
    r = auth_client.get("/api/engines", params={"since": since})
    assert r.status_code == 200
    d = r.json()
    assert d["source"] == "demo"
    assert [e["label"] for e in d["engines"]] == ["VM 153", "VM 154"]
    vm153, vm154 = d["engines"]
    assert vm153["reachable"] and vm153["engine_active"] is True
    assert 55 <= vm153["cpu_pct"] <= 65 and vm154["cpu_pct"] < 25
    # An exported cache size on the root disk is shown against the root disk.
    assert vm153["cache_bytes"] > 80 * 1024**3 and vm153["cache_total"] == vm153["disk_total"] == 295 * 1024**3
    assert (vm153["vm_oom_kills_7d"], vm153["vm_oom_kills_24h"]) == (1, 0) and vm153["last_oom_kill"] > 0
    assert vm154["vm_oom_kills_7d"] is None and vm154["oom_kills"] == 1
    assert vm154["cache_total"] == 200 * 1024**3  # its own cache disk
    assert [a["name"] for a in vm153["agents"]] == ["dagger-ci-153-1"]
    assert [a["name"] for a in vm154["agents"]] == ["dagger-ci-154-1"]
    assert vm153["slots"] == 5 and d["queue"]["capacity"] == 10
    assert vm153["running"] + vm154["running"] == d["queue"]["running"]
    assert d["unassigned_agents"] == []


def test_engines_requires_identity(client: TestClient) -> None:
    assert client.get("/api/engines").status_code == 401


def test_engines_discovered_from_agents(auth_client: TestClient, monkeypatch) -> None:
    """VM 154's agents connected before ENGINE_HOSTS lists it: its card appears anyway."""
    E._PREV.clear()
    E._HOST_CACHE.clear()
    only153 = E.parse_engine_hosts("VM 153=demo-engine-153:9100")
    monkeypatch.setattr(E, "engine_specs", lambda s: (list(only153), "ENGINE_NODE_EXPORTER_URL"))
    monkeypatch.setattr(E, "KNOWN_BY_VMID", {"154": "demo-engine-154"})
    d = auth_client.get("/api/engines").json()
    assert [(e["label"], e["metrics"], e["reachable"]) for e in d["engines"]] == [
        ("VM 153", True, True),
        ("VM 154", True, True),
    ]
    assert [a["name"] for a in d["engines"][1]["agents"]] == ["dagger-ci-154-1"]
    assert d["unassigned_agents"] == []

    monkeypatch.setattr(E, "KNOWN_BY_VMID", {})
    d = auth_client.get("/api/engines").json()
    vm154 = d["engines"][1]
    assert (vm154["label"], vm154["metrics"], vm154["reachable"], vm154["slots"]) == ("VM 154", False, False, 5)
