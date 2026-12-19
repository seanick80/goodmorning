"""Network probes: ping for home devices, TCP connect for streaming services, Orbi for Wi-Fi node."""

from __future__ import annotations

import logging
import os
import socket
import statistics
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

STREAMING_TARGETS = {
    "netflix": ("Netflix", "www.netflix.com"),
    "disney": ("Disney+", "www.disneyplus.com"),
    "prime": ("Prime Video", "www.primevideo.com"),
    "cloudflare": ("Cloudflare (baseline)", "1.1.1.1"),
}


@dataclass
class ProbeResult:
    """One measurement of one target."""

    rtt_ms: float | None
    loss_pct: float
    dns_ms: float | None = None


def default_gateway() -> str | None:
    """Return the IPv4 default gateway from the kernel routing table, or None."""
    try:
        with open("/proc/net/route") as f:
            next(f)
            for line in f:
                fields = line.split()
                if fields[1] == "00000000" and int(fields[3], 16) & 2:
                    return socket.inet_ntoa(int(fields[2], 16).to_bytes(4, "little"))
    except (OSError, StopIteration, IndexError, ValueError):
        pass
    return None


def ping_host(host: str, count: int = 20, interval: float = 1.0) -> ProbeResult:
    """Ping a LAN host with unprivileged ICMP sockets.

    Needs `net.ipv4.ping_group_range` to include the service user's group, which
    is the systemd default on Raspberry Pi OS.
    """
    from icmplib import ping
    from icmplib.exceptions import ICMPLibError

    try:
        host_result = ping(host, count=count, interval=interval, timeout=1, privileged=False)
    except ICMPLibError:
        logger.exception("Ping to %s failed", host)
        return ProbeResult(rtt_ms=None, loss_pct=100.0)
    rtt = round(host_result.avg_rtt, 1) if host_result.packets_received else None
    return ProbeResult(rtt_ms=rtt, loss_pct=round(host_result.packet_loss * 100, 1))


def tcp_probe(host: str, port: int = 443, attempts: int = 5, timeout: float = 2.0) -> ProbeResult:
    """Time DNS lookup and TCP handshakes to a host.

    CDNs often drop ICMP, so the TCP handshake stands in for round-trip time.
    """
    start = time.perf_counter()
    try:
        addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4]
    except OSError:
        return ProbeResult(rtt_ms=None, loss_pct=100.0)
    dns_ms = (time.perf_counter() - start) * 1000

    rtts: list[float] = []
    for _ in range(attempts):
        start = time.perf_counter()
        try:
            with socket.create_connection(addr, timeout=timeout):
                rtts.append((time.perf_counter() - start) * 1000)
        except OSError:
            pass
    loss = 100.0 * (attempts - len(rtts)) / attempts
    rtt = round(statistics.median(rtts), 1) if rtts else None
    return ProbeResult(rtt_ms=rtt, loss_pct=round(loss, 1), dns_ms=round(dns_ms, 1))


def orbi_wifi_node(mac: str) -> tuple[str, int | None] | None:
    """Return (node name, signal %) for a Wi-Fi client of an Orbi, or None.

    Needs `ORBI_PASSWORD` (the router admin password). `ORBI_HOST` defaults to
    the default gateway.
    """
    password = os.environ.get("ORBI_PASSWORD", "")
    if not password or not mac:
        return None

    from pynetgear import Netgear

    router = Netgear(
        password=password,
        host=os.environ.get("ORBI_HOST") or default_gateway(),
        user=os.environ.get("ORBI_USER", "admin"),
    )
    devices = router.get_attached_devices_2()
    if devices is None:
        logger.warning("Orbi did not return attached devices")
        return None

    mac = mac.upper()
    by_mac = {(d.mac or "").upper(): d for d in devices}
    client = by_mac.get(mac)
    if client is None or not client.conn_ap_mac:
        return None
    ap_mac = client.conn_ap_mac.upper()
    node = by_mac.get(ap_mac)
    node_name = node.name if node and node.name else ap_mac
    return node_name, client.signal


# ------- Status rules -------

STATUS_ORDER = {"green": 0, "yellow": 1, "red": 2}

# (yellow above ms, red at or above loss %)
THRESHOLDS = {
    "lan": (30.0, 20.0),
    "internet": (100.0, 40.0),
}

ROAM_MAX_GAP_S = 180
ROAM_RECENT_S = 600
ROAM_FLAPPING_PER_HOUR = 3


def probe_status(kind: str, rtt_ms: float | None, loss_pct: float, dns_ms: float | None = None) -> str:
    """Return green, yellow or red for one measurement."""
    slow_ms, bad_loss = THRESHOLDS[kind]
    if rtt_ms is None or loss_pct >= bad_loss:
        return "red"
    if loss_pct > 0 or rtt_ms > slow_ms or (dns_ms or 0) > 500:
        return "yellow"
    return "green"


def worst_status(statuses: list[str]) -> str:
    """Return the most severe status, or green for an empty list."""
    return max(statuses, key=STATUS_ORDER.__getitem__, default="green")


def wifi_roams(samples: list[tuple]) -> list[dict]:
    """Find node changes in oldest-first (checked_at, wifi_node) samples.

    A change across a gap longer than `ROAM_MAX_GAP_S` is not counted: the TV
    was off or unseen, so it reconnecting elsewhere is not a roam.
    """
    roams = []
    prev_at, prev_node = None, None
    for at, node in samples:
        if not node:
            continue
        if prev_node and node != prev_node and (at - prev_at).total_seconds() <= ROAM_MAX_GAP_S:
            roams.append({"at": at, "from": prev_node, "to": node})
        prev_at, prev_node = at, node
    return roams
