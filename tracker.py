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


def get_kmb_eta(item: dict):
    route = item["route"]
    bound = item["bound"]
    service_type = str(item.get("service_type", "1"))
    stop_id = item.get("stop_id")

    if not stop_id:
        stops_url = f"https://data.etabus.gov.hk/v1/transport/kmb/route-stop/{route}/{bound}/{service_type}"
        stops_res = requests.get(stops_url, timeout=10).json().get("data", [])
        target = next((s for s in stops_res if int(s["seq"]) == int(item["stop_seq"])), None)
        if not target:
            return None
        stop_id = target["stop"]

    eta_url = f"https://data.etabus.gov.hk/v1/transport/kmb/eta/{stop_id}/{route}/{service_type}"
    etas = requests.get(eta_url, timeout=10).json().get("data", [])

    valid = []
    now = datetime.now(timezone.utc)
    for row in etas:
        if row.get("dir") != bound or not row.get("eta"):
            continue
        eta_dt = datetime.fromisoformat(row["eta"])
        diff_mins = (eta_dt - now).total_seconds() / 60.0
        if diff_mins >= -0.5:
            valid.append((
                max(0, round(diff_mins)),
                eta_dt.astimezone().strftime("%H:%M"),
                row.get("rmk_tc") or ""
            ))
    valid.sort(key=lambda x: x[0])
    return valid[0] if valid else None


def get_ctb_eta(item: dict):
    route = item["route"]
    bound = item["bound"]
    stop_id = item["stop_id"]

    eta_url = f"https://rt.data.gov.hk/v2/transport/citybus/eta/CTB/{stop_id}/{route}"
    etas = requests.get(eta_url, timeout=10).json().get("data", [])

    valid = []
    now = datetime.now(timezone.utc)
    for row in etas:
        if row.get("dir") != bound or not row.get("eta"):
            continue
        eta_dt = datetime.fromisoformat(row["eta"])
        diff_mins = (eta_dt - now).total_seconds() / 60.0
        if diff_mins >= -0.5:
            valid.append((
                max(0, round(diff_mins)),
                eta_dt.astimezone().strftime("%H:%M"),
                row.get("rmk_tc") or ""
            ))
    valid.sort(key=lambda x: x[0])
    return valid[0] if valid else None


def send_bark_update(title: str, body: str, notice_id: str, is_first_alert: bool):
    if not BARK_KEY:
        raise ValueError("未設定 BARK_KEY 環境變數")

    url = f"{BARK_SERVER}/{BARK_KEY}"
    payload = {
        "title": title,
        "body": body,
        "group": "bus-eta",
        "id": notice_id,
        "level": "timeSensitive" if is_first_alert else "passive"
    }
    resp = requests.post(url, json=payload, timeout=10)
    resp.raise_for_status()


def main():
    cfg = load_config()
    routes = cfg.get("routes", [])
    if not routes:
        print("候選路線清單為空，結束執行。")
        return

    alert_within = int(cfg.get("alert_within_minutes", 20))
    duration_minutes = int(cfg.get("duration_minutes", 30))

    interval_sec = 45
    max_checks = max(1, int((duration_minutes * 60) / interval_sec))
    notified_buses = set()

    print(f"開始監控共 {len(routes)} 條路線，門檻 {alert_within} 分鐘，預計運行 {duration_minutes} 分鐘")

    for i in range(max_checks):
        for item in routes:
            company = item.get("company", "KMB").upper()
            comp_label = "九巴" if company == "KMB" else "城巴"
            route = item["route"]
            stop_name = item.get("stop_name", "")
            dest_name = item.get("dest_name", "")

            try:
                eta_info = get_kmb_eta(item) if company == "KMB" else get_ctb_eta(item)
                if eta_info:
                    mins_left, arrival_clock, remark = eta_info
                    print(f"[{i+1}/{max_checks}] {comp_label} {route} ({stop_name})：還有 {mins_left} 分鐘（{arrival_clock}）")

                    if mins_left <= alert_within:
                        notice_id = f"{company}-{route}-{arrival_clock.replace(':', '')}"
                        is_first = notice_id not in notified_buses
                        notified_buses.add(notice_id)

                        title = f"🚌 [{comp_label}] {route} 號：{mins_left} 分鐘後到站"
                        remark_str = f"（{remark}）" if remark else ""
                        dest_str = f"往{dest_name}｜" if dest_name else ""
                        body = f"{dest_str}{stop_name}｜預計 {arrival_clock} 到站{remark_str}"
                        send_bark_update(title, body, notice_id, is_first)
                else:
                    print(f"[{i+1}/{max_checks}] {comp_label} {route} ({stop_name})：暫無即將到站班次")
            except Exception as e:
                print(f"[{i+1}/{max_checks}] {comp_label} {route} 查詢錯誤：{e}")

        if i < max_checks - 1:
            time.sleep(interval_sec)


if __name__ == "__main__":
    main()
