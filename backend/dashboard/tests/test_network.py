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
    netflix_oca_host,
    probe_streaming,
    streaming_targets,
    node_name,
    own_wifi,
    probe_status,
    tcp_probe,
    wifi_roams,
    worst_status,
)

from .conftest import UserDashboardFactory, UserFactory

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


# ------- Wi-Fi nodes -------


class TestNodeName:
    def test_router_radio_matches_gateway_prefix(self):
        assert node_name("02:00:00:00:01:98", "02:00:00:00:01:96") == "Orbi router"

    def test_other_prefix_is_satellite(self):
        assert node_name("02:00:00:00:02:18", "02:00:00:00:01:96") == "Orbi satellite"


class TestOwnWifi:
    NMCLI = (
        "no:E0\\:C2\\:50\\:E7\\:EE\\:0E:95\n"
        "yes:E0\\:C2\\:50\\:E7\\:EE\\:18:70\n"
        "no:E0\\:C2\\:50\\:E7\\:3C\\:98:65\n"
    )

    def _run(self, stdout):
        return patch(
            "dashboard.services.network.subprocess.run",
            return_value=type("R", (), {"stdout": stdout})(),
        )

    def test_reads_active_access_point(self):
        with self._run(self.NMCLI), patch(
            "dashboard.services.network._arp_mac", return_value="02:00:00:00:01:96"
        ):
            assert own_wifi() == ("Orbi satellite", 70)

    def test_none_when_not_on_wifi(self):
        with self._run("no:E0\\:C2\\:50\\:E7\\:EE\\:0E:95\n"):
            assert own_wifi() is None

    def test_none_without_nmcli(self):
        with patch("dashboard.services.network.subprocess.run", side_effect=FileNotFoundError):
            assert own_wifi() is None


# ------- Streaming targets -------


class TestStreamingTargets:
    def test_defaults_use_fast_com_for_netflix(self, monkeypatch):
        monkeypatch.delenv("NETWORK_TARGETS", raising=False)
        targets = streaming_targets()
        assert list(targets) == ["netflix", "disney", "prime", "cloudflare"]
        assert targets["netflix"] == ("Netflix", "fast.com")

    def test_reads_env_and_skips_bad_entries(self, monkeypatch):
        monkeypatch.setenv("NETWORK_TARGETS", " abc|ABC iview|iview.abc.net.au , broken , yt|YouTube|www.youtube.com")
        assert streaming_targets() == {
            "abc": ("ABC iview", "iview.abc.net.au"),
            "yt": ("YouTube", "www.youtube.com"),
        }


