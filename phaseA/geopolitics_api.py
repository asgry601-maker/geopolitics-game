# -*- coding: utf-8 -*-
"""پل JSON بین موتور متن‌محور gameplay و بازی گرافیکی وب (فاز A + آماده‌سازی فاز F).

قوانین:
  * هیچ فایل اصلی پروژه تغییر نمی‌کند؛ این فایل فقط «می‌خواند» و از API بلندقوت
    موتور (load/save/main/init_game/negotiate/announce/...) استفاده می‌کند.
  * سرور فقط روی loopback (127.0.0.1) بالا می‌آید.
  * کلید API هوش مصنوعی فقط در فایل محلی api_key.local (خارج از گیت) می‌ماند
    و هرگز به مرورگر/JavaScript فرستاده نمی‌شود (استاب فاز F همین‌جا خوانده می‌شود).

اجرا:        python geopolitics_api.py
بدون مرورگر: python geopolitics_api.py --no-browser
"""
import io
import json
import os
import re
import shutil
import sys
import threading
import webbrowser
import contextlib
import datetime
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# ---------------------------------------------------------------- کشف دایرکتوری موتور
HERE = os.path.dirname(os.path.abspath(__file__))


def _engine_dir():
    """ترتیب جستجو:
    1) متغیر محیطی GEO_ENGINE_DIR
    2) پوشه engine کنار همین فایل (ZIP مستقل)
    3) همین پوشه (API داخل پوشه بازی)
    4) پوشه بازی کنار همین فایل
    5) پوشه والد (ZIP داخل پوشه بازی استخراج شده)
    6) پوشه والد بازی github (نسخه سندباکس)
    7) پوشه home
    """
    env = os.environ.get("GEO_ENGINE_DIR")
    home = os.path.expanduser("~")
    parent = os.path.dirname(HERE)
    cands = [
        env,
        os.path.join(HERE, "engine"),
        HERE,
        os.path.join(HERE, "github__asgry601-maker__geopolitics-game"),
        parent,
        os.path.join(parent, "github__asgry601-maker__geopolitics-game"),
        os.path.join(home, "geopolitics-game"),
        home,
    ]
    for c in cands:
        if c and os.path.isfile(os.path.join(c, "geopolitics.py")):
            return os.path.abspath(c)
    return None

ENGINE_DIR = _engine_dir()
if ENGINE_DIR is None:
    sys.stderr.write("\u2717 پوشه بازی (حاوی geopolitics.py) پیدا نشد.\n")
    sys.stderr.write("  متغیر محیطی GEO_ENGINE_DIR را روی مسیر بازی تنظیم کن.\n")
    sys.exit(1)
sys.path.insert(0, ENGINE_DIR)

import geopolitics as G  # noqa: E402  (پس از اضافه شدن مسیر)
import ai_manager as AI_MANAGER  # noqa: E402  (مدیر مرکزی هوش مصنوعی)
import ai_context_adapter as AI_CONTEXT_ADAPTER  # noqa: E402
import ai_event_dispatcher as AI_EVENT_DISPATCHER
import ai_scope_guard as AI_SCOPE_GUARD  # noqa: E402

import ai_provider_adapters as AI_PROVIDER_ADAPTERS  # noqa: E402
import provider_resilience as PROVIDER_RESILIENCE  # noqa: E402
import ai_orchestrator as AI_ORCHESTRATOR  # noqa: E402
import ai_response_gateway as AI_RESPONSE_GATEWAY  # noqa: E402
import ai_participation as AI_PARTICIPATION  # noqa: E402

STATE = os.path.join(ENGINE_DIR, "game_state.json")

# ---------------------------------------------------------------- کش state بر اساس mtime
_cache = {"mtime": -1.0, "state": None}
_lock = threading.Lock()


def _log_exc(msg):
    """ثبت خطای کامل در stderr (کنسول سرور) با تاریخ و ساعت."""
    sys.stderr.write("[%s] %s\n%s" % (
        datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        msg, traceback.format_exc()))
    sys.stderr.flush()


def get_state(force=False):
    with _lock:
        try:
            mt = os.path.getmtime(STATE)
        except OSError:
            _cache["mtime"], _cache["state"] = -1.0, None
            return None
        if force or mt != _cache["mtime"] or _cache["state"] is None:
            try:
                _cache["state"] = G.load()
                try:
                    public_context = AI_CONTEXT_ADAPTER.build_public_context(_cache["state"], G)
                    AI_MANAGER.update_shared_context(
                        public_context, source="game_engine_adapter")
                    AI_EVENT_DISPATCHER.dispatch_state_events(_cache["state"])
                    recovery = AI_RESPONSE_GATEWAY.recover_pending_diplomatic_workflows(
                        _cache["state"], G, limit=20)
                    if recovery.get("state_updated"):
                        G.save(_cache["state"])
                        mt = os.path.getmtime(STATE)
                    if recovery.get("recovered"):
                        AI_MANAGER.record_event(
                            "ai_restart_diplomatic_workflows_recovered",
                            detail=str(recovery.get("recovered")))
                except Exception as context_error:
                    AI_MANAGER.record_event(
                        "shared_context_adapter_error",
                        detail=type(context_error).__name__)
            except Exception:
                # ذخیره خراب/ناسازگار → سرور هرگز نمی‌میرد؛ state خالی گزارش می‌شود
                _cache["state"] = None
                _cache["mtime"] = mt
                _log_exc("خواندن game_state.json شکست خورد")
                return None
            _cache["mtime"] = mt
        return dict(_cache["state"])


# ---------------------------------------------------------------- نقشه کشورها
CMAP_PATH = os.path.join(HERE, "data", "country_map.json")
CMAP = {}
try:
    with open(CMAP_PATH, encoding="utf-8") as f:
        CMAP = json.load(f)
except OSError:
    pass


# ---------------------------------------------------------------- پرونده‌های پژوهش سیاسی (مرجع مستقل از شاخص‌های شبیه‌سازی موتور)
POLITICAL_PROFILES_PATH = os.path.join(HERE, "data", "political_profiles.json")
_POL_PROFILE_CACHE = {"mtime": -1.0, "countries": {}}


def political_profile(iso3):
    """پرونده پژوهش‌شده کشور را با کش mtime برمی‌گرداند؛ فقط خواندنی."""
    if not iso3:
        return None
    try:
        mt = os.path.getmtime(POLITICAL_PROFILES_PATH)
        if mt != _POL_PROFILE_CACHE["mtime"]:
            with open(POLITICAL_PROFILES_PATH, encoding="utf-8") as f:
                payload = json.load(f)
            _POL_PROFILE_CACHE["countries"] = payload.get("countries") or {}
            _POL_PROFILE_CACHE["mtime"] = mt
        profile = _POL_PROFILE_CACHE["countries"].get(iso3)
        return dict(profile) if isinstance(profile, dict) else None
    except (OSError, ValueError, TypeError):
        return None

# اطلاعات پایه کشورها؛ کش مستقل از شاخص‌های شبیه‌سازی
COUNTRY_PROFILES_PATH = os.path.join(HERE, "data", "country_profiles.json")
_COUNTRY_PROFILE_CACHE = {"mtime": -1.0, "countries": {}}

def country_profile(iso3):
    if not iso3:
        return None
    try:
        mt = os.path.getmtime(COUNTRY_PROFILES_PATH)
        if mt != _COUNTRY_PROFILE_CACHE['mtime']:
            with open(COUNTRY_PROFILES_PATH, encoding='utf-8') as f:
                payload = json.load(f)
            _COUNTRY_PROFILE_CACHE['countries'] = payload.get('countries') or {}
            _COUNTRY_PROFILE_CACHE['mtime'] = mt
        value = _COUNTRY_PROFILE_CACHE['countries'].get(iso3)
        return dict(value) if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


# پرچم‌های SVG در بسته‌های JSON محلی؛ بدون نیاز به اینترنت در زمان اجرای بازی.
_FLAG_PARTS = ["flag_svgs_part_%d.json" % i for i in range(1, 13)]
_FLAG_CACHE = {"mtimes": None, "flags": {}}


