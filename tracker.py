import base64
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BARK_KEY = os.getenv("BARK_KEY", "").strip()
BARK_SERVER = os.getenv("BARK_SERVER", "https://api.day.app").rstrip("/")
CONFIG_SECRET = os.getenv("CONFIG_SECRET", "").strip()
CONFIG_PATH = "config.json"
HK_TZ = ZoneInfo("Asia/Hong_Kong")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "busapp-tracker/2.0"})


def build_pages_base_url() -> str:
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner}.github.io/{name}/"
    return "https://wlai1037-lgtm.github.io/busapp/"


def build_stop_url(stop_mode: str = "shortcut", stop_shortcut_name: str = "停止巴士監控") -> str:
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if stop_mode == "shortcut":
        name = (stop_shortcut_name or "停止巴士監控").strip() or "停止巴士監控"
        encoded_name = quote(name, safe="")
        if run_id:
            return f"shortcuts://run-shortcut?name={encoded_name}&input=text&text={quote(run_id, safe='')}"
        return f"shortcuts://run-shortcut?name={encoded_name}"

    base_url = build_pages_base_url()
    return f"{base_url}?action=stop&run_id={run_id}" if run_id else f"{base_url}?action=stop"


def decrypt_if_needed(obj, secret: str):
    """Decrypt AES-256-GCM envelope if encrypted=True; otherwise return obj as-is."""
    if not isinstance(obj, dict) or obj.get("encrypted") is not True:
        return obj

    if not secret:
        raise ValueError("偵測到已加密設定檔，但未設定 CONFIG_SECRET 環境變數。")

    try:
        iterations = int(obj.get("iter", 200000))
        salt = base64.b64decode(obj["salt"])
        iv = base64.b64decode(obj["iv"])
        ct = base64.b64decode(obj["ct"])
        key = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations, dklen=32)
        plaintext = AESGCM(key).decrypt(iv, ct, None).decode("utf-8")
        return json.loads(plaintext)
    except Exception as exc:
        raise ValueError(f"設定檔解密失敗（請確認 GitHub Secrets 的 CONFIG_SECRET 與網頁設定一致）：{type(exc).__name__}") from None


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        raw = json.load(f)
    cfg = decrypt_if_needed(raw, CONFIG_SECRET)
    if not isinstance(cfg, dict):
        raise ValueError("config.json 格式錯誤，應為 JSON 物件。")
    return cfg


def parse_eta_rows(etas: list, bound: str, company: str, stop_seq=None) -> list:
    now = datetime.now(timezone.utc)
    candidates = []
    for row in etas:
        if row.get("dir") != bound or not row.get("eta"):
            continue
        try:
            eta_dt = datetime.fromisoformat(row["eta"])
            if eta_dt.tzinfo is None:
                eta_dt = eta_dt.replace(tzinfo=HK_TZ)
        except ValueError:
            continue
        diff_mins = (eta_dt - now).total_seconds() / 60.0
        if diff_mins >= -0.5:
            candidates.append({
                "company": company,
                "seq": row.get("seq"),
                "mins_left": max(0, round(diff_mins)),
                "clock": eta_dt.astimezone(HK_TZ).strftime("%H:%M"),
                "remark": row.get("rmk_tc") or "",
            })

    # 若站序有提供且有吻合資料，優先過濾指定站序（避免循環線同站重複混入）；
    # 若巴士公司調整站序導致無吻合，則自動降級使用全部同方向班次。
    if stop_seq is not None and candidates:
        try:
            target_seq = int(stop_seq)
            seq_matched = [
                c for c in candidates
                if c.get("seq") is not None and int(c["seq"]) == target_seq
            ]
            if seq_matched:
                candidates = seq_matched
        except (TypeError, ValueError):
            pass

    return candidates


