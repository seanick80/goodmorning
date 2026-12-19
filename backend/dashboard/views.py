"""API views for the dashboard."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from django.contrib.auth.models import User
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import status
from django.http import HttpResponse
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

from .models import (
    CalendarEvent,
    GlucoseReading,
    NetworkProbe,
    NewsHeadline,
    StockQuote,
    Timer,
    UserDashboard,
    WeatherCache,
)
from .serializers import (
    CalendarEventSerializer,
    GlucoseReadingSerializer,
    NewsHeadlineSerializer,
    StockQuoteSerializer,
    TimerCreateSerializer,
    TimerSerializer,
    UserDashboardSerializer,
    WeatherCacheSerializer,
)


class WeatherView(APIView):
    """GET /api/weather/ -- returns the latest cached weather data."""

    def get(self, request):
        # Get weather for the user's configured location
        location_name = ""
        try:
            user = User.objects.filter(is_superuser=True).first()
            if user and hasattr(user, "dashboard"):
                for widget in user.dashboard.widget_layout:
                    if widget.get("widget") == "weather":
                        lat = widget["settings"].get("latitude")
                        lon = widget["settings"].get("longitude")
                        location_name = widget["settings"].get("location_name", "")
                        if lat and lon:
                            key = f"{round(lat, 2)},{round(lon, 2)}"
                            weather = WeatherCache.objects.filter(location_key=key).first()
                            if weather:
                                data = WeatherCacheSerializer(weather).data
                                data["location_name"] = location_name
                                return Response(data)
        except Exception:
            pass

        weather = WeatherCache.objects.order_by("-fetched_at").first()
        if weather is None:
            return Response(
                {"detail": "No weather data available yet."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = WeatherCacheSerializer(weather)
        return Response(serializer.data)


class StocksView(APIView):
    """GET /api/stocks/ -- returns cached stock quotes for configured symbols."""

    def get(self, request):
        # Only return symbols the user has configured
        symbols = set()
        try:
            user = User.objects.filter(is_superuser=True).first()
            if user and hasattr(user, "dashboard"):
                for widget in user.dashboard.widget_layout:
                    if widget.get("widget") == "stocks":
                        symbols.update(widget["settings"].get("symbols", []))
        except Exception:
            pass

        qs = StockQuote.objects.all()
        if symbols:
            qs = qs.filter(symbol__in=symbols)
        serializer = StockQuoteSerializer(qs.order_by("symbol"), many=True)
        return Response(serializer.data)


class CalendarView(APIView):
    """GET /api/calendar/ -- returns today's events, plus tomorrow's if few remain."""

    def get(self, request):
        now = datetime.now(tz=timezone.utc)
        today = now.date()
        today_start = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
        today_end = today_start + timedelta(days=1)
        tomorrow_end = today_start + timedelta(days=2)

        today_events = list(
            CalendarEvent.objects.filter(
                start__gte=today_start,
                start__lt=today_end,
            ).order_by("start")
        )

        # Count how many today events haven't ended yet
        remaining_today = sum(
            1 for e in today_events
            if (e.end or e.start) > now
        )

        result = today_events
        include_tomorrow = remaining_today <= 2

        if include_tomorrow:
            tomorrow_events = list(
                CalendarEvent.objects.filter(
                    start__gte=today_end,
                    start__lt=tomorrow_end,
                ).order_by("start")
            )
            result = today_events + tomorrow_events

        serializer = CalendarEventSerializer(result, many=True)
        return Response(serializer.data)


class NewsView(APIView):
    """GET /api/news/ -- returns recent news headlines, respecting config."""

    def get(self, request):
        max_headlines = 20
        include_keywords: list[str] = []
        exclude_keywords: list[str] = []

        try:
            user = User.objects.filter(is_superuser=True).first()
            if user and hasattr(user, "dashboard"):
                for widget in user.dashboard.widget_layout:
                    if widget.get("widget") == "news":
                        settings = widget.get("settings", {})
                        max_headlines = min(
                            settings.get("max_headlines", 20), 50,
                        )
                        include_keywords = [
                            kw.lower()
                            for kw in settings.get("include_keywords", [])
                        ]
                        exclude_keywords = [
                            kw.lower()
                            for kw in settings.get("exclude_keywords", [])
                        ]
                        break
        except Exception:
            pass

        qs = NewsHeadline.objects.all().order_by("-published_at")

        if include_keywords:
            from django.db.models import Q

            q = Q()
            for kw in include_keywords:
                q |= Q(title__icontains=kw) | Q(summary__icontains=kw)
            qs = qs.filter(q)

        if exclude_keywords:
            from django.db.models import Q

            q = Q()
            for kw in exclude_keywords:
                q |= Q(title__icontains=kw) | Q(summary__icontains=kw)
            qs = qs.exclude(q)

        headlines = qs[:max_headlines]
        serializer = NewsHeadlineSerializer(headlines, many=True)
        return Response(serializer.data)


class DashboardView(APIView):
    """GET/PATCH /api/dashboard/ -- returns or updates dashboard config.

    In Phase 6.1 (single-user), always uses the first superuser's dashboard.
    """

    def _get_dashboard(self):
        user = User.objects.filter(is_superuser=True).first()
        if user is None:
            return None
        dashboard, _created = UserDashboard.objects.get_or_create(
            user=user,
            defaults={"widget_layout": []},
        )
        return dashboard

    def get(self, request):
        dashboard = self._get_dashboard()
        if dashboard is None:
            return Response(
                {"detail": "No dashboard configured. Run seed_data first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = UserDashboardSerializer(dashboard)
        return Response(serializer.data)

    def patch(self, request):
        dashboard = self._get_dashboard()
        if dashboard is None:
            return Response(
                {"detail": "No dashboard configured. Run seed_data first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = UserDashboardSerializer(dashboard, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class GlucoseView(APIView):
    """GET /api/glucose/ -- returns latest glucose reading + recent history."""

    def get(self, request: object) -> Response:
        from datetime import timedelta as td

        user = User.objects.filter(is_superuser=True).first()
        if user is None:
            return Response(
                {"detail": "No user configured."},
                status=status.HTTP_404_NOT_FOUND,
            )

        readings = GlucoseReading.objects.filter(user=user).order_by(
            "-recorded_at",
        )
        if not readings.exists():
            return Response(
                {"detail": "No glucose data available yet."},
                status=status.HTTP_404_NOT_FOUND,
            )

        latest = readings.first()
        cutoff = latest.recorded_at - td(hours=3)
        history = readings.filter(recorded_at__gte=cutoff)

        return Response({
            "current": GlucoseReadingSerializer(latest).data,
            "history": GlucoseReadingSerializer(history, many=True).data,
        })


class NetworkView(APIView):
    """GET /api/network/ -- per-target status and latency history, and Wi-Fi node swaps."""

    def get(self, request: object) -> Response:
        from .services.network import (
            ROAM_FLAPPING_PER_HOUR,
            ROAM_RECENT_S,
            WIFI_DEVICES,
            probe_status,
            wifi_roams,
            worst_status,
        )

        now = datetime.now(tz=timezone.utc)
        probes = list(
            NetworkProbe.objects.filter(checked_at__gte=now - timedelta(hours=1)).order_by("checked_at")
        )
        if not probes:
            return Response(
                {"detail": "No network data yet."},
                status=status.HTTP_404_NOT_FOUND,
            )

        by_target: dict[str, list[NetworkProbe]] = {}
        for p in probes:
            by_target.setdefault(p.target, []).append(p)

        recent_cutoff = now - timedelta(minutes=5)
        targets = []
        for key, rows in by_target.items():
            latest = rows[-1]
            recent = [r for r in rows if r.checked_at >= recent_cutoff] or [latest]
            targets.append({
                "target": key,
                "label": latest.label,
                "kind": latest.kind,
                "status": worst_status(
                    [probe_status(r.kind, r.rtt_ms, r.loss_pct, r.dns_ms) for r in recent]
                ),
                "rtt_ms": latest.rtt_ms,
                "loss_pct": latest.loss_pct,
                "dns_ms": latest.dns_ms,
                "checked_at": latest.checked_at,
                "history": [
                    {"rtt_ms": r.rtt_ms, "loss_pct": r.loss_pct} for r in rows
                ],
            })
        targets.sort(key=lambda t: (t["kind"] != "lan", t["target"]))

        wifi = []
        for key, device in WIFI_DEVICES.items():
            rows = [r for r in by_target.get(key, []) if r.wifi_node]
            if not rows:
                continue
            roams = wifi_roams([(r.checked_at, r.wifi_node) for r in rows])
            wifi.append({
                "target": key,
                "device": device,
                "node": rows[-1].wifi_node,
                "signal": rows[-1].wifi_signal,
                "roams": roams,
                "roam_count_hour": len(roams),
                "recent_roam": bool(roams) and (now - roams[-1]["at"]).total_seconds() <= ROAM_RECENT_S,
                "flapping": len(roams) >= ROAM_FLAPPING_PER_HOUR,
            })

        return Response({"targets": targets, "wifi": wifi})


class NetworkHistoryView(APIView):
    """GET /api/network/history/?hours=24 -- bucketed averages per target, for charts."""

    BUCKET_MINUTES = {24: 5, 168: 30}

    def get(self, request: object) -> Response:
        try:
            hours = int(request.query_params.get("hours", 24))
        except ValueError:
            hours = 24
        if hours not in self.BUCKET_MINUTES:
            hours = 24
        bucket_s = self.BUCKET_MINUTES[hours] * 60
        now = datetime.now(tz=timezone.utc)
        start = now - timedelta(hours=hours)
        n = int((now - start).total_seconds() // bucket_s) + 1

        sums: dict[str, list] = {}
        labels: dict[str, tuple[str, str]] = {}
        rows = NetworkProbe.objects.filter(checked_at__gte=start).values_list(
            "target", "label", "kind", "checked_at", "rtt_ms", "loss_pct", "router_cpu",
        )
        for target, label, kind, at, rtt, loss, cpu in rows.iterator():
            labels[target] = (label, kind)
            i = int((at - start).total_seconds() // bucket_s)
            # Per bucket: rtt sum, rtt count, worst loss, cpu sum, cpu count.
            b = sums.setdefault(target, [[0.0, 0, None, 0, 0] for _ in range(n)])[i]
            if rtt is not None:
                b[0] += rtt
                b[1] += 1
            b[2] = loss if b[2] is None else max(b[2], loss)
            if cpu is not None:
                b[3] += cpu
                b[4] += 1

        def avg(total: float, count: int) -> float | None:
            return round(total / count, 1) if count else None

        series = [
            {
                "target": t,
                "label": labels[t][0],
                "kind": labels[t][1],
                "rtt_ms": [avg(b[0], b[1]) for b in buckets],
                "loss_pct": [b[2] for b in buckets],
            }
            for t, buckets in sums.items()
        ]
        series.sort(key=lambda s: (s["kind"] != "lan", s["target"]))
        router = sums.get("router")
        return Response({
            "hours": hours,
            "bucket_minutes": bucket_s // 60,
            "start": start,
            "series": series,
            "router_cpu": [avg(b[3], b[4]) for b in router] if router else [],
        })


class NetworkExportView(APIView):
    """GET /api/network/export.csv?days=7 -- one row per check, one column per measurement."""

    def get(self, request: object) -> HttpResponse:
        import csv
        import io

        import os
        from zoneinfo import ZoneInfo

        from .services.network import RETENTION_DAYS, streaming_targets

        # Django sets TZ to its UTC TIME_ZONE, so read the Pi's own zone from disk.
        try:
            local_zone = ZoneInfo(os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1])
        except (IndexError, ValueError, OSError):
            local_zone = timezone.utc

        try:
            days = min(max(int(request.query_params.get("days", 7)), 1), RETENTION_DAYS)
        except ValueError:
            days = 7
        since = datetime.now(tz=timezone.utc) - timedelta(days=days)

        internet = list(streaming_targets())
        targets = ["router", "satellite", "tv", *internet]
        columns = ["checked_at"]
        for t in targets:
            columns += [f"{t}_ms", f"{t}_loss_pct"]
        columns += [f"{t}_dns_ms" for t in internet]
        columns += ["pi_node", "pi_signal", "tv_node", "tv_signal"]

        rows: dict = {}
        for p in NetworkProbe.objects.filter(checked_at__gte=since).order_by("checked_at"):
            row = rows.setdefault(p.checked_at, {
                "checked_at": p.checked_at.astimezone(local_zone).strftime("%Y-%m-%d %H:%M:%S"),
            })
            row[f"{p.target}_ms"] = p.rtt_ms
            row[f"{p.target}_loss_pct"] = p.loss_pct
            if p.dns_ms is not None:
                row[f"{p.target}_dns_ms"] = p.dns_ms
            if p.target == "router":
                row.update(pi_node=p.wifi_node, pi_signal=p.wifi_signal)
            elif p.target == "tv":
                row.update(tv_node=p.wifi_node, tv_signal=p.wifi_signal)

        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows.values())
        response = HttpResponse(out.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="network-{days}d.csv"'
        return response


class GeocodeView(APIView):
    """GET /api/geocode/?q=hobart -- search cities by name."""

    def get(self, request):
        query = request.query_params.get("q", "").strip()
        if len(query) < 2:
            return Response([])

        from .services.geocode import search_locations

        results = search_locations(query)
        return Response(results)


class WeatherLocationView(APIView):
    """POST /api/weather/location/ -- update weather location and fetch new data.

    Expects: {"latitude": float, "longitude": float, "location_name": str}
    """

    def post(self, request):
        from .serializers import WeatherLocationSerializer

        serializer = WeatherLocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lat = serializer.validated_data["latitude"]
        lon = serializer.validated_data["longitude"]
        location_name = serializer.validated_data["location_name"]

        # Update dashboard config
        user = User.objects.filter(is_superuser=True).first()
        if not user:
            return Response(
                {"detail": "No user configured."},
                status=status.HTTP_404_NOT_FOUND,
            )

        dashboard, _ = UserDashboard.objects.get_or_create(
            user=user, defaults={"widget_layout": []}
        )

        # Find or create weather widget in layout
        found = False
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "weather":
                widget["settings"]["latitude"] = lat
                widget["settings"]["longitude"] = lon
                widget["settings"]["location_name"] = location_name
                found = True
                break

        if not found:
            dashboard.widget_layout.append({
                "widget": "weather",
                "enabled": True,
                "position": 1,
                "settings": {
                    "latitude": lat,
                    "longitude": lon,
                    "location_name": location_name,
                    "units": "fahrenheit",
                },
            })

        dashboard.save()

        # Fetch weather for the new location
        from .services.weather import fetch_weather_data

        location_key = f"{round(lat, 2)},{round(lon, 2)}"
        units = "fahrenheit"
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "weather":
                units = widget["settings"].get("units", "fahrenheit")
                break

        try:
            weather_data = fetch_weather_data(lat, lon, units=units)
            WeatherCache.objects.update_or_create(
                location_key=location_key,
                defaults={
                    "latitude": lat,
                    "longitude": lon,
                    **weather_data,
                },
            )
        except Exception:
            return Response(
                {"detail": "Location updated but weather fetch failed."},
                status=status.HTTP_202_ACCEPTED,
            )

        return Response({"detail": "Location updated.", "location_key": location_key})


@method_decorator(ensure_csrf_cookie, name="dispatch")
class AuthStatusView(APIView):
    """GET /api/auth/status/ -- return current auth state."""

    def get(self, request: object) -> Response:
        if not request.user.is_authenticated:
            return Response({"authenticated": False})

        from allauth.socialaccount.models import SocialAccount, SocialToken

        google_account = (
            SocialAccount.objects.filter(
                user=request.user, provider="google"
            ).first()
        )

        data: dict = {
            "authenticated": True,
            "username": request.user.username,
            "email": request.user.email,
        }

        if google_account:
            data["google_connected"] = True
            data["google_email"] = google_account.extra_data.get("email", "")
            token = SocialToken.objects.filter(
                account=google_account
            ).first()
            data["has_refresh_token"] = bool(
                token and token.token_secret
            )
        else:
            data["google_connected"] = False

        return Response(data)


class GoogleCalendarListView(APIView):
    """GET /api/auth/google/calendars/ -- list user's Google calendars."""

    def get(self, request: object) -> Response:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication required."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from .services.google_api import get_google_credentials

        credentials = get_google_credentials(request.user)
        if credentials is None:
            return Response(
                {"detail": "Google account not connected."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from googleapiclient.discovery import build

        try:
            service = build("calendar", "v3", credentials=credentials)
            result = service.calendarList().list().execute()
            calendars = [
                {
                    "id": cal["id"],
                    "summary": cal.get("summary", ""),
                    "primary": cal.get("primary", False),
                    "background_color": cal.get("backgroundColor", ""),
                }
                for cal in result.get("items", [])
            ]
            return Response(calendars)
        except Exception as exc:
            logger.exception("Failed to list Google calendars")
            return Response(
                {"detail": f"Google API error: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class PhotosPickerCreateView(APIView):
    """POST /api/auth/google/photos/picker/ -- create a Picker session."""

    def post(self, request: object) -> Response:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication required."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from .services.google_api import create_picker_session

        try:
            session = create_picker_session(request.user)
            if session is None:
                return Response(
                    {"detail": "Google account not connected."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(session)
        except Exception as exc:
            logger.exception("Failed to create Photos Picker session")
            return Response(
                {"detail": f"Google API error: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class PhotosPickerPollView(APIView):
    """GET /api/auth/google/photos/picker/<session_id>/ -- poll session status."""

    def get(self, request: object, session_id: str) -> Response:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication required."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from .services.google_api import poll_picker_session

        try:
            result = poll_picker_session(request.user, session_id)
            if result is None:
                return Response(
                    {"detail": "Google account not connected."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response({
                "media_items_set": result.get("mediaItemsSet", False),
            })
        except Exception as exc:
            logger.exception("Failed to poll Picker session")
            return Response(
                {"detail": f"Google API error: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class PhotosPickerMediaView(APIView):
    """GET /api/auth/google/photos/picker/<session_id>/media/ -- get picked photos."""

    def get(self, request: object, session_id: str) -> Response:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication required."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from .services.google_api import (
            fetch_picker_media_items,
            persist_media_items,
        )

        try:
            items = fetch_picker_media_items(request.user, session_id)
            # Download the bytes now so backgrounds survive session expiry.
            items = persist_media_items(request.user, items)
            return Response(items)
        except Exception as exc:
            logger.exception("Failed to fetch Picker media items")
            return Response(
                {"detail": f"Google API error: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class WordOfTheDayView(APIView):
    """GET /api/word-of-the-day/ -- returns today's word based on grade and start date."""

    def get(self, request: object) -> Response:
        import json
        from pathlib import Path

        user = User.objects.filter(is_superuser=True).first()
        if not user or not hasattr(user, "dashboard"):
            return Response(
                {"detail": "No dashboard configured."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Read settings from widget_layout
        grade_level = 1
        start_date_str = None
        for widget in user.dashboard.widget_layout:
            if widget.get("widget") == "wordoftheday":
                settings = widget.get("settings", {})
                grade_level = settings.get("grade_level", 1)
                start_date_str = settings.get("start_date")
                break

        # Load word families data
        data_path = Path(__file__).parent / "data" / "word_families.json"
        with open(data_path) as f:
            word_data = json.load(f)

        grade_key = f"grade_{grade_level}"
        weeks = word_data.get(grade_key, [])
        if not weeks:
            return Response(
                {"detail": f"No data for grade {grade_level}."},
                status=status.HTTP_404_NOT_FOUND,
            )

        date_str = request.query_params.get("date")
        if date_str:
            try:
                today = date.fromisoformat(date_str)
            except ValueError:
                today = date.today()
        else:
            today = date.today()
        weekday = today.weekday()  # 0=Mon, 6=Sun

        # Determine which week we're in
        if start_date_str:
            try:
                start = date.fromisoformat(start_date_str)
            except ValueError:
                start = today
        else:
            # Default: week 1 starts on the first Monday of the current year
            jan1 = date(today.year, 1, 1)
            days_to_monday = (7 - jan1.weekday()) % 7
            start = jan1 + timedelta(days=days_to_monday)

        days_elapsed = (today - start).days
        if days_elapsed < 0:
            days_elapsed = 0

        week_number = (days_elapsed // 7) % len(weeks)
        week_data = weeks[week_number]

        day_index = weekday

        word = week_data["words"][day_index]

        return Response({
            "word": word,
            "pattern": week_data["pattern"],
            "pattern_position": week_data.get("pattern_position", "end"),
            "grade": grade_level,
            "week_number": week_number + 1,
            "day_index": day_index,
        })


class PhotoProxyView(APIView):
    """GET /api/photos/<index>/ -- proxy a cached Google Photos image.

    Streams the image through the backend since Picker API baseUrls
    require authentication and can't be loaded directly in the browser.
    """

    def get(self, request: object, index: int) -> HttpResponse:
        import requests as http_requests

        from .services.google_api import (
            fetch_picker_media_items,
            get_google_credentials,
        )

        user = User.objects.filter(is_superuser=True).first()
        if user is None or not hasattr(user, "dashboard"):
            return Response(
                {"detail": "No dashboard configured."},
                status=status.HTTP_404_NOT_FOUND,
            )

        dashboard = user.dashboard
        photos = []
        session_id = ""
        for widget in dashboard.widget_layout:
            if widget.get("widget") == "photos":
                photos = widget.get("settings", {}).get("cached_media", [])
                session_id = widget.get("settings", {}).get(
                    "picker_session_id", ""
                )
                break

        if index < 0 or index >= len(photos):
            return Response(
                {"detail": "Photo not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Prefer the locally-stored copy — durable across Picker session
        # expiry, token refresh, and re-login, and needs no Google call.
        import os

        from django.conf import settings as dj_settings

        local_path = photos[index].get("local_path")
        if local_path:
            fpath = os.path.join(dj_settings.BACKGROUNDS_DIR, local_path)
            if os.path.exists(fpath) and os.path.getsize(fpath) > 0:
                with open(fpath, "rb") as fh:
                    data = fh.read()
                ctype = "image/png" if local_path.endswith(".png") else "image/jpeg"
                return HttpResponse(
                    data,
                    content_type=ctype,
                    headers={"Cache-Control": "public, max-age=3600"},
                )

        from allauth.socialaccount.models import SocialAccount

        google_account = SocialAccount.objects.filter(
            provider="google",
        ).first()
        if not google_account:
            return Response(
                {"detail": "No Google account connected."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        credentials = get_google_credentials(google_account.user)
        if not credentials:
            return Response(
                {"detail": "Google credentials unavailable."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        width = request.query_params.get("w", "1920")
        height = request.query_params.get("h", "1080")
        base_url = photos[index].get("base_url", "")

        # Try cached URL first; if stale (403), refresh from Picker API
        if base_url:
            url = f"{base_url}=w{width}-h{height}"
            resp = http_requests.get(
                url,
                headers={"Authorization": f"Bearer {credentials.token}"},
                timeout=15,
            )
            if resp.status_code == 200:
                return HttpResponse(
                    resp.content,
                    content_type=resp.headers.get("Content-Type", "image/jpeg"),
                    headers={"Cache-Control": "public, max-age=300"},
                )

        # Refresh URLs from Picker API
        if not session_id:
            return Response(
                {"detail": "No picker session."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            fresh = fetch_picker_media_items(google_account.user, session_id)
            if fresh:
                # Update cache in DB
                for widget in dashboard.widget_layout:
                    if widget.get("widget") == "photos":
                        widget["settings"]["cached_media"] = fresh
                        break
                dashboard.save()
                photos = fresh

            if index >= len(photos):
                return Response(
                    {"detail": "Photo not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            base_url = photos[index].get("base_url", "")
            url = f"{base_url}=w{width}-h{height}"
            resp = http_requests.get(
                url,
                headers={"Authorization": f"Bearer {credentials.token}"},
                timeout=15,
            )
            resp.raise_for_status()
            return HttpResponse(
                resp.content,
                content_type=resp.headers.get("Content-Type", "image/jpeg"),
                headers={"Cache-Control": "public, max-age=300"},
            )
        except Exception:
            logger.exception("Failed to proxy photo %d", index)
            return Response(
                {"detail": "Failed to fetch photo."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

    def delete(self, request: object, index: int) -> Response:
        """Remove a single background photo and delete its local file."""
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication required."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from .services.google_api import prune_orphan_backgrounds

        user = User.objects.filter(is_superuser=True).first()
        if user is None or not hasattr(user, "dashboard"):
            return Response(
                {"detail": "No dashboard configured."},
                status=status.HTTP_404_NOT_FOUND,
            )

        dashboard = user.dashboard
        photos_widget = next(
            (w for w in dashboard.widget_layout if w.get("widget") == "photos"),
            None,
        )
        media = (
            photos_widget.get("settings", {}).get("cached_media", [])
            if photos_widget
            else []
        )
        if photos_widget is None or index < 0 or index >= len(media):
            return Response(
                {"detail": "Photo not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        media.pop(index)
        photos_widget["settings"]["cached_media"] = media
        dashboard.save()

        pruned = prune_orphan_backgrounds()
        return Response({"remaining": len(media), "pruned_files": pruned})


class TimerView(APIView):
    """Kitchen timer CRUD.

    GET  /api/timers/          — list active timers (running + ringing)
    POST /api/timers/          — create a timer {duration_seconds, label?}
    POST /api/timers/dismiss/  — dismiss all ringing timers
    DELETE /api/timers/<id>/   — cancel a specific timer
    """

    MAX_ACTIVE = 2

    def get(self, request):
        """Return active timers. Also auto-transition expired running → ringing."""
        now = datetime.now(tz=timezone.utc)
        Timer.objects.filter(
            status=Timer.Status.RUNNING,
            expires_at__lte=now,
        ).update(status=Timer.Status.RINGING)

        active = Timer.objects.filter(
            status__in=[Timer.Status.RUNNING, Timer.Status.RINGING],
        )
        return Response(TimerSerializer(active, many=True).data)

    def post(self, request):
        """Create a new timer."""
        ser = TimerCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        active_count = Timer.objects.filter(
            status__in=[Timer.Status.RUNNING, Timer.Status.RINGING],
        ).count()
        if active_count >= self.MAX_ACTIVE:
            return Response(
                {"detail": f"Maximum {self.MAX_ACTIVE} active timers."},
                status=status.HTTP_409_CONFLICT,
            )

        now = datetime.now(tz=timezone.utc)
        duration = ser.validated_data["duration_seconds"]
        timer = Timer.objects.create(
            label=ser.validated_data["label"],
            duration_seconds=duration,
            expires_at=now + timedelta(seconds=duration),
        )
        return Response(
            TimerSerializer(timer).data,
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request, timer_id=None):
        """Cancel a specific timer."""
        try:
            timer = Timer.objects.get(
                id=timer_id,
                status__in=[Timer.Status.RUNNING, Timer.Status.RINGING],
            )
        except Timer.DoesNotExist:
            return Response(
                {"detail": "Timer not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        timer.status = Timer.Status.CANCELLED
        timer.save(update_fields=["status"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class TimerDismissView(APIView):
    """POST /api/timers/dismiss/ — dismiss all ringing timers."""

    def post(self, request):
        count = Timer.objects.filter(
            status=Timer.Status.RINGING,
        ).update(status=Timer.Status.DISMISSED)
        return Response({"dismissed": count})