class TestNetflixServer:
    PAGE = '<html><script src="/app-abc123.js"></script></html>'
    SCRIPT = 'x={token:"T0KEN",urlCount:5}'
    API = '{"targets":[{"url":"https://ipv4-c010-mel002-m2-isp.1.oca.nflxvideo.net/speedtest?c=au"}]}'

    def _urlopen(self, calls):
        import io

        def fake(req, timeout):
            calls.append(req.full_url)
            body = self.PAGE if req.full_url == "https://fast.com/" else (
                self.SCRIPT if "app-" in req.full_url else self.API)
            return io.BytesIO(body.encode())
        return fake

    def test_finds_and_caches_the_open_connect_host(self, monkeypatch):
        import dashboard.services.network as network

        monkeypatch.setattr(network, "_oca_cache", None)
        calls = []
        with patch("urllib.request.urlopen", side_effect=self._urlopen(calls)):
            assert netflix_oca_host() == "ipv4-c010-mel002-m2-isp.1.oca.nflxvideo.net"
            assert netflix_oca_host() == "ipv4-c010-mel002-m2-isp.1.oca.nflxvideo.net"
        assert len(calls) == 3
        assert "token=T0KEN" in calls[2]

    def test_none_when_fast_com_changes(self, monkeypatch):
        import io
        import dashboard.services.network as network

        monkeypatch.setattr(network, "_oca_cache", None)
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b"<html></html>")):
            assert netflix_oca_host() is None

    def test_probe_uses_the_video_server(self):
        with (
            patch("dashboard.services.network.netflix_oca_host", return_value="oca.example"),
            patch("dashboard.services.network.tcp_probe", return_value=ProbeResult(30.0, 0.0)) as probe,
        ):
            assert probe_streaming("Netflix", "fast.com") == ("Netflix", ProbeResult(30.0, 0.0))
        probe.assert_called_once_with("oca.example")

    def test_probe_falls_back_to_the_website(self):
        with (
            patch("dashboard.services.network.netflix_oca_host", return_value=None),
            patch("dashboard.services.network.tcp_probe", return_value=ProbeResult(30.0, 0.0)) as probe,
        ):
            label, _ = probe_streaming("Netflix", "fast.com")
        assert label == "Netflix (website)"
        probe.assert_called_once_with("www.netflix.com")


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
            patch("dashboard.jobs.probe_streaming", side_effect=lambda label, host: (label, ProbeResult(25.0, 0.0, 8.0))),
            patch("dashboard.jobs.orbi_wifi_node", return_value=("Orbi satellite", 62)) as orbi,
            patch("dashboard.jobs.own_wifi", return_value=("Orbi router", 80)),
        ):
            check_network()

        orbi.assert_called_once_with("aa:bb:cc:dd:ee:ff")
        targets = set(NetworkProbe.objects.values_list("target", flat=True))
        assert targets == {"router", "tv", "netflix", "disney", "prime", "cloudflare"}
        tv = NetworkProbe.objects.get(target="tv")
        assert (tv.wifi_node, tv.wifi_signal) == ("Orbi satellite", 62)
        router = NetworkProbe.objects.get(target="router")
        assert (router.wifi_node, router.wifi_signal) == ("Orbi router", 80)
        assert NetworkProbe.objects.get(target="netflix").dns_ms == 8.0

    def test_orbi_failure_still_records_pings(self):
        UserDashboardFactory(widget_layout=_network_widget(tv_host="192.168.1.50", tv_mac="x"))
        with (
            patch("dashboard.jobs.default_gateway", return_value=None),
            patch("dashboard.jobs.ping_host", return_value=ProbeResult(3.0, 0.0)),
            patch("dashboard.jobs.probe_streaming", side_effect=lambda label, host: (label, ProbeResult(25.0, 0.0, 8.0))),
            patch("dashboard.jobs.orbi_wifi_node", side_effect=RuntimeError("login failed")),
            patch("dashboard.jobs.own_wifi", return_value=None),
        ):
            check_network()
        assert NetworkProbe.objects.get(target="tv").wifi_node == ""

    def test_purges_probes_past_retention(self):
        UserDashboardFactory(widget_layout=_network_widget())
        for age in (timedelta(days=29), timedelta(days=31)):
            NetworkProbe.objects.create(
                target="netflix", label="Netflix", kind="internet", rtt_ms=20, loss_pct=0,
                checked_at=datetime.now(tz=timezone.utc) - age,
            )
        with (
            patch("dashboard.jobs.default_gateway", return_value=None),
            patch("dashboard.jobs.probe_streaming", side_effect=lambda label, host: (label, ProbeResult(25.0, 0.0, 8.0))),
            patch("dashboard.jobs.orbi_wifi_node", return_value=None),
            patch("dashboard.jobs.own_wifi", return_value=None),
        ):
            check_network()
        assert NetworkProbe.objects.filter(target="netflix").count() == 2


# ------- API -------


