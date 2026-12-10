"""Real-data region search service with transparent area expansion and anti-hallucination guards."""

from __future__ import annotations

import concurrent.futures
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fallback_data import OFFLINE_FALLBACK_REGIONS

USER_AGENT = "NoMissWalkNotes/0.2 (educational-student-project; https://example.invalid/nomiss)"
CACHE_TTL_SECONDS = 600
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

CATEGORIES = ("景點與風景", "在地小吃與美食", "逛街與特色拍照")

# Entries that look like non-tourist civic facilities in Wikipedia geosearch
NON_VISITOR_PATTERNS = (
    "醫院",
    "診所",
    "衛生所",
    "人行陸橋",
    "陸橋",
    "交流道",
    "系統交流道",
    "國民小學",
    "國民中學",
    "高級中學",
    "高級職業學校",
    "短期大學",
    "短期大学",
    "幼兒園",
    "幼稚園",
    "派出所",
    "分駐所",
    "消防隊",
    "納骨塔",
    "公墓",
    "垃圾焚化",
    "變電所",
    "行政區劃",
    "更生院",
    "(台灣)",
    "(臺灣)",
)

CHAIN_PATTERNS = (
    "7-ELEVEN",
    "7-11",
    "全家便利商店",
    "萊爾富",
    "OK便利",
    "清心福全",
    "50嵐",
    "鮮茶道",
    "CoCo都可",
    "麻古茶坊",
    "迷客夏",
    "路易莎",
    "星巴克",
    "麥當勞",
    "肯德基",
    "摩斯漢堡",
    "八方雲集",
)

ALLOWED_OSM_CLASSES = {"amenity", "tourism", "shop", "leisure", "historic"}

STOP_PHRASES = (
    "我想去",
    "想去",
    "要去",
    "打算去",
    "幫我找",
    "幫我查",
    "請問",
    "推薦",
    "有什麼好玩的",
    "有甚麼好玩的",
    "有什麼好吃的",
    "有甚麼好吃的",
    "有什麼可以去的",
    "有甚麼可以去的",
    "可以去哪裡",
    "哪裡可以去",
    "吃小吃",
    "吃美食",
    "吃東西",
    "看風景",
    "逛街",
    "買東西",
    "拍照",
    "好吃",
    "好玩",
    "好逛",
    "好拍",
    "景點",
    "小吃",
    "美食",
    "旅遊",
    "一日遊",
    "半日遊",
    "附近",
    "一帶",
    "地區",
    "的",
    "玩",
)