def fetch_single_source_etas(src: dict) -> list:
    company = src.get("company", "KMB").upper()
    route = src["route"]
    bound = src["bound"]
    stop_id = src.get("stop_id")
    stop_seq = src.get("stop_seq")
    if not stop_id:
        return []

    if company == "KMB":
        service_type = str(src.get("service_type", "1"))
        url = f"https://data.etabus.gov.hk/v1/transport/kmb/eta/{stop_id}/{route}/{service_type}"
    else:
        url = f"https://rt.data.gov.hk/v2/transport/citybus/eta/CTB/{stop_id}/{route}"

    resp = SESSION.get(url, timeout=10)
    resp.raise_for_status()
    etas = resp.json().get("data", [])
    return parse_eta_rows(etas, bound, company, stop_seq=stop_seq)


def get_merged_etas(item: dict) -> list:
    sources = item.get("sources")
    if not sources:
        sources = [{
            "company": item.get("company", "KMB"),
            "route": item["route"],
            "bound": item["bound"],
            "service_type": item.get("service_type", "1"),
            "stop_seq": item.get("stop_seq"),
            "stop_id": item.get("stop_id"),
        }]

    combined = []
    for idx, src in enumerate(sources, start=1):
        try:
            combined.extend(fetch_single_source_etas(src))
        except Exception as e:
            # 僅印出錯誤類型，不輸出路線號碼、站點或 URL，避免在公開日誌洩露隱私
            print(f"來源 #{idx} 查詢略過：{type(e).__name__}")

    combined.sort(key=lambda x: x["mins_left"])
    return combined[:3]