def get_flag_svg(iso3):
    if not iso3 or not re.match(r"^[A-Z]{3}$", iso3):
        return None
    try:
        paths = [os.path.join(HERE, "data", name) for name in _FLAG_PARTS]
        mtimes = tuple(os.path.getmtime(path) if os.path.isfile(path) else None
                       for path in paths)
        if mtimes != _FLAG_CACHE["mtimes"]:
            flags = {}
            for path in paths:
                if os.path.isfile(path):
                    with open(path, encoding="utf-8") as f:
                        flags.update(json.load(f))
            _FLAG_CACHE["flags"] = flags
            _FLAG_CACHE["mtimes"] = mtimes
        return _FLAG_CACHE["flags"].get(iso3)
    except (OSError, ValueError, TypeError):
        return None


def fa_meta(fa_name):
    m = CMAP.get(fa_name) or {}
    return dict(
        en=m.get("en"), lat=m.get("lat"), lon=m.get("lon"), iso3=m.get("iso3"),
        point_only=(m.get("ne") is None),
    )


def mark(s):
    try:
        return os.path.getmtime(STATE)
    except OSError:
        return "none"


# ---------------------------------------------------------------- endpoints
CMD_WHITELIST = {"end", "act", "neg", "decide", "statement", "rank", "status",
                 "dash", "negos", "help"}


def run_engine(argv):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            G.main(argv)
        return dict(ok=True, out=buf.getvalue().strip())
    except SystemExit as e:
        return dict(ok=True, out=(buf.getvalue().strip() or str(e)))
    except Exception as e:  # noqa: BLE001 — گزارش امن، بدون کرش سرور
        return dict(ok=False, out=buf.getvalue().strip(),
                    error="%s: %s" % (type(e).__name__, e))


def api_state(s):
    if s is None:
        return dict(exists=False)
    W = s["world"]
    P = s.get("player", "")
    regions = list(G.REGIONS)
    ridx = dict((r, i) for i, r in enumerate(regions))
    countries = {}
    for n, c in W.items():
        rel = 0
        if n != P:
            try:
                rel = G.get_rel(s, P, n)
            except KeyError:
                rel = 0
        # فرم فشرده: [mil, eco, tech, stab, money, influence, nukes, regionIdx, rel]
        countries[n] = [
            round(c.get("mil", 0), 1), round(c.get("eco", 0), 1),
            round(c.get("tech", 0), 1), round(c.get("stab", 0), 1),
            round(c.get("money", 0), 1), round(c.get("influence", 0), 1),
            c.get("nukes", 0), ridx.get(c.get("region"), -1), rel,
        ]
    wars = [s["at_war"][i:i + 2] for i in range(0, len(s.get("at_war", [])) - 1, 2)]
    return dict(
        exists=True, mark=mark(s), player=P, year=s.get("year"), turn=s.get("turn"),
        day=s.get("day"), game_date=s.get("game_date"),
        hour=s.get("hour", 0), minute=s.get("minute", 0),
        ap=s.get("ap"), over=s.get("over", False),
        countries=countries, regions=regions,
        wars=wars, allies=list(s.get("allies", [])), pacts=list(s.get("pacts", [])),
        pact_records=(s.get("pact_records") or [])[-200:],
        alliance_records=(s.get("alliance_records") or [])[-150:],
        alliance_join_requests=(s.get("alliance_join_requests") or [])[-100:],
        agreement_proposals=(s.get("agreement_proposals") or [])[-150:],
        agreement_history=(s.get("agreement_history") or [])[-100:],
        agreement_sequence=s.get("agreement_sequence", 0),
        conflict_participation_proposals=AI_PARTICIPATION.public_snapshot(s, 100),
        ai_diplomatic_initiatives=AI_PARTICIPATION.public_initiatives_snapshot(s, 50),
        diplomatic_history=(s.get("diplomatic_history") or [])[-100:],
        player_sanctions=s.get("player_sanctions", {}),
        player_sanction_history=(s.get("player_sanction_history") or [])[-50:],
        inbox_messages=(s.get("inbox_messages") or [])[-100:],
        inbox_unread_count=sum(1 for item in (s.get("inbox_messages") or []) if isinstance(item, dict) and item.get("status") == "unread"),
        conversation_sessions=G.public_conversation_session_snapshot(s, P),
        ai_diplomatic_conversations=[dict(item) for item in (s.get("ai_diplomatic_conversations") or [])[-50:] if isinstance(item, dict) and item.get("player_country") == P],
        conversation_sequence=s.get("conversation_sequence", 0),
        calendar_events=(s.get("calendar_events") or [])[-300:],
        calendar_sequence=s.get("calendar_sequence", 0),
        live_ai_active=bool(s.get("live_ai_active", False)),
        eliminated=list(s.get("eliminated", [])),
        iaea_heat=s.get("iaea_heat", 0), un_censures=s.get("un_censures", 0),
        iaea_out=bool(s.get("iaea_out", False)),
        log=(s.get("log") or [])[-6:],
        political_reform_proposals=(s.get("political_reform_proposals") or [])[-20:],
        social_groups=(s.get("social_groups") or {}).get(P, {}),
        legitimacy=s.get("legitimacy", 50.0),
        regime_crisis=s.get("regime_crisis"),
        game_events=(s.get("game_events") or [])[-50:],
        event_sequence=s.get("event_sequence", 0),
        political_history=(s.get("political_history") or [])[-10:],
        technology_history=(s.get("technology_history") or [])[-50:],
        hidden=True,
    )


def api_country(s, name):
    if s is None:
        return dict(ok=False, error="بازی\u200cای ساخته نشده.")
    if name not in s["world"]:
        found = G.find_name(s, name)
        if found is None:
            return dict(ok=False, error="کشور نامعلوم: " + name)
        name = found
    W = s["world"]; P = s["player"]; c = W[name]
    meta = fa_meta(name)
    rel = None if name == P else G.get_rel(s, P, name)
    tags = []
    if name == P:
        tags.append("کشور شما")
    if name in s.get("allies", []):
        tags.append("🤝 متحد")
    if name in s.get("pacts", []):
        tags.append("📜 عدم تجاوز")
    if name in s.get("at_war", []):
        tags.append("⚔ در جنگ با شما")
    if name in s.get("eliminated", []):
        tags.append("💀 حذف‌شده")
    wars = [s["at_war"][i:i + 2] for i in range(0, len(s.get("at_war", [])) - 1, 2)]
    war_with = sorted({a if b == name else b for a, b in wars if name in (a, b) and a != b})
    ars = s.get("arsenal", {}).get(name, {})
    pol = (s.get("politics") or {}).get(name) or {}
    political_classification = (s.get("political_state") or {}).get(name)
    political_baseline = (s.get("political_baseline_state") or {}).get(name)
    friends, enemies = [], []
    pairs = []
    for o in W:
        if o == name:
            continue
        pairs.append((o, G.get_rel(s, name, o)))
    pairs.sort(key=lambda x: -x[1])
    friends = [(o, r) for o, r in pairs if r > 0][:5]
    enemies = sorted(((o, r) for o, r in pairs if r < 0), key=lambda x: x[1])[:5]
    prx_mine = [px.get("name") or G.proxy_label(px["sponsor"], px["host"])
                for px in s.get("proxies", []) if px["host"] == name]
    # اقتصاد: فقط شاخص‌ها و فرمول‌های واقعاً موجود در موتور؛ بدون جعل GDP یا بودجه تفصیلی.
    income_daily = c.get("eco", 0) * G.INCOME_K * (0.5 if c.get("stab", 0) < 30 else 1.0)
    alive = [n for n in W if n not in s.get("eliminated", [])]
    eco_sorted = sorted(alive, key=lambda n: -W[n].get("eco", 0))
    eco_rank = eco_sorted.index(name) + 1 if name in eco_sorted else None
    economy_top = [dict(name=n, eco=round(W[n].get("eco", 0), 1)) for n in eco_sorted[:5]]
    return dict(
        ok=True, name=name, **meta,
        leader=G.leader(name), rank=G.rank_of(s, name),
        region=c.get("region", ""), trait=c.get("trait", ""),
        mil=round(c.get("mil", 0), 1), eco=round(c.get("eco", 0), 1),
        tech=round(c.get("tech", 0), 1), stab=round(c.get("stab", 0), 1),
        money=round(c.get("money", 0), 1), influence=round(c.get("influence", 0), 1),
        nukes=c.get("nukes", 0), rel=rel, tags=tags, war_with=war_with,
        income_daily=round(income_daily, 2), income_monthly_estimate=round(income_daily * 30, 1),
        economic_rank=eco_rank, economy_top=economy_top,
        arsenal=[("%s× %d" % (k, v)) for k, v in sorted(ars.items(), key=lambda x: -x[1])][:4],
        parties=dict((p, round(v, 1)) for p, v in (pol.get("parties") or {}).items()),
        political_profile=political_profile(meta.get("iso3")),
        political_classification=political_classification,
        political_baseline=political_baseline,
        country_profile=country_profile(meta.get("iso3")),
        press=(pol.get("press") or [])[-4:],
        proxies=prx_mine,
        friends=friends, enemies=enemies,
    )