def parse_chat_query(raw_query: str) -> tuple[str, str | None]:
    """Extract clean region text and optional category intent from chat-style input."""
    text = (raw_query or "").strip()
    if not text:
        return "", None

    intent: str | None = None
    if any(k in text for k in ("小吃", "美食", "吃東西", "好吃", "餐廳")):
        intent = "在地小吃與美食"
    elif any(k in text for k in ("逛街", "買東西", "拍照", "好拍", "好逛", "市集")):
        intent = "逛街與特色拍照"
    elif any(k in text for k in ("景點", "看風景", "風景", "古蹟", "踏青")):
        intent = "景點與風景"

    cleaned = re.sub(r"[，。！？、,.!?/]+", " ", text)
    for phrase in sorted(STOP_PHRASES, key=len, reverse=True):
        cleaned = cleaned.replace(phrase, " ")
    # Strip trailing standalone action verbs left behind (e.g. "吃", "逛", "拍", "看", "玩")
    cleaned = re.sub(r"(?:^|\s)+[吃逛拍看買找玩去]+(?:\s+|$)", " ", cleaned)
    cleaned = re.sub(r"[吃逛拍看買找玩]+$", "", cleaned.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return (cleaned or text), intent


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometers."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _http_get_json(url: str, timeout: float = 7.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt == 0:
                time.sleep(0.9)
                continue
            raise


def geocode_region(region: str, http_get=_http_get_json) -> dict[str, Any] | None:
    """Resolve an arbitrary region string using Photon, Open-Meteo, Wikipedia, and Nominatim fallback."""
    q = urllib.parse.quote(region)
    any_success = False
    place_types = {"city", "town", "village", "district", "suburb", "county", "state", "locality", "administrative", "island"}

    # 1. Primary: Photon (prefer administrative/place results, skip restaurants named after other cities!)
    for cand_q in (region, f"{region[:2]} {region[2:]}" if len(region) >= 4 else region):
        try:
            photon_url = f"https://photon.komoot.io/api/?q={urllib.parse.quote(cand_q)}&limit=8"
            pdata = http_get(photon_url, timeout=7.0)
            any_success = True
            features = pdata.get("features", [])
            ranked = []
            for f in features:
                props = f.get("properties", {})
                osm_key = props.get("osm_key", "")
                ftype = props.get("type", "")
                if osm_key in ("amenity", "shop"):
                    continue
                score = 2 if (osm_key in ("place", "boundary") or ftype in place_types) else 1
                joined_loc = "".join(str(props.get(k) or "") for k in ("name", "city", "county", "state"))
                if len(region) >= 4 and region[:2] in joined_loc:
                    score += 3
                ranked.append((score, f))
            ranked.sort(key=lambda x: x[0], reverse=True)
            if ranked:
                f0 = ranked[0][1]
                props = f0.get("properties", {})
                coords = f0.get("geometry", {}).get("coordinates", [])
                if len(coords) >= 2:
                    parts = [
                        props.get("name"),
                        props.get("city") or props.get("county"),
                        props.get("state"),
                        props.get("country"),
                    ]
                    display = ", ".join([p for p in parts if p]) or region
                    return {
                        "lat": float(coords[1]),
                        "lon": float(coords[0]),
                        "display_name": display,
                        "address": props,
                    }
        except Exception:
            pass

    # 2. Fallback: Open-Meteo Geocoding (great for Taiwanese townships & global cities)
    for cand_q in (region, region[2:] if len(region) >= 4 else region):
        try:
            om_url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(cand_q)}&count=5&language=zh"
            om = http_get(om_url, timeout=7.0)
            any_success = True
            results = om.get("results", [])
            if results:
                best = results[0]
                if len(region) >= 4:
                    prefix = region[:2].replace("台", "臺")
                    for r in results:
                        admin = f"{r.get('admin1','')} {r.get('admin2','')}".replace("台", "臺")
                        if prefix in admin or region[:2] in admin:
                            best = r
                            break
                parts = [best.get("name"), best.get("admin1"), best.get("country")]
                return {
                    "lat": float(best["latitude"]),
                    "lon": float(best["longitude"]),
                    "display_name": ", ".join([p for p in parts if p]) or region,
                    "address": best,
                }
        except Exception:
            pass

    # 3. Fallback: Wikipedia article coordinates
    try:
        wiki_url = f"https://zh.wikipedia.org/w/api.php?action=query&titles={q}&prop=coordinates&format=json"
        wdata = http_get(wiki_url, timeout=7.0)
        any_success = True
        pages = wdata.get("query", {}).get("pages", {})
        for page in pages.values():
            coords = page.get("coordinates", [])
            if coords:
                return {
                    "lat": float(coords[0]["lat"]),
                    "lon": float(coords[0]["lon"]),
                    "display_name": page.get("title", region),
                    "address": {},
                }
    except Exception:
        pass

    # 4. Last fallback: Nominatim (if reachable)
    try:
        nom_url = (
            f"https://nominatim.openstreetmap.org/search"
            f"?q={q}&format=json&limit=3&accept-language=zh-TW&addressdetails=1"
        )
        rows = http_get(nom_url, timeout=7.0)
        any_success = True
        if rows:
            best = rows[0]
            return {
                "lat": float(best["lat"]),
                "lon": float(best["lon"]),
                "display_name": best.get("display_name", region),
                "address": best.get("address", {}),
            }
    except Exception as exc:
        if not any_success:
            raise exc
    return None