def send_bark_update(
    title: str,
    body: str,
    notice_id: str,
    is_first_alert: bool,
    use_alarm: bool = False,
    stop_mode: str = "shortcut",
    stop_shortcut_name: str = "停止巴士監控",
):
    if not BARK_KEY:
        raise ValueError("未設定 BARK_KEY 環境變數")

    stop_url = build_stop_url(stop_mode=stop_mode, stop_shortcut_name=stop_shortcut_name)

    url = f"{BARK_SERVER}/{BARK_KEY}"
    payload = {
        "title": title,
        "body": f"{body}\n（點此通知可立即停止監控）",
        "group": "bus-eta",
        "id": notice_id,
        "url": stop_url,
        "level": "timeSensitive" if is_first_alert else "passive",
    }

    # 清單 B 開啟鬧鐘且為首次進入門檻時：持續響鈴 30 秒（鬧鐘鈴聲）
    if use_alarm and is_first_alert:
        payload["sound"] = "alarm"
        payload["call"] = "1"

    try:
        resp = SESSION.post(url, json=payload, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as exc:
        status = getattr(exc.response, "status_code", None)
        raise RuntimeError(f"Bark 推送失敗（HTTP {status or 'network'}）") from None


def clamp_int(raw_value, default: int, min_val: int, max_val: int) -> int:
    try:
        val = int(raw_value)
    except (TypeError, ValueError):
        val = default
    return max(min_val, min(max_val, val))


def main():
    override_routes = os.getenv("OVERRIDE_ROUTES_JSON", "").strip()
    if override_routes:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
        raw_override = json.loads(override_routes)
        routes = decrypt_if_needed(raw_override, CONFIG_SECRET)
        if not isinstance(routes, list):
            raise ValueError("OVERRIDE_ROUTES_JSON 解碼後應為陣列。")
        alarm_enabled = False
        print("【模式】清單 A 即時鎖屏雲端監控")
    else:
        cfg = load_config()
        routes = cfg.get("routes", [])
        alarm_enabled = bool(cfg.get("alarm_enabled", False))
        print(f"【模式】清單 B 自動背景排程監控（鬧鐘提醒：{'開啟' if alarm_enabled else '關閉'}）")

    if not routes:
        print("候選路線清單為空，結束執行。")
        return

    stop_mode = str(cfg.get("stop_mode", "shortcut")).strip().lower()
    if stop_mode not in ("shortcut", "web"):
        stop_mode = "shortcut"
    stop_shortcut_name = str(cfg.get("stop_shortcut_name", "停止巴士監控")).strip() or "停止巴士監控"

    override_alert = os.getenv("OVERRIDE_ALERT_MINS", "").strip()
    override_dur = os.getenv("OVERRIDE_DURATION_MINS", "").strip()

    alert_within = clamp_int(
        override_alert if override_alert else cfg.get("alert_within_minutes", 20),
        default=20,
        min_val=1,
        max_val=120,
    )
    duration_minutes = clamp_int(
        override_dur if override_dur else cfg.get("duration_minutes", 30),
        default=30,
        min_val=1,
        max_val=65,
    )

    interval_sec = 30.0
    start_ts = time.monotonic()
    end_ts = start_ts + duration_minutes * 60.0
    max_iterations = int((duration_minutes * 60) / interval_sec) + 2
    notified_buses = set()

    stop_label = "iPhone 捷徑背景直停" if stop_mode == "shortcut" else "網頁停止"
    print(
        f"開始監控共 {len(routes)} 個項目（隱私模式：日誌已隱藏路線與站名｜停止方式：{stop_label}），"
        f"門檻 {alert_within} 分鐘，預計運行 {duration_minutes} 分鐘（每 {int(interval_sec)} 秒更新）"
    )

    for cycle in range(1, max_iterations + 1):
        cycle_start = time.monotonic()

        for idx, item in enumerate(routes, start=1):
            route = item["route"]
            stop_name = item.get("stop_name", "")
            dest_name = item.get("dest_name", "")
            sources = item.get("sources") or [{
                "bound": item.get("bound", "O"),
                "stop_id": item.get("stop_id", "0"),
            }]
            primary_stop_id = sources[0].get("stop_id", "0")
            primary_bound = sources[0].get("bound", "O")

            try:
                eta_list = get_merged_etas(item)
                if eta_list:
                    mins_summary = " / ".join(f"{e['mins_left']}分" for e in eta_list)
                    pushed = False

                    for e in eta_list:
                        if e["mins_left"] <= alert_within:
                            comp_label = "九巴" if e["company"] == "KMB" else "城巴"
                            notice_id = f"bus-{route}-{primary_bound}-{primary_stop_id}"
                            is_first = notice_id not in notified_buses

                            title = f"🚌 [{comp_label}] {route} 號：還有 {e['mins_left']} 分鐘到達"
                            remark_str = f"（{e['remark']}）" if e["remark"] else ""
                            dest_str = f"往{dest_name}｜" if dest_name else ""
                            body = f"預計 {e['clock']} 到達｜{dest_str}{stop_name}{remark_str}"
                            send_bark_update(
                                title,
                                body,
                                notice_id,
                                is_first,
                                use_alarm=alarm_enabled,
                                stop_mode=stop_mode,
                                stop_shortcut_name=stop_shortcut_name,
                            )
                            notified_buses.add(notice_id)
                            pushed = True
                            break

                    status_tag = "（已推送）" if pushed else "（未達門檻）"
                    print(f"[第 {cycle} 輪] 項目 #{idx}：未來 3 班約 {mins_summary} {status_tag}")
                else:
                    print(f"[第 {cycle} 輪] 項目 #{idx}：暫無即將到站班次")
            except Exception as e:
                print(f"[第 {cycle} 輪] 項目 #{idx} 查詢／推送異常：{type(e).__name__}: {e}")

        now_ts = time.monotonic()
        remaining = end_ts - now_ts
        if remaining <= 1.0:
            break

        elapsed = now_ts - cycle_start
        sleep_for = min(max(1.0, interval_sec - elapsed), remaining)
        time.sleep(sleep_for)

    total_mins = (time.monotonic() - start_ts) / 60.0
    print(f"監控結束，共運行 {total_mins:.1f} 分鐘。")


if __name__ == "__main__":
    main()