def read_ai_key():
    """استاب فاز F — کلید فقط همین‌جا (سمت سرور) خوانده می‌شود."""
    path = os.path.join(HERE, "api_key.local")
    try:
        with open(path, encoding="utf-8") as f:
            k = json.load(f)
        return dict(provider=k.get("provider"), key=k.get("key"), model=k.get("model"))
    except OSError:
        return None


def api_chat(s, body):
    who = str(body.get("country", ""))
    text = str(body.get("message", ""))[:400]
    if s is None:
        return dict(ok=False, error="بازی\u200cای ساخته نشده.")
    if who not in s["world"] and G.find_name(s, who) is None:
        return dict(ok=False, error="کشور نامعلوم: " + who)
    # چت زنده فقط برای موضوعات داخل همین بازی است؛ درخواست‌های بیرون از بازی
    # پیش از هرگونه بررسی کلید یا ارسال به ارائه‌دهنده متوقف می‌شوند.
    scope_ok, scope_reason = AI_SCOPE_GUARD.check_player_message(
        text, {"game_active": True, "player_country": who})
    if not scope_ok:
        return dict(ok=False, error="این چت فقط برای موضوعات مربوط به بازی طراحی شده است.")
    cfg = read_ai_key()
    if not cfg or not cfg.get("key"):
        return dict(ok=True, online=False,
                    reply="[هوش مصنوعی آنلاین در فاز F فعال می‌شود] %s در مذاکره متنی "
                          "نسخه فعلی، از منوی «🤝 مذاکره» پاسخ می‌دهد." % who)
    # فاز F: فراخوانی Provider آنلاین با cfg["key"] — هرگز به مرورگر نمی‌رود.
    return dict(ok=True, online=True, reply="(فاز F — اتصال هنوز پیاده\u200cسازی نشده)")


# تصاویر رهبران کشورها؛ نام فایل بر اساس ISO3 و بدون مسیر دلخواه کاربر.
LEADER_DIR = os.path.join(HERE, "assets", "leaders")
_LEADER_RE = re.compile(r"^assets/leaders/([A-Z]{3})\.(jpg|jpeg|png|webp)$")

# ---------------------------------------------------------------- HTTP Handler
STATIC = {}  # بسته آفلاین: مسیر نسبی -> فایل فیزیکی
for rel_path, disk in [
    ("", os.path.join(HERE, "world", "world.html")),
    ("world.html", os.path.join(HERE, "world", "world.html")),
    ("world.js", os.path.join(HERE, "world", "world.js")),
    ("world/globe_d_preview.html", os.path.join(HERE, "world", "globe_d_preview.html")),
    ("world/globe_d_engine.js", os.path.join(HERE, "world", "globe_d_engine.js")),
    ("lib/three.min.js", os.path.join(HERE, "lib", "three.min.js")),
    ("lib/globe.gl.min.js", os.path.join(HERE, "lib", "globe.gl.min.js")),
    ("data/countries.geojson", os.path.join(HERE, "data", "countries.geojson")),
    ("data/country_map.json", os.path.join(HERE, "data", "country_map.json")),
    ("img/earth-dark.jpg", os.path.join(HERE, "img", "earth-dark.jpg")),
    ("img/earth-blue-marble.jpg", os.path.join(HERE, "img", "earth-blue-marble.jpg")),
]:
    STATIC[rel_path] = disk

# فاز B2 — سرو داده‌های استان‌ها (فقط نام‌های تحت الگوی سخت؛ مسیر traversal ممکن نیست)
PROV_DIR = os.path.join(HERE, "data", "provinces")
_PROV_RE = re.compile(r"^data/provinces/((?:index|LICENSES|[A-Z]{3})\.json)$")

CTYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".geojson": "application/json; charset=utf-8",
    ".jpg": "image/jpeg", ".css": "text/css; charset=utf-8", ".ico": "image/x-icon",
}