def _classify_wiki_title(title: str, extract: str) -> str:
    combined = f"{title} {extract}"
    if any(k in combined for k in ("夜市", "小吃", "餐廳", "美食", "茶樓", "冰店", "市場")):
        return "在地小吃與美食"
    if any(
        k in combined
        for k in ("老街", "商圈", "商店街", "文創", "百貨", "市集", "茶行", "店屋", "街道", "街區", "藝術村", "橋")
    ) or title.endswith("街"):
        return "逛街與特色拍照"
    return "景點與風景"


def _build_tips(category: str, name: str, opening_hours: str = "") -> str:
    if category == "在地小吃與美食":
        base = "實況提醒：知名小吃與老店常有公休日或售完提早打烊，建議避開正餐尖峰並先點右側地圖確認當日營業。"
    elif category == "逛街與特色拍照":
        base = "實況提醒：商圈與街區店家多在午後陸續營業；在老街或住宅巷弄拍照時請留意往來車輛與居民安寧。"
    else:
        base = "實況提醒：戶外景點與古蹟建議留意開放時段、天氣變化與防曬；假日人潮較多，可提早前往較好拍照。"
    if opening_hours:
        return f"{base}（公開資料記載時段：{opening_hours}）"
    return base


def _maps_search_url(name: str, region: str) -> str:
    query = f"{name} {region}".strip()
    return f"https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(query)}"


def fetch_wiki_spots(
    lat: float,
    lon: float,
    region: str,
    http_get=_http_get_json,
) -> tuple[list[dict[str, Any]], bool, int]:
    """Fetch well-known landmarks from zh.wikipedia.org, expanding radius up to 9.5km if sparse."""
    radii = (2500, 9500)
    used_radius = 2500
    expanded = False
    collected: dict[int, dict[str, Any]] = {}

    for rad in radii:
        used_radius = rad
        if rad > 2500:
            expanded = True
        url = (
            "https://zh.wikipedia.org/w/api.php"
            f"?action=query&list=geosearch&gscoord={lat}|{lon}"
            f"&gsradius={rad}&gslimit=15&format=json"
        )
        try:
            data = http_get(url, timeout=7.0)
        except Exception:
            continue
        geo_items = data.get("query", {}).get("geosearch", [])
        for g in geo_items:
            title = g.get("title", "")
            if not title or any(p in title for p in NON_VISITOR_PATTERNS):
                continue
            glat, glon = float(g["lat"]), float(g["lon"])
            actual_km = round(haversine_km(lat, lon, glat, glon), 2)
            if actual_km > 12.0:
                continue
            pageid = g["pageid"]
            if pageid not in collected:
                collected[pageid] = {
                    "pageid": pageid,
                    "title": title,
                    "lat": glat,
                    "lon": glon,
                    "dist_km": actual_km,
                    "from_expanded": rad > 2500 or actual_km > 3.5,
                }
        if len(collected) >= 5:
            break

    if not collected:
        return [], expanded, used_radius

    pageids = "|".join(str(pid) for pid in list(collected.keys())[:10])
    detail_url = (
        "https://zh.wikipedia.org/w/api.php"
        f"?action=query&pageids={pageids}&prop=extracts|info"
        "&exintro=1&explaintext=1&exsentences=2&inprop=url&format=json"
    )
    try:
        details = http_get(detail_url, timeout=7.0).get("query", {}).get("pages", {})
    except Exception:
        details = {}

    results: list[dict[str, Any]] = []
    for pid, meta in list(collected.items())[:10]:
        page = details.get(str(pid), {})
        extract = re.sub(r"\s+", " ", page.get("extract", "")).strip()
        if len(extract) > 120:
            extract = extract[:117] + "..."
        title = meta["title"]
        cat = _classify_wiki_title(title, extract)
        dist_km = meta["dist_km"]
        is_exp = meta["from_expanded"] or dist_km > 3.5
        results.append(
            {
                "id": f"wiki-{pid}",
                "name": title,
                "category": cat,
                "summary": extract or f"位於 {region} 一帶的維基百科收錄知名地點。",
                "source": "中文維基百科（地標收錄）",
                "source_url": page.get(
                    "fullurl",
                    f"https://zh.wikipedia.org/wiki/{urllib.parse.quote(title)}",
                ),
                "hours_status": "unverified",
                "hours_text": "公開百科未列即時公休，請出發前點右側地圖確認最新開放時間",
                "maps_url": _maps_search_url(title, region),
                "tips": _build_tips(cat, title),
                "is_expanded": is_exp,
                "distance_km": dist_km,
                "area_label": f"周邊約 {dist_km:.1f} km 補充" if is_exp else "原查詢地區",
            }
        )
    return results, expanded, used_radius


