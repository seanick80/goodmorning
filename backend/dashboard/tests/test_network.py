"""Tests for network probes, the check_network job and the network API."""

from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from dashboard.jobs import check_network
from dashboard.models import NetworkProbe
from dashboard.services.network import (
    ProbeResult,
    probe_status,
    tcp_probe,
    wifi_roams,
    worst_status,
)

from .conftest import UserDashboardFactory

NOW = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)


def _network_widget(**settings):
    return [{"widget": "network", "enabled": True, "position": 0, "settings": settings}]


# ------- Status rules -------


class TestProbeStatus:
    @pytest.mark.parametrize(
        ("kind", "rtt", "loss", "dns", "expected"),
        [
            ("lan", 4.0, 0.0, None, "green"),
            ("lan", 45.0, 0.0, None, "yellow"),
            ("lan", 4.0, 5.0, None, "yellow"),
            ("lan", 4.0, 20.0, None, "red"),
            ("lan", None, 100.0, None, "red"),
            ("internet", 30.0, 0.0, 20.0, "green"),
            ("internet", 150.0, 0.0, 20.0, "yellow"),
            ("internet", 30.0, 0.0, 900.0, "yellow"),
            ("internet", 30.0, 40.0, 20.0, "red"),
        ],
    )
    def test_thresholds(self, kind, rtt, loss, dns, expected):
        assert probe_status(kind, rtt, loss, dns) == expected

    def test_worst_status(self):
        assert worst_status(["green", "red", "yellow"]) == "red"
        assert worst_status([]) == "green"


class TestWifiRoams:
    def test_counts_node_changes(self):
        samples = [
            (NOW, "Orbi router"),
            (NOW + timedelta(seconds=30), "Orbi router"),
            (NOW + timedelta(seconds=60), "RBS50"),
            (NOW + timedelta(seconds=90), "Orbi router"),
        ]
        roams = wifi_roams(samples)
        assert [(r["from"], r["to"]) for r in roams] == [
            ("Orbi router", "RBS50"),
            ("RBS50", "Orbi router"),
        ]

    def test_skips_unknown_samples(self):
        samples = [(NOW, "A"), (NOW + timedelta(seconds=30), ""), (NOW + timedelta(seconds=60), "A")]
        assert wifi_roams(samples) == []

    def test_ignores_change_after_long_gap(self):
        samples = [(NOW, "A"), (NOW + timedelta(minutes=30), "B")]
        assert wifi_roams(samples) == []


# ------- Probes -------


class TestTcpProbe:
    def test_measures_local_listener(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(10)
            port = server.getsockname()[1]
            result = tcp_probe("127.0.0.1", port=port, attempts=3)
        assert result.loss_pct == 0.0
        assert result.rtt_ms is not None
        assert result.dns_ms is not None

    def test_refused_port_is_total_loss(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        result = tcp_probe("127.0.0.1", port=port, attempts=2, timeout=0.5)
        assert result.loss_pct == 100.0
        assert result.rtt_ms is None


# ------- Job -------


@pytest.mark.django_db
class TestCheckNetworkJob:
    def test_skips_when_widget_disabled(self):
        UserDashboardFactory(widget_layout=[{"widget": "network", "enabled": False, "settings": {}}])
        with patch("dashboard.jobs.ping_host") as ping:
            check_network()
        ping.assert_not_called()
        assert NetworkProbe.objects.count() == 0

    def test_records_probes_and_tv_wifi_node(self):
        UserDashboardFactory(
            widget_layout=_network_widget(tv_host="192.168.1.50", tv_mac="aa:bb:cc:dd:ee:ff")
        )
        with (
            patch("dashboard.jobs.default_gateway", return_value="192.168.1.1"),
            patch("dashboard.jobs.ping_host", return_value=ProbeResult(3.0, 0.0)),
            patch("dashboard.jobs.tcp_probe", return_value=ProbeResult(25.0, 0.0, 8.0)),
            patch("dashboard.jobs.orbi_wifi_node", return_value=("RBS50", 62)) as orbi,
        ):
            check_network()

        orbi.assert_called_once_with("aa:bb:cc:dd:ee:ff")
        targets = set(NetworkProbe.objects.values_list("target", flat=True))
        assert targets == {"router", "tv", "netflix", "disney", "prime", "cloudflare"}
        tv = NetworkProbe.objects.get(target="tv")
        assert (tv.wifi_node, tv.wifi_signal) == ("RBS50", 62)
        assert NetworkProbe.objects.get(target="netflix").dns_ms == 8.0

    def test_orbi_failure_still_records_pings(self):
        UserDashboardFactory(widget_layout=_network_widget(tv_host="192.168.1.50", tv_mac="x"))
        with (
            patch("dashboard.jobs.default_gateway", return_value=None),
            patch("dashboard.jobs.ping_host", return_value=ProbeResult(3.0, 0.0)),
            patch("dashboard.jobs.tcp_probe", return_value=ProbeResult(25.0, 0.0, 8.0)),
            patch("dashboard.jobs.orbi_wifi_node", side_effect=RuntimeError("login failed")),
        ):
            check_network()
        assert NetworkProbe.objects.get(target="tv").wifi_node == ""

    def test_purges_old_probes(self):
        UserDashboardFactory(widget_layout=_network_widget())
        NetworkProbe.objects.create(
            target="netflix", label="Netflix", kind="internet", rtt_ms=20, loss_pct=0,
            checked_at=datetime.now(tz=timezone.utc) - timedelta(hours=25),
        )
        with (
            patch("dashboard.jobs.default_gateway", return_value=None),
            patch("dashboard.jobs.tcp_probe", return_value=ProbeResult(25.0, 0.0, 8.0)),
            patch("dashboard.jobs.orbi_wifi_node", return_value=None),
        ):
            check_network()
        assert NetworkProbe.objects.filter(target="netflix").count() == 1


# ------- API -------


@pytest.mark.django_db
class TestNetworkView:
    def _probe(self, minutes_ago, target="tv", node="", **kwargs):
        defaults = {"label": target, "kind": "lan", "rtt_ms": 3.0, "loss_pct": 0.0}
        defaults.update(kwargs)
        return NetworkProbe.objects.create(
            target=target,
            wifi_node=node,
            checked_at=datetime.now(tz=timezone.utc) - timedelta(minutes=minutes_ago),
            **defaults,
        )

    def test_404_without_data(self):
        assert APIClient().get("/api/network/").status_code == 404

    def test_status_is_worst_of_last_five_minutes(self):
        self._probe(3, loss_pct=100.0, rtt_ms=None)
        self._probe(0)
        data = APIClient().get("/api/network/").json()
        tv = data["targets"][0]
        assert tv["status"] == "red"
        assert tv["rtt_ms"] == 3.0
        assert len(tv["history"]) == 2

    def test_recent_roam_sets_flags(self):
        self._probe(2, node="Orbi router")
        self._probe(1.5, node="RBS50")
        data = APIClient().get("/api/network/").json()
        wifi = data["tv_wifi"]
        assert wifi["node"] == "RBS50"
        assert wifi["recent_roam"] is True
        assert wifi["flapping"] is False
        assert wifi["roam_count_hour"] == 1

    def test_repeated_roams_are_flapping(self):
        for i, node in enumerate(["A", "B", "A", "B"]):
            self._probe(50 - i * 0.5, node=node)
        wifi = APIClient().get("/api/network/").json()["tv_wifi"]
        assert wifi["roam_count_hour"] == 3
        assert wifi["flapping"] is True
        assert wifi["recent_roam"] is False
