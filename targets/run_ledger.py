"""班次帳本（data/run_ledger.json）：定義每日班次、找未送班次、記錄每次嘗試。

為什麼需要帳本：GitHub schedule 會延遲、壅塞時可能整班丟掉。修法是多設
檢查點（見 .github/workflows/daily_target_eval.yml），每次啟動先查帳本——
沒到期未送的班次就安靜結束，有就補跑一次。帳本就是擋重複與留下缺口紀錄
的那本帳，隨資料一起 commit，下游（render / Apps Script）不用猜新舊。

班次定義（Asia/Taipei，UTC+8，無日光節約）：
- morning：due 09:07，deadline 18:00（晚班開始前補都還算數，標 late）
- evening：due 19:37，deadline 20:20（今彩 539 20:30 開獎前留緩衝；
  過了就只能標 missed＋補結算，不回頭生預測假裝準時）

狀態：
- pending    班次已建立、尚未處理（正常流程不會久留）
- delivered  截止前送達，且晚於 due 不到 30 分鐘
- late       截止前送達，但已晚於 due 30 分鐘（含）以上
- missed     過截止才被檢查點接住：結算照補，預測不算準時送達
- failed     執行本身丟出例外；非終態，下一個檢查點會再試

delivered / late / missed 是終態，不重跑、不重複 commit 噪音。
本模組只管帳本資料本身，不跑 target、不碰 git（那分別是
scripts/run_scheduled.py 與 scripts/deliver_and_verify.py 的事）。
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .common import TAIPEI_TZ, save_json_file

SCHEMA_VERSION = "1.0"

# (班次名, due 時刻, deadline 時刻)，皆為台北時間。
SLOT_DEFS: tuple[tuple[str, time, time], ...] = (
    ("morning", time(9, 7), time(18, 0)),
    ("evening", time(19, 37), time(20, 20)),
)

# 每次啟動往回看多久的到期班次。48 小時涵蓋「整個週末排程全丟」的量級，
# 再久的缺口補結算也由 target 本身的 lookback 處理，不必讓帳本無限回溯。
LOOKBACK = timedelta(hours=48)

# 晚於 due 達此門檻（含）標 late。20:07 檢查點接住 19:37 晚班時正好 30
# 分鐘，那班應該算 late，所以門檻是「>=」不是「>」。
LATE_AFTER = timedelta(minutes=30)

TERMINAL_STATUSES = frozenset({"delivered", "late", "missed"})


def _iso(moment: datetime) -> str:
    return moment.astimezone(TAIPEI_TZ).replace(microsecond=0).isoformat()


def parse_now(value: str) -> datetime:
    """解析 --now 的 ISO 時間；沒帶時區就當台北時間，回傳一律換算成台北。"""
    moment = datetime.fromisoformat(value.strip())
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TAIPEI_TZ)
    return moment.astimezone(TAIPEI_TZ)


def slot_times(day: date, name: str) -> tuple[datetime, datetime]:
    """回傳某台北日某班次的 (due_at, deadline_at)。"""
    for slot_name, due, deadline in SLOT_DEFS:
        if slot_name == name:
            return (
                datetime.combine(day, due, tzinfo=TAIPEI_TZ),
                datetime.combine(day, deadline, tzinfo=TAIPEI_TZ),
            )
    raise ValueError(f"未知班次: {name!r}")


def new_slot(day: date, name: str) -> dict[str, Any]:
    due_at, deadline_at = slot_times(day, name)
    return {
        "slot_id": f"{day.isoformat()}-{name}",
        "due_at": _iso(due_at),
        "deadline_at": _iso(deadline_at),
        "status": "pending",
        "late": False,
        "attempts": [],
        "delivered_at": None,
        "data_generated_at": None,
        "reason": None,
    }


def empty_ledger() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "slots": {}}


def load_ledger(path: Path) -> tuple[dict[str, Any], bool]:
    """讀帳本，回傳 (帳本, 檔案原本是否存在)。

    檔案不存在＝帳本系統第一次上線，呼叫端用這個旗標決定不要回溯
    假 missed（見 find_due_slots 的 bootstrap）。檔案存在但壞掉則直接
    丟例外：帳本壞了還默默覆寫，等於把缺口紀錄洗掉，寧可讓這班紅燈。
    """
    if not path.exists():
        return empty_ledger(), False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"帳本 {path} 無法讀取或 JSON 壞掉，拒絕覆寫：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
        raise ValueError(f"帳本 {path} 結構不符（缺 slots 物件），拒絕覆寫")
    data.setdefault("schema_version", SCHEMA_VERSION)
    return data, True


def save_ledger(path: Path, ledger: dict[str, Any]) -> None:
    """存帳本；slots 依 slot_id 排序，讓 git diff 穩定、只出現真的變動。"""
    ledger["slots"] = {key: ledger["slots"][key] for key in sorted(ledger["slots"])}
    save_json_file(path, ledger)


def find_due_slots(
    ledger: dict[str, Any], now: datetime, *, bootstrap: bool = False
) -> list[dict[str, Any]]:
    """找出現在該處理的班次（到期、未達終態），依 due 先後排序。

    一般情況看過去 48 小時內到期的班次。bootstrap（帳本檔還不存在）只看
    今天（台北日）：帳本上線前的班次其實多半有跑、只是沒記帳，回溯標
    missed 是假缺口，會污染「最近班次」紀錄。代價是上線當天若在午夜後、
    早班前手動跑，昨晚那班不會入帳——檢查點都在白天，實務上碰不到。
    同理，帳本已存在時回溯不越過帳本裡最早那班（追蹤起點），不然上線後
    第二個檢查點就會把上線前的班次全撈回來標假 missed。

    回傳的是帳本裡的 slot 物件本身（新班次會先以 pending 塞進帳本），
    呼叫端處理完直接存檔即可。注意：沒班次時本函式不動帳本，呼叫端也
    不該存檔，無 due 的檢查點必須零檔案變動。
    """
    now = now.astimezone(TAIPEI_TZ)
    if bootstrap:
        window_start = datetime.combine(now.date(), time.min, tzinfo=TAIPEI_TZ)
    else:
        window_start = now - LOOKBACK
        tracked = [
            parse_now(slot["due_at"])
            for slot in ledger["slots"].values()
            if isinstance(slot, dict) and slot.get("due_at")
        ]
        if tracked:
            window_start = max(window_start, min(tracked))

    due: list[dict[str, Any]] = []
    day = window_start.date()
    while day <= now.date():
        for name, _, _ in SLOT_DEFS:
            due_at, _ = slot_times(day, name)
            if not (window_start <= due_at <= now):
                continue
            slot_id = f"{day.isoformat()}-{name}"
            slot = ledger["slots"].get(slot_id)
            if slot is None:
                slot = new_slot(day, name)
                ledger["slots"][slot_id] = slot
            if slot.get("status") not in TERMINAL_STATUSES:
                due.append(slot)
        day += timedelta(days=1)
    due.sort(key=lambda s: s["due_at"])
    return due


def record_attempt(
    slot: dict[str, Any],
    *,
    now: datetime,
    trigger: str,
    target_statuses: dict[str, str],
    error: str | None,
    data_generated_at: str | None,
    run_failed: bool = False,
) -> str:
    """把一次執行結果記到班次上並定狀態，回傳新狀態。

    時間判斷一律用同一個 now（啟動時刻）：--now 假時間測試才確定，實跑
    則靠檢查點與截止之間的緩衝（晚班最後檢查點 20:07、截止 20:20）吸收
    執行耗時。單一 target 抓取失敗（insufficient_data 等）不算班次失敗——
    資料有送出、狀態寫在 attempts 裡，健康檢查在傳遞後回報，不擋整批。

    run_failed（執行丟例外）即使已過截止也標 failed 而非 missed：missed
    是終態，標了就沒人補結算；failed 讓下一個檢查點再試，成功後再依
    當時時間定 missed / late。
    """
    now = now.astimezone(TAIPEI_TZ)
    due_at = parse_now(slot["due_at"])
    deadline_at = parse_now(slot["deadline_at"])

    if run_failed:
        status = "failed"
        reason = f"執行失敗，待下一個檢查點重試：{error}" if error else "執行失敗，待下一個檢查點重試"
    elif now > deadline_at:
        status = "missed"
        reason = (
            f"過截止 {_iso(deadline_at)} 才由檢查點接住（{_iso(now)}）；"
            "只補結算，不回頭生該班預測"
        )
    elif now - due_at >= LATE_AFTER:
        status = "late"
        minutes = int((now - due_at).total_seconds() // 60)
        reason = f"晚於 due {minutes} 分鐘補送（截止 {_iso(deadline_at)} 前）"
    else:
        status = "delivered"
        reason = None

    slot.setdefault("attempts", []).append(
        {
            "at": _iso(now),
            "trigger": trigger,
            "targets": dict(target_statuses),
            "error": error,
            "outcome": status,
        }
    )
    slot["status"] = status
    # late 旗標只跟著 late 狀態走；missed 的資訊在 status / reason，
    # 下游讀 late 時不會把漏班誤讀成「有送但晚了」。
    slot["late"] = status == "late"
    slot["reason"] = reason
    if status in ("delivered", "late"):
        slot["delivered_at"] = _iso(now)
    if data_generated_at:
        # missed 也記：結算資料確實在這個時間產生了，只是該班不算送達。
        slot["data_generated_at"] = data_generated_at
    return status