@pytest.mark.django_db
def test_dashboard_accepts_network_widget():
    UserDashboardFactory(user=UserFactory(is_superuser=True, username="admin"))
    layout = [{"widget": "network", "enabled": True, "panel": "right", "position": 0,
               "settings": {"tv_host": "192.168.1.50"}}]
    response = APIClient().patch("/api/dashboard/", data={"widget_layout": layout}, format="json")
    assert response.status_code == 200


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

    def test_no_wifi_entries_without_nodes(self):
        self._probe(0)
        data = APIClient().get("/api/network/").json()
        assert data["wifi"] == []
        assert "router_load" not in data

    def test_recent_roam_sets_flags(self):
        self._probe(2, node="Orbi router")
        self._probe(1.5, node="Orbi satellite")
        [wifi] = APIClient().get("/api/network/").json()["wifi"]
        assert wifi["device"] == "TV"
        assert wifi["node"] == "Orbi satellite"
        assert wifi["recent_roam"] is True
        assert wifi["flapping"] is False
        assert wifi["roam_count_hour"] == 1

    def test_repeated_roams_are_flapping(self):
        for i, node in enumerate(["A", "B", "A", "B"]):
            self._probe(50 - i * 0.5, target="router", node=node)
        [wifi] = APIClient().get("/api/network/").json()["wifi"]
        assert wifi["device"] == "Pi"
        assert wifi["roam_count_hour"] == 3
        assert wifi["flapping"] is True
        assert wifi["recent_roam"] is False


@pytest.mark.django_db
class TestNetworkExport:
    def _probe(self, at, target, **kwargs):
        defaults = {"label": target, "kind": "lan", "rtt_ms": 3.0, "loss_pct": 0.0}
        defaults.update(kwargs)
        NetworkProbe.objects.create(target=target, checked_at=at, **defaults)

    def test_one_row_per_check(self):
        at = datetime.now(tz=timezone.utc) - timedelta(minutes=5)
        self._probe(at, "router", rtt_ms=89.2, wifi_node="Orbi satellite", wifi_signal=70)
        self._probe(at, "netflix", kind="internet", rtt_ms=31.0, dns_ms=114.0)
        self._probe(at + timedelta(seconds=30), "router", rtt_ms=80.0)
        self._probe(datetime.now(tz=timezone.utc) - timedelta(days=9), "router")

        response = APIClient().get("/api/network/export.csv?days=7")
        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv"
        import csv
        rows = list(csv.DictReader(response.content.decode().splitlines()))
        assert len(rows) == 2
        assert rows[0]["router_ms"] == "89.2"
        assert rows[0]["netflix_dns_ms"] == "114.0"
        assert rows[0]["pi_node"] == "Orbi satellite"
        assert "router_cpu" not in rows[0]
        assert rows[1]["router_ms"] == "80.0"

    def test_days_is_clamped(self):
        response = APIClient().get("/api/network/export.csv?days=999")
        assert response["Content-Disposition"] == 'attachment; filename="network-30d.csv"'


@pytest.mark.django_db
class TestNetworkHistory:
    def _probe(self, minutes_ago, target="router", **kwargs):
        defaults = {"label": target, "kind": "lan", "rtt_ms": 3.0, "loss_pct": 0.0}
        defaults.update(kwargs)
        NetworkProbe.objects.create(
            target=target,
            checked_at=datetime.now(tz=timezone.utc) - timedelta(minutes=minutes_ago),
            **defaults,
        )

    def test_buckets_average_rtt_and_keep_worst_loss(self):
        self._probe(2.5, rtt_ms=80.0, router_cpu=100)
        self._probe(2.0, rtt_ms=100.0, loss_pct=10.0, router_cpu=90)
        self._probe(60 * 30, rtt_ms=5.0)
        data = APIClient().get("/api/network/history/?hours=24").json()
        assert data["bucket_minutes"] == 5
        [router] = data["series"]
        points = [v for v in router["rtt_ms"] if v is not None]
        assert points == [90.0]
        assert max(v for v in router["loss_pct"] if v is not None) == 10.0
        assert [v for v in data["router_cpu"] if v is not None] == [95.0]

    def test_seven_days_uses_wider_buckets(self):
        self._probe(60 * 30, rtt_ms=5.0)
        data = APIClient().get("/api/network/history/?hours=168").json()
        assert data["bucket_minutes"] == 30
        assert len(data["series"][0]["rtt_ms"]) == 168 * 2 + 1

    def test_unknown_range_falls_back_to_24_hours(self):
        assert APIClient().get("/api/network/history/?hours=5").json()["hours"] == 24