def _meeting_chat_delivery_summary(meeting_id, responder, message):
    """Return non-sensitive delivery metadata; message text stays in participant chat."""
    message_id = message.get("id") if isinstance(message, dict) else None
    return {
        "type": "meeting_chat_reply",
        "meeting_id": str(meeting_id or "")[:80],
        "country": str(responder or "")[:80],
        "message_id": str(message_id or "")[:120],
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):  # آرام‌سازی لاگ
        sys.stderr.write("  " + (fmt % a) + "\n")

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _serve_static(self, path):
        disk = STATIC.get(path)
        if not disk or not os.path.isfile(disk):
            self._json(dict(error="not found"), 404)
            return
        ext = os.path.splitext(disk)[1].lower()
        with open(disk, "rb") as f:
            data = f.read()
        self._send(200, data, CTYPES.get(ext, "application/octet-stream"))

    def _serve_province(self, name):
        disk = os.path.join(PROV_DIR, name)
        try:
            with open(disk, "rb") as f:
                data = f.read()
        except OSError:
            self._json(dict(error="پرونده استان یافت نشد."), 404)
            return
        self._send(200, data, "application/json; charset=utf-8")

    def _do_get(self):
        u = urlparse(self.path)
        path = u.path.lstrip("/")
        if path == "api/ai/health":
            # فقط فراداده سلامت؛ هیچ کلید، prompt یا پاسخ خامی منتشر نمی‌شود.
            health = AI_MANAGER.health_snapshot()
            health["provider_workers"] = AI_PROVIDER_ADAPTERS.worker_status()
            health["provider_circuits"] = PROVIDER_RESILIENCE.public_status()
            health["workflow_persistence"] = AI_MANAGER.persistence_snapshot()
            health["orchestrator"] = AI_ORCHESTRATOR.status()
            health["adapter_configuration"] = dict(
                (provider, AI_PROVIDER_ADAPTERS.provider_configuration(provider))
                for provider in ("openai", "gemini", "deepseek"))
            self._json(health)
        elif path == "api/ai/events":
            query = parse_qs(u.query)
            try:
                limit = int((query.get("limit") or ["50"])[0])
            except (TypeError, ValueError):
                limit = 50
            limit = max(0, min(100, limit))
            self._json(dict(ok=True, events=AI_MANAGER.recent_events(limit)))
        elif path == "api/ai/contracts":
            # قراردادهای خروجی نقش‌ها؛ بدون اطلاعات محرمانه یا دسترسی تغییردهنده.
            self._json(dict(ok=True, contracts=AI_MANAGER.role_contracts()))
        elif path == "api/ai/requests":
            query = parse_qs(u.query)
            try:
                limit = int((query.get("limit") or ["50"])[0])
            except (TypeError, ValueError):
                limit = 50
            limit = max(0, min(100, limit))
            # فقط فراداده چرخه درخواست؛ متن درخواست و پاسخ نمایش داده نمی‌شود.
            self._json(dict(ok=True, workflow=AI_MANAGER.workflow_snapshot(limit)))
        elif path == "api/ai/dead-letters":
            query = parse_qs(u.query)
            try:
                limit = int((query.get("limit") or ["20"])[0])
            except (TypeError, ValueError):
                limit = 20
            limit = max(0, min(50, limit))
            # فقط فراداده مجاز خطا؛ بدون prompt، پاسخ خام یا اطلاعات اعتبارنامه.
            self._json(dict(ok=True, dead_letters=AI_MANAGER.dead_letter_snapshot(limit)))
        elif path == "api/ai/context":
            query = parse_qs(u.query)
            provider = (query.get("provider") or [""])[0]
            role = (query.get("role") or [None])[0]
            if not provider:
                self._json(dict(ok=False, error="provider_required"), 400)
            else:
                context = AI_MANAGER.provider_context(provider, role)
                if context is None:
                    self._json(dict(ok=False, error="provider_or_role_not_allowed"), 403)
                else:
                    self._json(dict(ok=True, result=context))
        elif path == "api/ai/chat/result":
            query = parse_qs(u.query)
            request_id = (query.get("request_id") or [""])[0].strip()
            if not request_id or len(request_id) > 80:
                self._json(dict(ok=False, error="request_id_required"), 400)
                return
            workflow = AI_MANAGER.get_workflow_request(request_id)
            if (workflow is None
                    or workflow.get("sender") != "game_engine"
                    or workflow.get("sender_role") != "game_runtime"
                    or workflow.get("recipient") != "deepseek"
                    or workflow.get("recipient_role") != "player_chat"):
                self._json(dict(ok=False, error="chat_request_not_found"), 404)
                return
            staged = AI_RESPONSE_GATEWAY.get_staged_response(request_id)
            if staged is not None:
                self._json(dict(ok=True, status="ready",
                                response=staged.get("content", {})))
            elif workflow.get("status") in ("queued", "processing"):
                self._json(dict(ok=True, status=workflow.get("status")))
            else:
                self._json(dict(ok=False, status=workflow.get("status"),
                                error="chat_request_not_completed"), 200)
        elif path == "api/ai/context/status":
            self._json(dict(ok=True, context=AI_MANAGER.shared_context_snapshot()))
        elif path == "api/conflict-participation/invitations":
            # فقط پیشنهادهای تأییدشده از مسیر DeepSeek/diplomacy بررسی می‌شوند.
            # پاسخ‌های عادی دیپلماسی برای مصرف‌کننده خودشان دست‌نخورده می‌مانند.
            state = get_state()
            if state is None:
                self._json(dict(ok=False, error="active_game_required"), 404)
                return
            try:
                candidates = AI_RESPONSE_GATEWAY.pending_diplomacy_participation_responses(20)
                created = []
                ignored = 0
                with _lock:
                    current = G.load()
                    for staged in candidates:
                        request_id = staged.get("request_id")
                        workflow = AI_MANAGER.get_workflow_request(request_id)
                        identity_ok = (
                            isinstance(workflow, dict)
                            and workflow.get("request_id") == request_id
                            and workflow.get("sender") == "game_engine"
                            and workflow.get("sender_role") == "game_runtime"
                            and workflow.get("recipient") == "deepseek"
                            and workflow.get("recipient_role") == "diplomacy"
                            and workflow.get("status") == "completed"
                            and staged.get("provider") == "deepseek"
                            and staged.get("role") == "diplomacy"
                        )
                        if not identity_ok:
                            AI_MANAGER.record_event(
                                "ai_participation_response_rejected",
                                provider="deepseek", detail="workflow_identity_mismatch")
                            AI_RESPONSE_GATEWAY.mark_staged_response_delivered(
                                request_id, "diplomacy_ui")
                            ignored += 1
                            continue
                        try:
                            content = staged.get("content")
                            task_meta = workflow.get("task_metadata") or {}
                            if task_meta.get("task") == "meeting_chat_turn":
                                meeting_id = task_meta.get("meeting_id")
                                responder = task_meta.get("responding_country")
                                reply_to = task_meta.get("in_reply_to_message_id")
                                if (not isinstance(content, dict)
                                        or content.get("meeting_id") != meeting_id
                                        or content.get("responding_country") != responder
                                        or content.get("in_reply_to_message_id") != reply_to
                                        or not isinstance(content.get("reply"), str)
                                        or not content.get("reply").strip()
                                        or len(content.get("reply")) > 2000):
                                    raise ValueError("meeting_chat_reply_payload_mismatch")
                                session = G.get_conversation_session(current, meeting_id)
                                if (not session
                                        or session.get("meeting_status") != "due"
                                        or not session.get("chat_enabled")
                                        or not current.get("live_ai_active")
                                        or responder == current.get("player")
                                        or responder not in (session.get("participants") or [])):
                                    raise ValueError("meeting_chat_no_longer_eligible")
                                if not G.is_current_player_chat_message(
                                        session, reply_to, current.get("player")):
                                    raise ValueError("meeting_chat_player_message_changed")
                                messages = session.get("messages") or []
                                if not isinstance(messages, list):
                                    raise ValueError("meeting_chat_messages_invalid")
                                if any(isinstance(item, dict)
                                       and item.get("ai_request_id") == request_id
                                       for item in messages):
                                    AI_RESPONSE_GATEWAY.mark_staged_response_delivered(
                                        request_id, "diplomacy_ui")
                                    continue
                                result = G.append_conversation_message(
                                    current, meeting_id, responder, content.get("reply"))
                                result["message"]["ai_request_id"] = request_id
                                result["message"]["in_reply_to_message_id"] = reply_to
                                # This sync endpoint is not a participant-scoped
                                # chat read. Return metadata only; the message body is
                                # available solely through api/conversations/chat.
                                created.append(_meeting_chat_delivery_summary(
                                    meeting_id, responder, result.get("message")))
                                AI_MANAGER.record_event(
                                    "ai_meeting_chat_reply_recorded",
                                    provider="deepseek", detail=str(responder)[:80])
                            elif (isinstance(content, dict)
                                    and content.get("initiating_country")):
                                task_meta = workflow.get("task_metadata") or {}
                                if (task_meta.get("task") != "proactive_diplomatic_initiative"
                                        or task_meta.get("initiating_country")
                                        != content.get("initiating_country")
                                        or task_meta.get("counterpart")
                                        != content.get("counterpart")):
                                    raise ValueError("proactive_initiative_identity_mismatch")
                                result = AI_PARTICIPATION.create_ai_diplomatic_initiative(
                                    current, content)
                                if result.get("initiative"):
                                    created.append(result.get("initiative"))
                                    AI_MANAGER.record_event(
                                        "ai_proactive_diplomatic_offer_recorded",
                                        provider="deepseek",
                                        detail=str(content.get("initiating_country"))[:80])
                                else:
                                    AI_MANAGER.record_event(
                                        "ai_proactive_diplomacy_no_offer",
                                        provider="deepseek",
                                        detail=str(content.get("initiating_country"))[:80])
                            elif (isinstance(content, dict)
                                    and content.get("proposal_id")):
                                task_meta = workflow.get("task_metadata") or {}
                                if (task_meta.get("task") != "independent_agreement_review"
                                        or task_meta.get("proposal_id") != content.get("proposal_id")
                                        or task_meta.get("reviewing_country") != content.get("reviewing_country")
                                        or task_meta.get("requesting_country") != content.get("counterpart")):
                                    raise ValueError("independent_agreement_identity_mismatch")
                                result = G.record_ai_agreement_decision(
                                    current, content.get("proposal_id"),
                                    content.get("reviewing_country"),
                                    content.get("agreement_decision"),
                                    content.get("decision_summary", ""),
                                    requesting_country=content.get("counterpart"))
                                if not result.get("duplicate"):
                                    created.append(result.get("proposal"))
                                AI_MANAGER.record_event(
                                    "ai_agreement_review_recorded", provider="deepseek",
                                    detail=str(content.get("reviewing_country"))[:80])
                            elif (isinstance(content, dict)
                                    and content.get("meeting_id")):
                                task_meta = workflow.get("task_metadata") or {}
                                if (task_meta.get("task") != "independent_meeting_review"
                                        or task_meta.get("meeting_id") != content.get("meeting_id")
                                        or task_meta.get("reviewing_country") != content.get("reviewing_country")
                                        or task_meta.get("requesting_country") != content.get("counterpart")):
                                    raise ValueError("independent_meeting_identity_mismatch")
                                result = G.decide_conversation_meeting(
                                    current, content.get("meeting_id"),
                                    content.get("meeting_decision"),
                                    actor_country=content.get("reviewing_country"))
                                if not result.get("duplicate"):
                                    created.append({"meeting_id": content.get("meeting_id"),
                                                    "country": content.get("reviewing_country"),
                                                    "decision": content.get("meeting_decision")})
                                AI_MANAGER.record_event(
                                    "ai_meeting_review_recorded", provider="deepseek",
                                    detail=str(content.get("reviewing_country"))[:80])
                            elif (isinstance(content, dict)
                                    and content.get("invitation_id")):
                                task_meta = workflow.get("task_metadata") or {}
                                if (task_meta.get("task") != "independent_diplomatic_review"
                                        or task_meta.get("invitation_id")
                                        != content.get("invitation_id")
                                        or task_meta.get("reviewing_country")
                                        != content.get("reviewing_country")
                                        or task_meta.get("requesting_country")
                                        != content.get("counterpart")):
                                    raise ValueError("independent_review_identity_mismatch")
                                result = AI_PARTICIPATION.record_ai_review_decision(
                                    current,
                                    content.get("invitation_id"),
                                    content.get("reviewing_country"),
                                    content.get("participation_decision"),
                                    content.get("decision_summary", ""),
                                    requesting_country=content.get("counterpart"))
                                if not result.get("duplicate"):
                                    created.append(result.get("proposal"))
                                AI_MANAGER.record_event(
                                    "ai_country_review_recorded",
                                    provider="deepseek",
                                    detail=str(content.get("reviewing_country"))[:80])
                            else:
                                result = AI_PARTICIPATION.create_ai_invitations_from_diplomacy(
                                    current, content)
                                created.extend(result.get("proposals", []))
                                if result.get("skipped_countries"):
                                    AI_MANAGER.record_event(
                                        "ai_participation_duplicates_skipped",
                                        provider="deepseek",
                                        detail=",".join(result["skipped_countries"])[:200])
                        except ValueError as exc:
                            AI_MANAGER.record_event(
                                "ai_participation_response_ignored",
                                provider="deepseek", detail=str(exc))
                            ignored += 1
                        # Save before marking delivery, so a transient save failure
                        # leaves the staged response available for a later retry.
                        G.save(current)
                        AI_RESPONSE_GATEWAY.mark_staged_response_delivered(
                            request_id, "diplomacy_ui")
                refreshed = get_state(True)
                self._json(dict(
                    ok=True, created=created, ignored=ignored,
                    invitations=AI_PARTICIPATION.public_snapshot(refreshed, 100),
                    proactive_offers=AI_PARTICIPATION.public_initiatives_snapshot(
                        refreshed, 50),
                    state=api_state(refreshed)))
            except Exception as exc:
                self._json(dict(ok=False, error="invitation_sync_failed:%s" %
                                type(exc).__name__), 500)
        elif path == "api/diplomatic-initiatives/chat":
            query = parse_qs(u.query)
            conversation_id = (query.get("conversation_id") or [""])[0].strip()
            if not conversation_id or len(conversation_id) > 80:
                self._json(dict(ok=False, error="conversation_id_required"), 400)
                return
            try:
                with _lock:
                    current = G.load()
                    conversation = AI_PARTICIPATION.public_player_conversation(
                        current, conversation_id)
                    if conversation is None:
                        self._json(dict(ok=False, error="conversation_not_found"), 404)
                        return
                    request_id = conversation.get("pending_request_id")
                    reply_received = False
                    staged = AI_RESPONSE_GATEWAY.get_staged_response(request_id) if request_id else None
                    if staged is not None:
                        workflow = AI_MANAGER.get_workflow_request(request_id)
                        content = staged.get("content") or {}
                        metadata = (workflow or {}).get("task_metadata") or {}
                        common_identity_ok = (
                            isinstance(content, dict)
                            and isinstance(workflow, dict)
                            and workflow.get("request_id") == request_id
                            and workflow.get("sender") == "game_engine"
                            and workflow.get("sender_role") == "game_runtime"
                            and workflow.get("recipient") == "deepseek"
                            and workflow.get("recipient_role") == "diplomacy"
                            and workflow.get("status") == "completed"
                            and content.get("conversation_id") == conversation_id
                            and content.get("counterpart") == conversation.get("player_country")
                            and isinstance(content.get("reply"), str)
                            and bool(content.get("reply").strip())
                            and len(content.get("reply")) <= 4000
                        )
                        if conversation.get("conversation_type") == "conflict_proposal":
                            proposal = next((item for item in current.get("conflict_participation_proposals", [])
                                             if isinstance(item, dict) and item.get("id") == conversation.get("proposal_id")), None)
                            identity_ok = (
                                common_identity_ok
                                and metadata.get("task") == "conflict_proposal_chat_turn"
                                and metadata.get("conversation_id") == conversation_id
                                and metadata.get("proposal_id") == conversation.get("proposal_id")
                                and metadata.get("initiating_country") == conversation.get("ai_country")
                                and metadata.get("counterpart") == conversation.get("player_country")
                                and content.get("proposal_id") == conversation.get("proposal_id")
                                and content.get("initiating_country") == conversation.get("ai_country")
                                and proposal is not None
                                and proposal.get("status") == "pending"
                                and proposal.get("recipient") == conversation.get("player_country")
                                and proposal.get("initiator") == conversation.get("ai_country")
                            )
                        elif conversation.get("conversation_type") == "inbox_message":
                            source_message = next((
                                item for item in current.get("inbox_messages", [])
                                if isinstance(item, dict)
                                and item.get("id") == conversation.get("inbox_message_id")
                            ), None)
                            identity_ok = (
                                common_identity_ok
                                and metadata.get("task") == "inbox_message_chat_turn"
                                and metadata.get("conversation_id") == conversation_id
                                and metadata.get("inbox_message_id") == conversation.get("inbox_message_id")
                                and metadata.get("initiating_country") == conversation.get("ai_country")
                                and metadata.get("counterpart") == conversation.get("player_country")
                                and content.get("inbox_message_id") == conversation.get("inbox_message_id")
                                and content.get("initiating_country") == conversation.get("ai_country")
                                and source_message is not None
                                and source_message.get("sender_country") == conversation.get("ai_country")
                                and source_message.get("response_allowed") is True
                                and source_message.get("message_type") in (
                                    "request", "treaty_offer", "alliance_invite",
                                    "meeting_request", "conversation")
                                and content.get("message_type") == source_message.get("message_type")
                                and content.get("topic") == str(source_message.get("title") or "درخواست دیپلماتیک")[:160]
                            )
                        elif conversation.get("conversation_type") in (None, "initiative"):
                            initiative = next((
                                item for item in current.get("ai_diplomatic_initiatives", [])
                                if isinstance(item, dict)
                                and item.get("id") == conversation.get("initiative_id")
                            ), None)
                            identity_ok = (
                                common_identity_ok
                                and metadata.get("task") == "initiative_chat_turn"
                                and metadata.get("conversation_id") == conversation_id
                                and metadata.get("initiating_country") == conversation.get("ai_country")
                                and metadata.get("counterpart") == conversation.get("player_country")
                                and metadata.get("initiative_id") == conversation.get("initiative_id")
                                and initiative is not None
                                and initiative.get("status") == "pending"
                                and initiative.get("initiator") == conversation.get("ai_country")
                                and initiative.get("recipient") == conversation.get("player_country")
                                and content.get("topic") == initiative.get("topic")
                            )
                        else:
                            identity_ok = False
                        if identity_ok:
                            try:
                                updated = AI_PARTICIPATION.record_ai_chat_reply(
                                    current, conversation_id, request_id,
                                    content.get("reply"))
                                conversation = updated
                                reply_received = True
                            except ValueError:
                                identity_ok = False
                        if not identity_ok:
                            # A completed but malformed/mismatched response is terminal:
                            # release the chat for a retry instead of polling forever.
                            conversation["pending_request_id"] = None
                            conversation["last_error"] = "ai_response_invalid"
                        G.save(current)
                        AI_RESPONSE_GATEWAY.mark_staged_response_delivered(
                            request_id, "diplomacy_ui")
                    elif request_id:
                        workflow = AI_MANAGER.get_workflow_request(request_id)
                        if isinstance(workflow, dict) and workflow.get("status") in (
                                "failed", "expired", "rejected"):
                            conversation["pending_request_id"] = None
                            conversation["last_error"] = "ai_response_failed"
                            G.save(current)
                self._json(dict(ok=True, conversation=conversation,
                                reply_received=reply_received,
                                error=conversation.get("last_error")))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 409)
            except Exception as exc:
                self._json(dict(ok=False, error="chat_sync_failed:%s" %
                                type(exc).__name__), 500)
        elif path == "api/conversations/chat":
            query = parse_qs(u.query)
            conversation_id = (query.get("conversation_id") or [""])[0].strip()
            state = get_state()
            if state is None:
                self._json(dict(ok=False, error="active_game_required"), 404)
            else:
                try:
                    thread = G.get_conversation_messages(
                        state, conversation_id, state.get("player"))
                    self._json(dict(ok=True, conversation=thread))
                except ValueError as exc:
                    self._json(dict(ok=False, error=str(exc)), 404)
        elif path == "api/state":
            self._json(api_state(get_state()))
        elif path == "api/events/catalog":
            self._json(dict(ok=True, activation=G.EVENT_TRIGGER_ACTIVATION,
                            categories=list(G.EVENT_CATEGORIES),
                            triggers=G.get_event_trigger_catalog()))
        elif path == "api/events":
            state = get_state()
            if state is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            query = parse_qs(u.query)
            try:
                limit = int((query.get("limit") or ["50"])[0])
            except (TypeError, ValueError):
                limit = 50
            limit = max(1, min(200, limit))
            include_closed = (query.get("include_closed") or ["0"])[0] in ("1", "true", "yes")
            events = G.get_prioritized_game_events(state, limit=200, include_closed=include_closed)
            category = (query.get("category") or [""])[0].strip()
            status = (query.get("status") or [""])[0].strip()
            country = (query.get("country") or [""])[0].strip()
            if category:
                events = [item for item in events if item.get("category") == category]
            if status:
                events = [item for item in events if item.get("status") == status]
            if country:
                events = [item for item in events if item.get("country") == country]
            self._json(dict(ok=True, count=len(events[:limit]), events=events[:limit],
                            event_sequence=state.get("event_sequence", 0)))
        elif path.startswith("api/events/chain/"):
            state = get_state()
            event_id = path[len("api/events/chain/"):]
            if state is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
            else:
                try:
                    self._json(dict(ok=True, chain=G.get_event_chain(state, event_id)))
                except ValueError as exc:
                    self._json(dict(ok=False, error=str(exc)), 404)
        elif path == "api/country":
            q = parse_qs(u.query)
            s = get_state()
            if s is None:
                self._json(dict(ok=False, error="بازی\u200cای ساخته نشده."))
            else:
                nm = (q.get("name") or [""])[0].strip()
                self._json(api_country(s, nm))
        elif path == "api/version":
            self._json(dict(ok=True, phase="A", engine=ENGINE_DIR, state=STATE))
        elif _PROV_RE.match(path):
            self._serve_province(_PROV_RE.match(path).group(1))
        elif re.match(r"^assets/flags/[A-Z]{3}\.svg$", path):
            iso3 = path.rsplit("/", 1)[-1][:3]
            svg = get_flag_svg(iso3)
            if svg:
                self._send(200, svg.encode("utf-8"), "image/svg+xml; charset=utf-8")
            else:
                self._json(dict(error="پرچم این کشور در بسته محلی یافت نشد."), 404)
        elif _LEADER_RE.match(path):
            match = _LEADER_RE.match(path)
            disk = os.path.join(LEADER_DIR, match.group(1) + "." + match.group(2))
            if os.path.isfile(disk):
                ext = os.path.splitext(disk)[1].lower()
                ctype = {".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp"}[ext]
                with open(disk, "rb") as f:
                    self._send(200, f.read(), ctype)
            else:
                self._json(dict(error="تصویر رهبر هنوز در بسته محلی ثبت نشده است."), 404)
        elif path in STATIC:
            self._serve_static(path)
        else:
            # صفحه اصلی — تجربی: مسیرهای دیگر به صفحه اصلی برمی‌گردند (SPA ساده)
            self._serve_static("")

    def _do_post(self):
        u = urlparse(self.path)
        path = u.path.lstrip("/")
        try:
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln) if ln else b"{}"
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            self._json(dict(ok=False, error="بدنه JSON نامعتبر"), 400)
            return
        s = get_state()
        if path == "api/ai/test":
            provider = str(body.get("provider", "")).strip() if isinstance(body, dict) else ""
            if provider not in ("openai", "gemini", "deepseek"):
                self._json(dict(ok=False, error="provider_not_allowed"), 400)
                return
            try:
                result = AI_PROVIDER_ADAPTERS.test_provider_connection(
                    provider, timeout=15)
                self._json(dict(result, status="online"))
            except AI_PROVIDER_ADAPTERS.ProviderCallError as exc:
                code = 503 if exc.code == "api_key_not_configured" else 502
                self._json(dict(
                    ok=False, provider=provider, status="error",
                    error=exc.code, retryable=exc.retryable), code)
            return
        if path == "api/ai/chat":
            if s is None:
                self._json(dict(ok=False, error="active_game_required"), 404)
                return
            config = AI_PROVIDER_ADAPTERS.provider_configuration("deepseek")
            if not config or not config.get("configured"):
                self._json(dict(ok=False, error="deepseek_not_configured"), 503)
                return
            message = body.get("message") if isinstance(body, dict) else None
            ok, result = AI_RESPONSE_GATEWAY.create_trusted_player_request(
                message, s, G, timeout_seconds=180)
            if not ok:
                self._json(dict(ok=False, error=str(result)[:120]), 400)
                return
            self._json(dict(ok=True, status="queued",
                            request_id=result.get("request_id"),
                            provider="deepseek", role="player_chat"))
            return
        if path == "api/init":
            country = str(body.get("country", "")).strip()
            if not country:
                self._json(dict(ok=False, error="\u0646\u0627\u0645 \u06a9\u0634\u0648\u0631 \u0631\u0627 \u0628\u0641\u0631\u0633\u062a."))
                return
            if s is not None:
                # \u0628\u0627\u0632\u06cc \u0641\u0639\u0627\u0644 \u062f\u0627\u0631\u062f \u2014 \u0628\u062f\u0648\u0646 \u062a\u0623\u06cc\u06cc\u062f \u0635\u0631\u06cc\u062d \u06a9\u0627\u0631\u0628\u0631 \u0647\u06cc\u0686 reset \u0627\u0646\u062c\u0627\u0645 \u0646\u0645\u06cc\u200c\u0634\u0648\u062f
                if str(body.get("confirm", "")) != "\u0628\u0644\u0647":
                    self._json(dict(ok=False, needConfirm=True,
                                    error="\u0628\u0627\u0632\u06cc \u062f\u0631 \u062c\u0631\u06cc\u0627\u0646 \u0627\u0633\u062a. "
                                          "\u0628\u0631\u0627\u06cc \u0634\u0631\u0648\u0639 \u0628\u0627\u0632\u06cc \u062c\u062f\u06cc\u062f\u060c \u062f\u0631 \u067e\u0646\u062c\u0631\u0647 \u062a\u0623\u06cc\u06cc\u062f "
                                          "\u062f\u06a9\u0645\u0647 \u00ab\u0634\u0631\u0648\u0639 \u0628\u0627\u0632\u06cc \u062c\u062f\u06cc\u062f\u00bb \u0631\u0627 \u0628\u0632\u0646."))
                    return
                # \u062d\u0641\u0627\u0638 \u0627\u0632 \u0630\u062e\u06cc\u0631\u0647: \u067e\u0634\u062a\u06cc\u0628\u0627\u0646 game_state.json \u2190 .bak \u0642\u0628\u0644 \u0627\u0632 \u0647\u0631 reset
                bak = STATE + ".bak"
                try:
                    shutil.copyfile(STATE, bak)
                except OSError as e:
                    self._json(dict(ok=False,
                                    error="\u067e\u0634\u062a\u06cc\u0628\u0627\u0646\u200c\u06af\u06cc\u0631\u06cc \u0630\u062e\u06cc\u0631\u0647 \u0642\u0628\u0644\u06cc "
                                          "\u0646\u0627\u0645\u0648\u0641\u0642 \u0628\u0648\u062f\u061b reset \u0627\u0646\u062c\u0627\u0645 \u0646\u0634\u062f: %s" % e))
                    return
                res = run_engine(["reset", country])
                res["backup"] = bak
                res["out"] = ((res.get("out") or "") + "\n" if res.get("out") else "") + (
                    "\U0001f4be \u0627\u0632 \u0630\u062e\u06cc\u0631\u0647 \u06a9\u0646\u0648\u0646\u06cc "
                    "\u067e\u0634\u062a\u06cc\u0628\u0627\u0646 \u06af\u0631\u0641\u062a\u0647 \u0634\u062f: game_state.json.bak")
            else:
                # \u0628\u062f\u0648\u0646 \u0628\u0627\u0632\u06cc \u0641\u0639\u0627\u0644 \u2014 \u0634\u0631\u0648\u0639 \u0645\u0633\u062a\u0642\u06cc\u0645 \u0648 \u0628\u062f\u0648\u0646 \u062a\u0623\u06cc\u06cc\u062f \u0627\u0636\u0627\u0641\u06cc
                res = run_engine(["init", country])
            self._json(dict(res, state=api_state(get_state(True))))
            return
        elif path == "api/conversations/chat":
            if s is None:
                self._json(dict(ok=False, error="active_game_required"), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.append_conversation_message(
                        current, body.get("conversation_id"),
                        current.get("player"), body.get("message"))
                    G.save(current)
                    raw_message = result.get("message") or {}
                    safe_message = {
                        key: raw_message[key]
                        for key in ("id", "sender_country", "body", "date", "sequence")
                        if key in raw_message
                    }
                # Never serialize result["session"]: it contains the full
                # participant thread and private meeting context.
                self._json(dict(ok=True, message=safe_message,
                                state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="conversation_chat_failed:%s" %
                                type(exc).__name__), 500)
        elif path == "api/conversations/prepare":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.prepare_conversation_session(
                        current,
                        body.get("participants"),
                        topic=body.get("topic", "گفت‌وگوی دیپلماتیک"),
                        visibility_mode=body.get("visibility_mode", "public"),
                        negotiation_type=body.get("negotiation_type", "standard"),
                        source=body.get("source", "system"),
                        context=body.get("context"),
                        conversation_id=body.get("conversation_id"),
                        meeting_date=body.get("meeting_date"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در آماده‌سازی نشست گفت‌وگو: %s" % exc), 500)
        elif path == "api/conversations/meeting/reschedule":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.reschedule_conversation_meeting(
                        current, body.get("conversation_id"), body.get("meeting_date"),
                        actor_country=current.get("player"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در تغییر موعد نشست: %s" % exc), 500)
        elif path == "api/conversations/meeting/cancel":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.cancel_conversation_meeting(
                        current, body.get("conversation_id"),
                        actor_country=current.get("player"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در لغو نشست: %s" % exc), 500)
        elif path == "api/conversations/meeting/decision":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.decide_conversation_meeting(
                        current, body.get("conversation_id"), body.get("decision"),
                        actor_country=current.get("player"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در تصمیم نشست: %s" % exc), 500)
        elif path == "api/inbox/read":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    item = G.mark_inbox_message_read(current, body.get("message_id"))
                    G.save(current)
                self._json(dict(ok=True, message=item, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 404)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در به‌روزرسانی پیام: %s" % exc), 500)
        elif path == "api/events/source-review":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.review_game_event_source(
                        current, body.get("event_id"),
                        reviewer=body.get("reviewer", "player"),
                        status=body.get("status", "reviewed"),
                        note=body.get("note", ""))
                    G.save(current)
                self._json(dict(ok=True, source_info=result,
                                state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در بازبینی منشأ رویداد: %s" % exc), 500)
        elif path == "api/political/change":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."))
                return
            changes = body.get("changes")
            try:
                with _lock:
                    current = G.load()
                    result = G.apply_player_political_change(current, changes)
                self._json(dict(result, state=api_state(get_state(True))))
            except Exception as e:
                self._json(dict(ok=False, error="خطا در ثبت طرح اصلاحات: %s" % e), 500)
        elif path == "api/political/cancel":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."))
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.cancel_player_political_reform(current, body.get("proposal_id"))
                self._json(dict(result, state=api_state(get_state(True))))
            except Exception as e:
                self._json(dict(ok=False, error="خطا در لغو طرح اصلاحات: %s" % e), 500)
        elif path == "api/political/review":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."))
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.review_player_political_reform(current, body.get("proposal_id"))
                self._json(dict(result, state=api_state(get_state(True))))
            except Exception as e:
                self._json(dict(ok=False, error="خطا در ارزیابی طرح اصلاحات: %s" % e), 500)
        elif path == "api/political/decision":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."))
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.decide_player_political_reform(
                        current, body.get("proposal_id"), body.get("decision"))
                self._json(dict(result, state=api_state(get_state(True))))
            except Exception as e:
                self._json(dict(ok=False, error="خطا در ثبت تصمیم طرح اصلاحات: %s" % e), 500)
        elif path == "api/time":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای در جریان نیست."))
                return
            minutes = body.get("minutes")
            if minutes not in (300, 1440):
                self._json(dict(ok=False, error="گام زمانی نامعتبر است."), 400)
                return
            try:
                with _lock:
                    current = G.load()
                    G.advance_time(current, minutes)
                state_now = get_state(True)
                self._json(dict(ok=True, out="زمان بازی جلو رفت.", state=api_state(state_now)))
            except Exception as e:
                self._json(dict(ok=False, error="خطا در جلو بردن زمان: %s" % e), 500)
        elif path == "api/technology/upgrade":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.upgrade_player_technology(current)
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ارتقای فناوری: %s" % exc), 500)
        elif path == "api/sanctions/apply":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.apply_player_sanctions(
                        current, body.get("targets"), body.get("categories"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت تحریم‌ها: %s" % exc), 500)
        elif path == "api/sanctions/cancel":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.cancel_player_sanctions(current, body.get("targets"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در لغو تحریم‌ها: %s" % exc), 500)
        elif path == "api/agreements/propose":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.submit_agreement_proposal(
                        current, body.get("kind"), body.get("parties"),
                        body.get("pact_type", "non_aggression"),
                        body.get("alliance_name", ""), body.get("terms"),
                        body.get("conversation_id"))
                    G.save(current)
                    queued_reviews = []
                    for country in result.get("proposal", {}).get("parties", []):
                        if country == current.get("player"):
                            continue
                        try:
                            review_task = AI_PARTICIPATION.build_agreement_review_task(
                                current, result.get("proposal", {}).get("id"), country)
                            review_ok, review_workflow = AI_RESPONSE_GATEWAY.create_internal_request(
                                "deepseek", "diplomacy", current, G,
                                task_input=json.dumps(review_task, ensure_ascii=False,
                                                      separators=(",", ":")),
                                timeout_seconds=180)
                            queued_reviews.append({
                                "country": country, "queued": bool(review_ok),
                                "request_id": (review_workflow.get("request_id")
                                               if review_ok and isinstance(review_workflow, dict)
                                               else None),
                            })
                        except ValueError as review_error:
                            AI_MANAGER.record_event(
                                "ai_agreement_review_queue_failed", provider="deepseek",
                                detail=str(review_error)[:160])
                self._json(dict(result, ai_reviews=queued_reviews,
                                state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت پیشنهاد توافق: %s" % exc), 500)
        elif path == "api/agreements/decision":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.decide_agreement_proposal(
                        current, body.get("proposal_id"), body.get("decision"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت تصمیم توافق: %s" % exc), 500)
        elif path == "api/agreements/pact/cancel":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.cancel_pact_record(current, body.get("agreement_id"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در لغو پیمان: %s" % exc), 500)
        elif path == "api/agreements/alliance/join-request":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.submit_alliance_join_request(current, body.get("alliance_id"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت درخواست عضویت: %s" % exc), 500)
        elif path == "api/agreements/alliance/leave":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = G.leave_alliance(current, body.get("agreement_id"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در خروج از اتحاد: %s" % exc), 500)
        elif path == "api/conflict-participation/request":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = AI_PARTICIPATION.create_invitation(
                        current, current.get("player"), body.get("country"),
                        origin="player")
                    G.save(current)
                    review_task = AI_PARTICIPATION.build_independent_review_task(
                        current, result.get("proposal"))
                    review_ok, review_workflow = AI_RESPONSE_GATEWAY.create_internal_request(
                        "deepseek", "diplomacy", current, G,
                        task_input=json.dumps(
                            review_task, ensure_ascii=False,
                            separators=(",", ":")),
                        timeout_seconds=180)
                    if not review_ok:
                        AI_MANAGER.record_event(
                            "ai_country_review_queue_failed",
                            provider="deepseek", detail=str(review_workflow))
                self._json(dict(
                    result,
                    ai_review_queued=bool(review_ok),
                    ai_review_request_id=(
                        review_workflow.get("request_id")
                        if review_ok and isinstance(review_workflow, dict) else None),
                    state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت درخواست دیپلماتیک: %s" % exc), 500)
        elif path == "api/diplomatic-initiatives/chat":
            if s is None:
                self._json(dict(ok=False, error="active_game_required"), 404)
                return
            try:
                action = body.get("action")
                with _lock:
                    current = G.load()
                    if action == "start":
                        result = AI_PARTICIPATION.start_initiative_conversation(
                            current, body.get("initiative_id"))
                        G.save(current)
                        self._json(dict(result, state=api_state(get_state(True))))
                        return
                    if action == "start_inbox":
                        result = AI_PARTICIPATION.start_inbox_message_conversation(
                            current, body.get("message_id"))
                        G.save(current)
                        self._json(dict(result, state=api_state(get_state(True))))
                        return
                    if action == "start_conflict_proposal":
                        result = AI_PARTICIPATION.start_conflict_proposal_conversation(
                            current, body.get("proposal_id"))
                        G.save(current)
                        self._json(dict(result, state=api_state(get_state(True))))
                        return
                    if action not in ("send", "send_inbox", "send_conflict_proposal"):
                        raise ValueError("invalid_chat_action")
                    config = AI_PROVIDER_ADAPTERS.provider_configuration("deepseek")
                    if not config or not config.get("configured"):
                        self._json(dict(ok=False, error="deepseek_not_configured"), 503)
                        return
                    if action == "send_inbox":
                        task = AI_PARTICIPATION.add_inbox_chat_message(
                            current, body.get("conversation_id"), body.get("message"))
                    elif action == "send_conflict_proposal":
                        task = AI_PARTICIPATION.add_conflict_proposal_chat_message(
                            current, body.get("conversation_id"), body.get("message"))
                    else:
                        task = AI_PARTICIPATION.add_player_chat_message(
                            current, body.get("conversation_id"), body.get("message"))
                    ok, workflow = AI_RESPONSE_GATEWAY.create_internal_request(
                        "deepseek", "diplomacy", current, G,
                        task_input=json.dumps(task, ensure_ascii=False,
                                              separators=(",", ":")),
                        timeout_seconds=180)
                    if not ok:
                        raise ValueError("chat_request_rejected:%s" % workflow)
                    conversation = AI_PARTICIPATION.set_chat_pending_request(
                        current, body.get("conversation_id"),
                        workflow.get("request_id"))
                    G.save(current)
                self._json(dict(ok=True, status="queued",
                                request_id=workflow.get("request_id"),
                                conversation=conversation))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="chat_send_failed:%s" %
                                type(exc).__name__), 500)
        elif path == "api/diplomatic-initiatives/decision":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = AI_PARTICIPATION.decide_ai_diplomatic_initiative(
                        current, body.get("initiative_id"), body.get("decision"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت پاسخ پیشنهاد دیپلماتیک: %s" % exc), 500)
        elif path == "api/conflict-participation/decision":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                with _lock:
                    current = G.load()
                    result = AI_PARTICIPATION.decide_invitation(
                        current, body.get("proposal_id"),
                        current.get("player"), body.get("decision"))
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در ثبت پاسخ دیپلماتیک: %s" % exc), 500)
        elif path == "api/diplomacy/action":
            if s is None:
                self._json(dict(ok=False, error="بازی‌ای ساخته نشده."), 404)
                return
            try:
                action = body.get("action")
                targets = body.get("targets")
                with _lock:
                    current = G.load()
                    result = G.apply_diplomacy_action(current, action, targets)
                    G.save(current)
                self._json(dict(result, state=api_state(get_state(True))))
            except ValueError as exc:
                self._json(dict(ok=False, error=str(exc)), 400)
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در اجرای اقدام دیپلماتیک: %s" % exc), 500)
        elif path == "api/act":
            if s is None:
                self._json(dict(ok=False, error="بازی\u200cای ساخته نشده."))
                return
            argv = body.get("argv") or []
            if not argv or not isinstance(argv, list) or argv[0] not in CMD_WHITELIST:
                self._json(dict(ok=False, error="فرمان مجاز نیست."))
                return
            try:
                with _lock:
                    res = run_engine([str(a) for a in argv])
            except Exception as exc:
                self._json(dict(ok=False, error="خطا در اجرای فرمان: %s" % exc), 500)
                return
            self._json(dict(res, state=api_state(get_state(True))))
        elif path == "api/chat":
            self._json(api_chat(s, body))
        else:
            self._json(dict(ok=False, error="endpoint نامعتبر"), 404)

    # ---------------------------------------------------------------- catch-all:
    # هیچ استثنایی هرگز نباید اتصال را بدون پاسخ ببندد؛ وگرنه مرورگر status=0
    # می‌بیند و فقط «خطای شبکه» عمومی نمایش داده می‌شود.
    def do_GET(self):
        try:
            self._do_get()
        except Exception:  # noqa: BLE001
            self._fatal("GET")

    def do_POST(self):
        try:
            self._do_post()
        except Exception:  # noqa: BLE001
            self._fatal("POST")

    def _fatal(self, what):
        _log_exc("خطای داخلی سرور در " + what)
        try:
            self._json(dict(ok=False,
                            error="خطای داخلی سرور — جزئیات کامل در کنسول سرور ثبت شد"), 500)
        except Exception:  # noqa: BLE001 — پاسخ قبلاً ارسال شده؛ فقط لاگ
            pass


def main():
    port = int(os.environ.get("GEO_PORT", "8731")) if os.environ.get("GEO_PORT") else 8731
    srv = None
    while srv is None:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            port = 0  # پورت آزاد تصادفی
    if port == 0:
        port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    print("\u2714 سرور بازی گرافیکی روی %s (loopback) \u2014 برای توقف: Ctrl+C" % url)
    print("  موتور: %s" % ENGINE_DIR)
    active_ai_workers = AI_PROVIDER_ADAPTERS.start_workers()
    if active_ai_workers:
        print("  AI workers: %s" % ", ".join(active_ai_workers))
    else:
        print("  AI workers: no provider keys configured (idle)")
    orchestrator_started = AI_ORCHESTRATOR.start(get_state, G)
    print("  AI orchestrator: %s" % ("running" if orchestrator_started else "already running / idle"))
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n◼ سرور متوقف شد.")


if __name__ == "__main__":
    main()
