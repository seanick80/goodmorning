"""APScheduler job functions for periodic data fetching."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

from dashboard.models import (
    CalendarEvent,
    GlucoseReading,
    NetworkProbe,
    NewsHeadline,
    StockQuote,
    UserDashboard,
    WeatherCache,
)
from dashboard.services.network import (
    RETENTION_DAYS,
    default_gateway,
    orbi_system_load,
    orbi_wifi_node,
    own_wifi,
    ping_host,
    probe_streaming,
    streaming_targets,
)
from dashboard.services.news import fetch_news_headlines
from dashboard.services.stocks import fetch_stock_quote
from dashboard.services.weather import fetch_weather_data

logger = logging.getLogger(__name__)


# TODO: Change this to use Celery instead of APScheduler.

def fetch_weather():
    """Fetch weather for all configured locations."""
    dashboards = UserDashboard.objects.all()
    locations_fetched = set()

    for dashboard in dashboards:
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "weather" and widget.get("enabled"):
                lat = widget["settings"].get("latitude")
                lon = widget["settings"].get("longitude")
                if lat is None or lon is None:
                    continue
                location_key = f"{round(lat, 2)},{round(lon, 2)}"
                if location_key in locations_fetched:
                    continue
                try:
                    data = fetch_weather_data(lat, lon)
                    WeatherCache.objects.update_or_create(
                        location_key=location_key,
                        defaults={**data, "latitude": lat, "longitude": lon},
                    )
                    locations_fetched.add(location_key)
                    logger.info("Weather updated for %s", location_key)
                except Exception:
                    logger.exception("Failed to fetch weather for %s", location_key)


def fetch_stocks() -> None:
    """Fetch stock quotes for all configured symbols."""
    api_key = os.environ.get("FINNHUB_API_KEY", "")
    if not api_key:
        logger.warning("FINNHUB_API_KEY not set; skipping stock fetch")
        return

    dashboards = UserDashboard.objects.all()
    symbols: set[str] = set()

    for dashboard in dashboards:
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "stocks" and widget.get("enabled"):
                symbols.update(widget["settings"].get("symbols", []))

    for symbol in sorted(symbols):
        try:
            data = fetch_stock_quote(symbol, api_key)
            if data is None:
                continue
            StockQuote.objects.update_or_create(
                symbol=symbol,
                defaults=data,
            )
            logger.info("Stock updated for %s", symbol)
        except Exception:
            logger.exception("Failed to update stock for %s", symbol)



def fetch_news() -> None:
    """Fetch news headlines from all configured RSS feeds."""
    dashboards = UserDashboard.objects.all()
    sources: dict[str, str] = {}  # url -> name

    for dashboard in dashboards:
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "news" and widget.get("enabled"):
                for source in widget["settings"].get("sources", []):
                    url = source.get("url", "")
                    if url:
                        sources[url] = source.get("name", "")

    for feed_url, source_name in sorted(sources.items()):
        try:
            headlines = fetch_news_headlines(feed_url, source_name)
            for headline_data in headlines:
                guid = headline_data.pop("guid")
                NewsHeadline.objects.update_or_create(
                    source_url=feed_url,
                    guid=guid,
                    defaults=headline_data,
                )
            logger.info("News updated from %s (%d headlines)", feed_url, len(headlines))
        except Exception:
            logger.exception("Failed to fetch news from %s", feed_url)

    # Purge headlines older than 24 hours
    cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=24)
    deleted, _ = NewsHeadline.objects.filter(fetched_at__lt=cutoff).delete()
    if deleted:
        logger.info("Purged %d old news headlines", deleted)


def fetch_google_calendar() -> None:
    """Fetch calendar events via Google Calendar API.

    Uses the first available Google account for API credentials and
    checks all dashboards for configured google_calendar_ids (single-user
    kiosk model where dashboard owner and Google account may differ).
    """
    from allauth.socialaccount.models import SocialAccount

    from dashboard.services.google_api import fetch_google_calendar_events

    google_account = SocialAccount.objects.filter(
        provider="google",
    ).select_related("user").first()
    if not google_account:
        return

    google_user = google_account.user

    for dashboard in UserDashboard.objects.all():
        calendar_ids: list[str] = []
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "calendar":
                calendar_ids = widget.get("settings", {}).get(
                    "google_calendar_ids", []
                )
                break

        if not calendar_ids:
            continue

        try:
            events = fetch_google_calendar_events(google_user, calendar_ids)

            source_key = f"google:{google_user.id}"
            CalendarEvent.objects.filter(source_url=source_key).delete()

            for event_data in events:
                CalendarEvent.objects.create(
                    source_url=source_key,
                    **event_data,
                )
            logger.info(
                "Google Calendar updated for %s (%d events)",
                dashboard.user.username,
                len(events),
            )
        except Exception:
            logger.exception(
                "Failed to fetch Google Calendar for %s",
                dashboard.user.username,
            )


def fetch_google_photos() -> None:
    """Refresh Google Photos Picker media URLs for photos widgets.

    The Picker API baseUrls expire, so this job re-fetches them from
    the stored picker session ID. Uses the first available Google account
    for API credentials (single-user kiosk model).
    """
    from allauth.socialaccount.models import SocialAccount

    from dashboard.services.google_api import (
        fetch_picker_media_items,
        persist_media_items,
    )

    # Find a Google-connected user for API credentials
    google_account = SocialAccount.objects.filter(
        provider="google",
    ).select_related("user").first()
    if not google_account:
        return

    google_user = google_account.user

    for dashboard in UserDashboard.objects.all():
        session_id = ""
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "photos":
                session_id = widget.get("settings", {}).get(
                    "picker_session_id", ""
                )
                break

        if not session_id:
            continue

        try:
            media = fetch_picker_media_items(google_user, session_id)
            if not media:
                continue

            # Download any not-yet-saved images so local copies stay complete
            # while the Picker session is still alive.
            media = persist_media_items(google_user, media)

            for widget in dashboard.widget_layout:
                if widget.get("widget") == "photos":
                    widget["settings"]["cached_media"] = media
                    break
            dashboard.save()

            logger.info(
                "Google Photos refreshed for %s (%d items)",
                dashboard.user.username,
                len(media),
            )
        except Exception:
            logger.exception(
                "Failed to refresh Google Photos for %s",
                dashboard.user.username,
            )


def fetch_glucose() -> None:
    """Fetch glucose readings from Dexcom for all configured glucose widgets."""
    for dashboard in UserDashboard.objects.all():
        for widget in dashboard.widget_layout:
            if widget.get("widget") != "glucose" or not widget.get("enabled"):
                continue

            settings_ = widget.get("settings", {})
            username = settings_.get("dexcom_username", "")
            password = settings_.get("dexcom_password", "")
            region = settings_.get("dexcom_region", "us")

            if not username or not password:
                continue

            try:
                from dashboard.services.glucose import fetch_glucose_readings

                readings = fetch_glucose_readings(username, password, region)
                if not readings:
                    continue

                for reading_data in readings:
                    GlucoseReading.objects.update_or_create(
                        user=dashboard.user,
                        recorded_at=reading_data["recorded_at"],
                        defaults={
                            "value": reading_data["value"],
                            "mmol_l": reading_data["mmol_l"],
                            "trend_direction": reading_data["trend_direction"],
                            "trend_arrow": reading_data["trend_arrow"],
                        },
                    )

                # Purge readings older than 24 hours
                cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=24)
                GlucoseReading.objects.filter(
                    user=dashboard.user,
                    recorded_at__lt=cutoff,
                ).delete()

                logger.info(
                    "Glucose updated for %s (%d readings)",
                    dashboard.user.username,
                    len(readings),
                )
            except Exception:
                logger.exception(
                    "Failed to fetch glucose for %s",
                    dashboard.user.username,
                )


def _network_settings() -> dict | None:
    for dashboard in UserDashboard.objects.all():
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "network" and widget.get("enabled"):
                return widget.get("settings", {})
    return None


def check_network() -> None:
    """Probe home devices and streaming services, and record which Orbi node the Pi and TV use.

    Runs only while a network widget is enabled.
    """
    from concurrent.futures import ThreadPoolExecutor

    settings_ = _network_settings()
    if settings_ is None:
        return

    lan_targets = {
        "router": ("Orbi router", default_gateway()),
        "satellite": ("Orbi satellite", settings_.get("satellite_host", "").strip()),
        "tv": ("TV", settings_.get("tv_host", "").strip()),
    }
    lan_targets = {k: v for k, v in lan_targets.items() if v[1]}
    tv_mac = settings_.get("tv_mac", "").strip()

    internet_targets = streaming_targets()

    with ThreadPoolExecutor(max_workers=len(lan_targets) + len(internet_targets) + 2) as pool:
        futures = {
            key: (NetworkProbe.Kind.LAN, pool.submit(lambda l=label, h=host: (l, ping_host(h))))
            for key, (label, host) in lan_targets.items()
        }
        futures.update({
            key: (NetworkProbe.Kind.INTERNET, pool.submit(probe_streaming, label, host))
            for key, (label, host) in internet_targets.items()
        })
        own_future = pool.submit(own_wifi)
        # One thread for both Orbi calls: they share one logged-in session.
        orbi_future = pool.submit(lambda: (orbi_wifi_node(tv_mac), orbi_system_load()))

    checked_at = datetime.now(tz=timezone.utc)
    wifi = {}
    load = None
    try:
        wifi["router"] = own_future.result()
    except Exception:
        logger.exception("Failed to read the Pi's Wi-Fi node")
    try:
        wifi["tv"], load = orbi_future.result()
    except Exception:
        logger.exception("Failed to read from the Orbi router")

    probes = []
    for key, (kind, future) in futures.items():
        try:
            label, result = future.result()
        except Exception:
            logger.exception("Network probe %s failed", key)
            continue
        probe = NetworkProbe(
            target=key,
            label=label,
            kind=kind,
            rtt_ms=result.rtt_ms,
            loss_pct=result.loss_pct,
            dns_ms=result.dns_ms,
            checked_at=checked_at,
        )
        if wifi.get(key):
            probe.wifi_node, probe.wifi_signal = wifi[key]
        if key == "router" and load:
            probe.router_cpu, probe.router_mem = load
        probes.append(probe)
    NetworkProbe.objects.bulk_create(probes)

    cutoff = checked_at - timedelta(days=RETENTION_DAYS)
    NetworkProbe.objects.filter(checked_at__lt=cutoff).delete()