def fetch_osm_pois(
    lat: float,
    lon: float,
    region: str,
    http_get=_http_get_json,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch food/snack and shopping/photo POIs from Photon OSM + optional Nominatim fallback."""
    seen_names: set[str] = set()
    items: list[dict[str, Any]] = []
    expanded_used = False

    # Short keyword fallback for compounds like "南投鹿谷" -> "鹿谷", "京都嵐山" -> "嵐山"
    short_region = region[-2:] if len(region) >= 4 else region
    skip_osm_values = {"hotel", "hostel", "guest_house", "motel", "camp_site", "apartment"}

    def _add_photon_feature(f: dict[str, Any], cat: str) -> None:
        props = f.get("properties", {})
        coords = f.get("geometry", {}).get("coordinates", [])
        if len(coords) < 2:
            return
        osm_val = (props.get("osm_value") or "").lower()
        if osm_val in skip_osm_values:
            return
        name = (props.get("name") or "").strip()
        if not name or len(name) <= 1:
            return
        if any(chain.lower() in name.lower() for chain in CHAIN_PATTERNS):
            return
        flon, flat = float(coords[0]), float(coords[1])
        dist_km = round(haversine_km(lat, lon, flat, flon), 2)
        if dist_km > 12.0:
            return
        if name in seen_names:
            return
        seen_names.add(name)

        loc_parts = [props.get("city") or props.get("county"), props.get("street"), props.get("state")]
        loc_str = " ".join([p for p in loc_parts if p]) or region
        is_exp = dist_km > 3.5
        if is_exp:
            nonlocal expanded_used
            expanded_used = True

        osm_type_map = {"N": "node", "W": "way", "R": "relation"}
        otype = osm_type_map.get(props.get("osm_type", "N"), "node")
        oid = props.get("osm_id", "")
        items.append(
            {
                "id": f"osm-{oid or abs(hash(name))}",
                "name": name,
                "category": cat,
                "summary": f"地點：{loc_str}｜標籤：{osm_val or props.get('osm_key', 'POI')}",
                "source": "OpenStreetMap 公開圖資（Photon）",
                "source_url": f"https://www.openstreetmap.org/{otype}/{oid}",
                "hours_status": "unverified",
                "hours_text": "公開圖資未列營業時間，出發前請務必點右側地圖確認",
                "maps_url": _maps_search_url(name, region),
                "tips": _build_tips(cat, name),
                "is_expanded": is_exp,
                "distance_km": dist_km,
                "area_label": f"周邊約 {dist_km:.1f} km 補充" if is_exp else "原查詢地區",
            }
        )

    # 1. Photon keyword + osm_tag queries anchored by lat/lon
    photon_queries = [
        (short_region, "amenity:restaurant", "在地小吃與美食", False),
        (short_region, "shop", "逛街與特色拍照", False),
        (short_region, "tourism", "逛街與特色拍照", False),
        ("咖啡", "amenity:cafe", "逛街與特色拍照", True),
        ("店", "amenity:restaurant", "在地小吃與美食", True),
    ]
    d_box = 0.06
    bbox = f"{lon - d_box},{lat - d_box},{lon + d_box},{lat + d_box}"

    for q_kw, tag, cat, use_bbox in photon_queries:
        u = (
            f"https://photon.komoot.io/api/?q={urllib.parse.quote(q_kw)}"
            f"&osm_tag={urllib.parse.quote(tag)}&lat={lat}&lon={lon}&limit=6"
        )
        if use_bbox:
            u += f"&bbox={bbox}"
        try:
            data = http_get(u, timeout=6.0)
            for feat in data.get("features", []):
                _add_photon_feature(feat, cat)
        except Exception:
            continue

    # 2. Optional Nominatim backup only if Photon returned < 3 POIs
    if len(items) < 3:
        viewbox = f"{lon - 0.04},{lat + 0.04},{lon + 0.04},{lat - 0.04}"
        for kw, cat in (("restaurant", "在地小吃與美食"), ("shop", "逛街與特色拍照")):
            u = (
                "https://nominatim.openstreetmap.org/search"
                f"?q={urllib.parse.quote(kw)}&format=json&limit=5&bounded=1"
                f"&viewbox={viewbox}&accept-language=zh-TW&extratags=1&addressdetails=1"
            )
            try:
                rows = http_get(u, timeout=5.0)
            except Exception:
                continue
            for r in rows:
                osm_class = r.get("class", "")
                if osm_class and osm_class not in ALLOWED_OSM_CLASSES:
                    continue
                name = (r.get("name") or "").strip()
                if not name or len(name) <= 1 or name in seen_names:
                    continue
                if any(chain.lower() in name.lower() for chain in CHAIN_PATTERNS):
                    continue
                seen_names.add(name)
                rlat, rlon = float(r["lat"]), float(r["lon"])
                dist_km = round(haversine_km(lat, lon, rlat, rlon), 2)
                extratags = r.get("extratags") or {}
                oh = extratags.get("opening_hours", "").strip()
                is_exp = dist_km > 3.5
                if is_exp:
                    expanded_used = True
                items.append(
                    {
                        "id": f"osm-{r.get('osm_id', abs(hash(name)))}",
                        "name": name,
                        "category": cat,
                        "summary": f"地點：{r.get('display_name', '')[:55]}",
                        "source": "OpenStreetMap 公開圖資",
                        "source_url": f"https://www.openstreetmap.org/{r.get('osm_type', 'node')}/{r.get('osm_id', '')}",
                        "hours_status": "known" if oh else "unverified",
                        "hours_text": (
                            f"公開圖資記載：{oh}（仍建議出發前點右側地圖確認臨時公休）"
                            if oh
                            else "公開圖資未列營業時間，出發前請務必點右側地圖確認"
                        ),
                        "maps_url": _maps_search_url(name, region),
                        "tips": _build_tips(cat, name, oh),
                        "is_expanded": is_exp,
                        "distance_km": dist_km,
                        "area_label": f"周邊約 {dist_km:.1f} km 補充" if is_exp else "原查詢地區",
                    }
                )

    return items, expanded_used


def _try_offline_fallback(region: str, reason: str) -> dict[str, Any]:
    for key, pack in OFFLINE_FALLBACK_REGIONS.items():
        if key in region or region in key:
            return {
                "status": "offline_fallback",
                "query_raw": region,
                "region_resolved": pack["display_name"],
                "intent_category": None,
                "expanded_used": False,
                "notice": f"{reason} 目前改以內建「{key}」離線參考示範資料呈現（非即時營業狀態，請點擊 Google Maps 複查）。",
                "items": pack["items"],
            }
    default_pack = OFFLINE_FALLBACK_REGIONS["大稻埕"]
    return {
        "status": "offline_fallback",
        "query_raw": region,
        "region_resolved": default_pack["display_name"],
        "intent_category": None,
        "expanded_used": False,
        "notice": f"{reason} 目前改提供內建示範地區「大稻埕」參考資料供瀏覽體驗（非您輸入地區即時資料）。",
        "items": default_pack["items"],
    }


def search_region(raw_query: str, http_get=_http_get_json) -> dict[str, Any]:
    """Main entry point: parse query, fetch real landmarks + snacks/shops, expand honestly if sparse."""
    region, intent = parse_chat_query(raw_query)
    if not region:
        return {
            "status": "empty_query",
            "query_raw": raw_query,
            "region_resolved": "",
            "intent_category": None,
            "expanded_used": False,
            "notice": "請先輸入想去的地區名稱，例如「大稻埕」「台南」「南投鹿谷」或「京都嵐山」。",
            "items": [],
        }

    cache_key = region.lower()
    now = time.time()
    cached = _CACHE.get(cache_key)
    if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
        payload = dict(cached[1])
        payload["query_raw"] = raw_query
        payload["intent_category"] = intent
        return payload

    try:
        geo = geocode_region(region, http_get=http_get)
    except Exception as exc:
        return _try_offline_fallback(region, f"外部地圖座標查詢暫時無法連線（{type(exc).__name__}）。")

    if not geo:
        return {
            "status": "not_found",
            "query_raw": raw_query,
            "region_resolved": region,
            "intent_category": intent,
            "expanded_used": False,
            "notice": f"找不到「{region}」的地理座標，請試著加上縣市名稱（例如「南投鹿谷」「嘉義梅山」）再查一次，本工具不瞎編不存在的地點。",
            "items": [],
        }

    lat, lon = geo["lat"], geo["lon"]

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            fut_wiki = ex.submit(fetch_wiki_spots, lat, lon, region, http_get)
            fut_osm = ex.submit(fetch_osm_pois, lat, lon, region, http_get)
            wiki_items, wiki_exp, wiki_rad = fut_wiki.result()
            osm_items, osm_exp = fut_osm.result()
    except Exception as exc:
        return _try_offline_fallback(region, f"外部公開景點與小吃查詢暫時受限（{type(exc).__name__}）。")

    # Merge & deduplicate cleanly while balancing Wikipedia landmarks + OSM food/shopping
    wiki_items.sort(key=lambda x: (x["is_expanded"], x["distance_km"]))
    osm_items.sort(key=lambda x: (x["is_expanded"], x["distance_km"]))

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Interleave so landmarks, local food, and shopping spots all surface near the top
    max_len = max(len(wiki_items), len(osm_items))
    for i in range(max_len):
        for pool in (wiki_items, osm_items):
            if i < len(pool):
                item = pool[i]
                key = item["name"].strip().lower()
                if key not in seen:
                    seen.add(key)
                    merged.append(item)

    merged = merged[:18]

    expanded_used = wiki_exp or osm_exp or any(x["is_expanded"] for x in merged)

    if not merged:
        return {
            "status": "no_results",
            "query_raw": raw_query,
            "region_resolved": geo["display_name"],
            "intent_category": intent,
            "expanded_used": True,
            "notice": f"在「{region}」及周邊 {wiki_rad / 1000:.0f} 公里內暫未查到公開景點或小吃資料，建議改輸入該區所屬縣市或較大地標（絕不捏造地點）。",
            "items": [],
        }

    notice_parts = [f"已整理「{region}」周邊真實公開資料共 {len(merged)} 筆。"]
    if expanded_used:
        notice_parts.append("原區部分類別資料較少，已依你的設定自動擴大搜尋周邊生活圈並標註「周邊補充」。")
    notice_parts.append("出發前請務必點擊卡片上的「Google Maps 即時確認」按鈕複查當日營業與公休。")

    result = {
        "status": "ok",
        "query_raw": raw_query,
        "region_resolved": geo["display_name"],
        "center": {"lat": lat, "lon": lon},
        "intent_category": intent,
        "expanded_used": expanded_used,
        "notice": " ".join(notice_parts),
        "items": merged,
    }
    _CACHE[cache_key] = (now, result)
    return result
