"""Network probes: ping for home devices, TCP connect for streaming services, Wi-Fi node tracking."""

from __future__ import annotations

import logging
import os
import socket
import statistics
import subprocess
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# `key|Label|host`, comma-separated. A host of `fast.com` means the Netflix
# Open Connect server that fast.com assigns to this connection.
DEFAULT_TARGETS = (
    "netflix|Netflix|fast.com,"
    "disney|Disney+|www.disneyplus.com,"
    "prime|Prime Video|www.primevideo.com,"
    "cloudflare|Cloudflare (baseline)|1.1.1.1"
)
FAST_COM = "fast.com"
OCA_CACHE_S = 3600


def streaming_targets() -> dict[str, tuple[str, str]]:
    """Return {key: (label, host)} from `NETWORK_TARGETS`, or the defaults."""
    raw = os.environ.get("NETWORK_TARGETS", "").strip() or DEFAULT_TARGETS
    targets = {}
    for entry in raw.split(","):
        parts = [p.strip() for p in entry.split("|")]
        if len(parts) != 3 or not all(parts):
            logger.warning("Ignoring NETWORK_TARGETS entry %r: expected key|Label|host", entry)
            continue
        key, label, host = parts
        targets[key] = (label, host)
    return targets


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


def _arp_mac(ip: str | None) -> str | None:
    """Return the MAC address the kernel holds for an IP, or None."""
    if not ip:
        return None
    try:
        with open("/proc/net/arp") as f:
            for line in f:
                fields = line.split()
                if fields[0] == ip and fields[3] != "00:00:00:00:00:00":
                    return fields[3].upper()
    except (OSError, IndexError):
        pass
    return None


def node_name(bssid: str, gateway_mac: str | None) -> str:
    """Name the Orbi node that owns a radio.

    An Orbi's LAN port and radios share their first five octets, so matching
    on those groups both bands of one node and tells the router from a
    satellite without logging in.
    """
    prefix = bssid.upper()[:14]
    if gateway_mac and gateway_mac.upper().startswith(prefix):
        return "Orbi router"
    return "Orbi satellite"


def own_wifi() -> tuple[str, int | None] | None:
    """Return (node name, signal %) for this machine's Wi-Fi link, or None when not on Wi-Fi."""
    try:
        out = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,BSSID,SIGNAL", "dev", "wifi"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        # nmcli -t escapes the colons inside the BSSID as "\:".
        fields = line.replace("\\:", "-").split(":")
        if len(fields) == 3 and fields[0] == "yes":
            bssid = fields[1].replace("-", ":")
            signal = int(fields[2]) if fields[2].isdigit() else None
            return node_name(bssid, _arp_mac(default_gateway())), signal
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


_oca_cache: tuple[float, str] | None = None


def netflix_oca_host() -> str | None:
    """Return the first Open Connect host fast.com assigns to this connection, cached for an hour.

    fast.com's page embeds an API token in its app script. Its API lists the
    Netflix video servers for the caller, so probing one measures the real
    video path rather than the www.netflix.com website.
    """
    global _oca_cache
    if _oca_cache and time.monotonic() - _oca_cache[0] < OCA_CACHE_S:
        return _oca_cache[1]

    import json
    import re
    import urllib.parse
    import urllib.request

    def get(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read().decode()

    try:
        script = re.search(r'<script src="(/app-[^"]+\.js)"', get("https://fast.com/")).group(1)
        token = re.search(r'token:"([A-Za-z0-9]+)"', get("https://fast.com" + script)).group(1)
        data = json.loads(get(
            f"https://api.fast.com/netflix/speedtest/v2?https=true&token={token}&urlCount=1"
        ))
        host = urllib.parse.urlparse(data["targets"][0]["url"]).hostname
    except (OSError, AttributeError, KeyError, IndexError, ValueError):
        logger.warning("Could not get a Netflix server from fast.com")
        return None
    _oca_cache = (time.monotonic(), host)
    return host


def probe_streaming(label: str, host: str) -> tuple[str, ProbeResult]:
    """Probe one streaming target, resolving `fast.com` to a Netflix video server.

    Returns the label to record, which says when the website stood in for the
    video server.
    """
    if host == FAST_COM:
        oca = netflix_oca_host()
        if oca is None:
            return f"{label} (website)", tcp_probe("www.netflix.com")
        return label, tcp_probe(oca)
    return label, tcp_probe(host)


_orbi = None


def _orbi_router(password: str):
    """Return a logged-in Orbi session, kept for the life of the process.

    Newer Orbi firmware answers only on port 443 over HTTPS, so the port is
    found once by trying each in turn.
    """
    global _orbi
    if _orbi is None:
        from pynetgear import Netgear

        router = Netgear(
            password=password,
            host=os.environ.get("ORBI_HOST") or default_gateway(),
            user=os.environ.get("ORBI_USER", "admin"),
        )
        if not router.login_try_port():
            logger.warning("Orbi login failed")
            return None
        _orbi = router
    return _orbi


def orbi_wifi_node(mac: str) -> tuple[str, int | None] | None:
    """Return (node name, signal %) for a Wi-Fi client of an Orbi, or None.

    Needs `ORBI_PASSWORD` (the router admin password). `ORBI_HOST` defaults to
    the default gateway.
    """
    global _orbi
    password = os.environ.get("ORBI_PASSWORD", "")
    if not password or not mac:
        return None

    router = _orbi_router(password)
    if router is None:
        return None
    devices = router.get_attached_devices_2()
    if devices is None:
        logger.warning("Orbi did not return attached devices")
        _orbi = None
        return None

    mac = mac.upper()
    client = next((d for d in devices if (d.mac or "").upper() == mac), None)
    if client is None or not client.conn_ap_mac:
        return None
    return node_name(client.conn_ap_mac, _arp_mac(default_gateway())), client.signal


def orbi_system_load() -> tuple[int | None, int | None] | None:
    """Return the Orbi router's (CPU %, memory %), or None without `ORBI_PASSWORD`."""
    password = os.environ.get("ORBI_PASSWORD", "")
    router = _orbi_router(password) if password else None
    info = router.get_system_info() if router else None
    if not info:
        return None

    def pct(key: str) -> int | None:
        value = info.get(key)
        return int(value) if value and str(value).isdigit() else None

    return pct("NewCPUUtilization"), pct("NewMemoryUtilization")


# ------- Status rules -------

# Probe target whose rows carry each device's Wi-Fi node. The Pi's own node
# rides on its router ping because that ping measures the Pi's own link.
WIFI_DEVICES = {"router": "Pi", "tv": "TV"}

STATUS_ORDER = {"green": 0, "yellow": 1, "red": 2}

# (yellow above ms, red at or above loss %)
THRESHOLDS = {
    "lan": (30.0, 20.0),
    "internet": (100.0, 40.0),
}

RETENTION_DAYS = 30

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


def cpu_status(cpu: int | None) -> str:
    """Return green, yellow or red for a router CPU reading."""
    if cpu is None:
        return "green"
    return "red" if cpu >= 95 else "yellow" if cpu >= 75 else "green"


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
