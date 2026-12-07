import json
import os
import time
from datetime import datetime, timezone
import requests

BARK_KEY = os.getenv("BARK_KEY", "").strip()
BARK_SERVER = os.getenv("BARK_SERVER", "https://api.day.app").rstrip("/")
CONFIG_PATH = "config.json"


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def parse_eta_rows(etas: list, bound: str, company: str):
    valid = []
    now = datetime.now(timezone.utc)
    for row in etas:
        if row.get("dir") != bound or not row.get("eta"):
            continue
        eta_dt = datetime.fromisoformat(row["eta"])
        diff_mins = (eta_dt - now).total_seconds() / 60.0
        if diff_mins >= -0.5:
            valid.append({
                "company": company,
                "mins_left": max(0, round(diff_mins)),
                "clock": eta_dt.astimezone().strftime("%H:%M"),
                "remark": row.get("rmk_tc") or ""
            })
    return valid


def fetch_single_source_etas(src: dict):
    company = src.get("company", "KMB").upper()
    route = src["route"]
    bound = src["bound"]
    stop_id = src.get("stop_id")
    if not stop_id:
        return []

    if company == "KMB":
        service_type = str(src.get("service_type", "1"))
        url = f"https://data.etabus.gov.hk/v1/transport/kmb/eta/{stop_id}/{route}/{service_type}"
    else:
        url = f"https://rt.data.gov.hk/v2/transport/citybus/eta/CTB/{stop_id}/{route}"

    etas = requests.get(url, timeout=10).json().get("data", [])
    return parse_eta_rows(etas, bound, company)


def get_merged_etas(item: dict):
    sources = item.get("sources")
    if not sources:
        sources = [{
            "company": item.get("company", "KMB"),
            "route": item["route"],
            "bound": item["bound"],
            "service_type": item.get("service_type", "1"),
            "stop_id": item.get("stop_id")
        }]

    combined = []
    for src in sources:
        try:
            combined.extend(fetch_single_source_etas(src))
        except Exception as e:
            print(f"來源查詢略過 ({src.get('company')} {src.get('route')}): {e}")

    combined.sort(key=lambda x: x["mins_left"])
    return combined[:3]


def send_bark_update(title: str, body: str, notice_id: str, is_first_alert: bool, use_alarm: bool = False):
    if not BARK_KEY:
        raise ValueError("未設定 BARK_KEY 環境變數")

    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    stop_url = f"https://wlai1037-lgtm.github.io/busapp/?action=stop&run_id={run_id}" if run_id else "https://wlai1037-lgtm.github.io/busapp/?action=stop"

    url = f"{BARK_SERVER}/{BARK_KEY}"
    payload = {
        "title": title,
        "body": f"{body}\n（點此通知可立即停止監控）",
        "group": "bus-eta",
        "id": notice_id,
        "url": stop_url,
        "level": "timeSensitive" if is_first_alert else "passive"
    }

    # 清單 B 開啟鬧鐘且為首次進入門檻時：持續響鈴 30 秒（鬧鐘鈴聲）
    if use_alarm and is_first_alert:
        payload["sound"] = "alarm"
        payload["call"] = "1"

    resp = requests.post(url, json=payload, timeout=10)
    resp.raise_for_status()


def main():
    cfg = load_config()

    override_routes = os.getenv("OVERRIDE_ROUTES_JSON", "").strip()
    if override_routes:
        routes = json.loads(override_routes)
        alarm_enabled = False
        print("【模式】清單 A 即時鎖屏雲端監控")
    else:
        routes = cfg.get("routes", [])
        alarm_enabled = bool(cfg.get("alarm_enabled", False))
        print(f"【模式】清單 B 自動背景排程監控（鬧鐘提醒：{'開啟' if alarm_enabled else '關閉'}）")

    if not routes:
        print("候選路線清單為空，結束執行。")
        return

    override_alert = os.getenv("OVERRIDE_ALERT_MINS", "").strip()
    override_dur = os.getenv("OVERRIDE_DURATION_MINS", "").strip()

    alert_within = int(override_alert) if override_alert else int(cfg.get("alert_within_minutes", 20))
    duration_minutes = int(override_dur) if override_dur else int(cfg.get("duration_minutes", 30))

    interval_sec = 30
    max_checks = max(1, int((duration_minutes * 60) / interval_sec))
    notified_buses = set()

    print(f"開始監控共 {len(routes)} 個項目，門檻 {alert_within} 分鐘，預計運行 {duration_minutes} 分鐘（每 {interval_sec} 秒更新）")

    for i in range(max_checks):
        for item in routes:
            route = item["route"]
            stop_name = item.get("stop_name", "")
            dest_name = item.get("dest_name", "")
            sources = item.get("sources") or [{"stop_id": item.get("stop_id", "0")}]
            primary_stop_id = sources[0].get("stop_id", "0")

            try:
                eta_list = get_merged_etas(item)
                if eta_list:
                    summary = " / ".join([f"{'九巴' if e['company']=='KMB' else '城巴'}{e['mins_left']}分({e['clock']})" for e in eta_list])
                    print(f"[{i+1}/{max_checks}] {route} ({stop_name}) 未來3班：{summary}")

                    for e in eta_list:
                        if e["mins_left"] <= alert_within:
                            comp_label = "九巴" if e["company"] == "KMB" else "城巴"
                            notice_id = f"bus-{route}-{primary_stop_id}"
                            is_first = notice_id not in notified_buses
                            notified_buses.add(notice_id)

                            title = f"🚌 [{comp_label}] {route} 號：還有 {e['mins_left']} 分鐘到達"
                            remark_str = f"（{e['remark']}）" if e["remark"] else ""
                            dest_str = f"往{dest_name}｜" if dest_name else ""
                            body = f"預計 {e['clock']} 到達｜{dest_str}{stop_name}{remark_str}"
                            send_bark_update(title, body, notice_id, is_first, use_alarm=alarm_enabled)
                            break
                else:
                    print(f"[{i+1}/{max_checks}] {route} ({stop_name})：暫無即將到站班次")
            except Exception as e:
                print(f"[{i+1}/{max_checks}] {route} 查詢錯誤：{e}")

        if i < max_checks - 1:
            time.sleep(interval_sec)


if __name__ == "__main__":
    main()
