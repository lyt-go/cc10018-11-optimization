"""海流时段取样与模型验证窗口：时段取样回执、键集翻页、迟到数据检测与已确认窗口快照。

业务规则：
- 窗口含起点不含终点 [start, end)，按测量时刻排序，同秒读数用测量身份(id)区分；
- 翻页使用 (测量时刻, id) 键集游标，迟到补报不会顶掉午夜等边界记录；
- 仅同海区同站号的「已校验」海流数据可参与验证，误选邻站同名点必须拒绝；
- 回执按窗口内容寻址：合法观测集合变化时旧回执判定为「需重查窗口」，验证响应暂扣；
- 已验证模型按当时确认的窗口快照回查，完整列出合法观测身份及原始时刻，不受后补数据影响。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from app.store import store

CURRENT_MODULE = "current_measure"
STATION_MODULE = "station_register"
MODEL_MODULE = "model_simulation"
LEGAL_STATUS = "已校验"
SUBMITTED_STATUS = "已提交"
VERIFIED_STATUS = "已验证"
VERIFY_ACTION = "验证结果"

_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


class WindowError(Exception):
    """时段取样/验证窗口的业务错误，由路由层转成 HTTP 响应。"""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def parse_moment(value: Any) -> datetime | None:
    """把测量时刻/窗口参数解析成 datetime；支持日期或日期+时分秒。"""
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("T", " ").replace("/", "-").rstrip("Z")
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def format_moment(moment: datetime) -> str:
    timespec = "seconds" if (moment.second or moment.microsecond) else "minutes"
    return moment.isoformat(sep=" ", timespec=timespec)


def _station_brief(station: dict[str, Any]) -> dict[str, Any]:
    return {
        "站点编号": station.get("站点编号"),
        "站点名称": station.get("站点名称"),
        "所属海域": station.get("所属海域"),
    }


def find_station(query: str) -> dict[str, Any]:
    """按站点编号或站点名称定位唯一登记站点，找不到或名称不唯一即报错。"""
    text = str(query or "").strip()
    if not text:
        raise WindowError("必须提供站点名称或站点编号", 422)
    rows = store.rows(STATION_MODULE)
    for station in rows:
        if str(station.get("站点编号", "")).strip() == text:
            return station
    matches = [st for st in rows if str(st.get("站点名称", "")).strip() == text]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise WindowError(f"站点名称「{text}」对应多个登记站点，请改用站点编号", 422)
    raise WindowError(f"站点「{text}」未在站点登记中备案", 404)


def row_station(row: dict[str, Any]) -> dict[str, Any] | None:
    """解析一条海流记录所属的登记站点：优先站点编号，其次站点名称唯一匹配。"""
    code = str(row.get("站点编号") or "").strip()
    if code:
        for station in store.rows(STATION_MODULE):
            if str(station.get("站点编号", "")).strip() == code:
                return station
        return None  # 站点编号未备案，身份无法核验
    name = str(row.get("测量站点") or "").strip()
    if name:
        matches = [
            st for st in store.rows(STATION_MODULE)
            if str(st.get("站点名称", "")).strip() == name
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def _reject_reason(row: dict[str, Any], station: dict[str, Any]) -> str | None:
    """返回 None 表示该记录可参与验证，否则返回拒绝原因。"""
    status = str(row.get("status") or "").strip()
    if status != LEGAL_STATUS:
        return f"记录仍待核验（当前状态：{status or '未知'}），仅已校验数据可参与验证"
    owner = row_station(row)
    if owner is None:
        return "站点身份无法核验：测量站点未登记、站点编号未备案或名称不唯一"
    if (str(owner.get("站点编号")) != str(station.get("站点编号"))
            or str(owner.get("所属海域")) != str(station.get("所属海域"))):
        return (
            f"邻站同名点：记录归属站号 {owner.get('站点编号')}"
            f"（{owner.get('所属海域')}·{owner.get('站点名称')}），"
            f"非本窗口站号 {station.get('站点编号')}（{station.get('所属海域')}）"
        )
    return None


def _observation(row: dict[str, Any]) -> dict[str, Any]:
    """投影一条合法观测：流速流向取自同一条读数，绝不跨行拼接。"""
    return {
        "id": row.get("id"),
        "测量时间": row.get("测量时间"),
        "流速数据": row.get("流速数据"),
        "流向数据": row.get("流向数据"),
        "测量层次": row.get("测量层次"),
        "测量方法": row.get("测量方法"),
        "测量人": row.get("测量人"),
        "status": row.get("status"),
    }


def _fingerprint(observations: list[dict[str, Any]]) -> str:
    """合法观测集合的内容指纹：身份、原始时刻与速向共同决定。"""
    payload = [
        [obs.get("id"), obs.get("测量时间"), obs.get("流速数据"), obs.get("流向数据")]
        for obs in observations
    ]
    return hashlib.sha1(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _scan_window(
    station: dict[str, Any], start_dt: datetime, end_dt: datetime
) -> tuple[list[dict[str, Any]], list[tuple[datetime, int]], list[dict[str, Any]]]:
    """扫描窗口内的海流记录，返回 (合法观测, 排序键, 拒绝清单)。

    合法观测按 (测量时刻, 测量身份id) 升序；窗口内含起点不含终点。
    """
    legal: list[tuple[datetime, int, dict[str, Any]]] = []
    rejected: list[dict[str, Any]] = []
    for row in store.rows(CURRENT_MODULE):
        moment = parse_moment(row.get("测量时间"))
        if moment is None or not start_dt <= moment < end_dt:
            continue
        reason = _reject_reason(row, station)
        if reason is None:
            legal.append((moment, int(row.get("id", 0)), row))
        else:
            rejected.append({
                "id": row.get("id"),
                "测量时间": row.get("测量时间"),
                "原因": reason,
            })
    legal.sort(key=lambda item: (item[0], item[1]))
    rejected.sort(key=lambda item: (parse_moment(item["测量时间"]) or datetime.min, int(item["id"])))
    observations = [_observation(row) for _, _, row in legal]
    keys = [(moment, rid) for moment, rid, _ in legal]
    return observations, keys, rejected


class CurrentWindowService:
    """海流时段取样回执与模型验证窗口的领域服务。"""

    # ---------- 时段取样 ----------

    def sample_window(
        self,
        *,
        station_query: str,
        start_text: str,
        end_text: str,
        size: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """按时段窗口取样：半开区间、稳定排序、键集翻页，并签发时段取样回执。"""
        station = find_station(station_query)
        start_dt = parse_moment(start_text)
        end_dt = parse_moment(end_text)
        if start_dt is None or end_dt is None:
            raise WindowError("窗口起点/终点时间格式无法识别，示例：2026-06-01 23:00", 422)
        if not start_dt < end_dt:
            raise WindowError("窗口起点必须早于终点（窗口含起点不含终点）", 422)
        cursor_key = self._parse_cursor(cursor)

        observations, keys, rejected = _scan_window(station, start_dt, end_dt)
        receipt = self._issue_receipt(station, start_dt, end_dt, observations, rejected)

        start_idx = 0
        if cursor_key is not None:
            start_idx = next(
                (idx for idx, key in enumerate(keys) if key > cursor_key), len(keys)
            )
        page_keys = keys[start_idx:start_idx + size]
        page_items = observations[start_idx:start_idx + size]
        has_more = start_idx + size < len(keys)
        next_cursor = None
        if has_more and page_keys:
            moment, rid = page_keys[-1]
            next_cursor = f"{moment.isoformat()}|{rid}"

        return {
            "station": _station_brief(station),
            "window": {"start": format_moment(start_dt), "end": format_moment(end_dt)},
            "items": page_items,
            "total": len(observations),
            "size": size,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "receipt": receipt,
            "rejected": rejected,
        }

    @staticmethod
    def _parse_cursor(cursor: str | None) -> tuple[datetime, int] | None:
        if cursor is None or not str(cursor).strip():
            return None
        text = str(cursor).strip()
        moment_text, sep, rid_text = text.rpartition("|")
        moment = parse_moment(moment_text) if sep else None
        try:
            rid = int(rid_text)
        except ValueError:
            moment = None
        if moment is None:
            raise WindowError("翻页游标格式无法识别，请使用上一页返回的 next_cursor", 422)
        return (moment, rid)

    def _issue_receipt(
        self,
        station: dict[str, Any],
        start_dt: datetime,
        end_dt: datetime,
        observations: list[dict[str, Any]],
        rejected: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """签发时段取样回执：按窗口内容寻址，同一观测集合共享同一回执。"""
        fingerprint = _fingerprint(observations)
        receipt_id = "WR-" + hashlib.sha1(
            f"{station.get('站点编号')}|{start_dt.isoformat()}|{end_dt.isoformat()}|{fingerprint}"
            .encode("utf-8")
        ).hexdigest()[:12].upper()
        existing = store.receipts.get(receipt_id)
        if existing is not None:
            return existing
        receipt = {
            "receipt_id": receipt_id,
            "station": _station_brief(station),
            "window": {
                "start": format_moment(start_dt),
                "end": format_moment(end_dt),
                "start_iso": start_dt.isoformat(),
                "end_iso": end_dt.isoformat(),
            },
            "observations": observations,
            "observation_ids": [obs["id"] for obs in observations],
            "rejected": rejected,
            "fingerprint": fingerprint,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        store.receipts[receipt_id] = receipt
        return receipt

    # ---------- 回执详情与新鲜度 ----------

    def _freshness(self, receipt: dict[str, Any]) -> tuple[bool, list[int], str]:
        """重算回执窗口当前的合法观测集合，判断回执是否仍然有效。"""
        station = find_station(str(receipt["station"].get("站点编号")))
        window = receipt["window"]
        start_dt = parse_moment(window.get("start_iso") or window.get("start"))
        end_dt = parse_moment(window.get("end_iso") or window.get("end"))
        observations, _, _ = _scan_window(station, start_dt, end_dt)
        current_fp = _fingerprint(observations)
        fresh = current_fp == receipt.get("fingerprint")
        return fresh, [obs["id"] for obs in observations], current_fp

    def receipt_detail(self, receipt_id: str) -> dict[str, Any]:
        """凭回执关联测量详情，并说明可否继续验证或需重查窗口。"""
        receipt = store.receipts.get(str(receipt_id or "").strip())
        if receipt is None:
            raise WindowError(f"时段取样回执 {receipt_id} 不存在或已过期", 404)
        fresh, current_ids, current_fp = self._freshness(receipt)
        decision = "可继续验证" if fresh else "需重查窗口"
        message = (
            "回执窗口的合法观测集合与取样时一致，可凭本回执继续验证"
            if fresh else
            "回执窗口的合法观测集合已变化（可能存在迟到或补录数据），需重新取样后再验证"
        )
        return {
            "receipt": receipt,
            "observations": receipt["observations"],
            "decision": decision,
            "message": message,
            "current_observation_ids": current_ids,
            "current_fingerprint": current_fp,
        }

    # ---------- 模型验证 ----------

    def validate_model(
        self,
        entry_id: int,
        receipt_id: str,
        selected_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """凭时段取样回执验证模型：集合已变则暂扣，手选记录非法则拒绝计算。"""
        entry = store.find(MODEL_MODULE, entry_id)
        if entry is None:
            raise WindowError(f"模拟记录 {entry_id} 不存在或已归档", 404)
        receipt = store.receipts.get(str(receipt_id or "").strip())
        if receipt is None:
            raise WindowError(f"时段取样回执 {receipt_id} 不存在或已过期", 404)

        status = str(entry.get("status") or "").strip()
        if status == VERIFIED_STATUS:
            return {
                "ok": False,
                "decision": "拒绝计算",
                "message": "该模拟记录已确认验证窗口，按当时确认的窗口回查，不再重复验证",
                "confirmed_window": store.validation_windows.get(entry_id),
            }
        if status != SUBMITTED_STATUS:
            return {
                "ok": False,
                "decision": "拒绝计算",
                "message": f"模拟记录当前状态为「{status or '未知'}」，需先提交结果再凭回执验证",
            }

        fresh, current_ids, _ = self._freshness(receipt)
        if not fresh:
            return {
                "ok": False,
                "decision": "需重查窗口",
                "message": "回执窗口的合法观测集合已变化（可能存在迟到或补录数据），"
                           "本次验证响应暂扣，请重新取样后再提交验证",
                "receipt_id": receipt["receipt_id"],
                "receipt_observation_ids": receipt["observation_ids"],
                "current_observation_ids": current_ids,
            }

        legal_ids = [obs["id"] for obs in receipt["observations"]]
        chosen_ids = list(legal_ids) if selected_ids is None else self._normalize_ids(selected_ids)
        if not chosen_ids:
            return {
                "ok": False,
                "decision": "拒绝计算",
                "message": "未选择任何观测记录，无法计算验证结果",
            }

        rejections = self._check_selection(receipt, legal_ids, chosen_ids)
        if rejections:
            return {
                "ok": False,
                "decision": "拒绝计算",
                "message": "所选记录未全部通过合法性校验，拒绝计算验证结果",
                "rejections": rejections,
            }

        chosen_set = set(chosen_ids)
        chosen_obs = [obs for obs in receipt["observations"] if obs["id"] in chosen_set]
        confirmed = {
            "model_entry_id": entry_id,
            "receipt_id": receipt["receipt_id"],
            "confirmed_at": datetime.now().isoformat(timespec="seconds"),
            "station": receipt["station"],
            "window": {"start": receipt["window"]["start"], "end": receipt["window"]["end"]},
            "observations": chosen_obs,
            "observation_ids": [obs["id"] for obs in chosen_obs],
            "fingerprint": _fingerprint(chosen_obs),
        }
        store.validation_windows[entry_id] = confirmed
        entry["验证状态"] = VERIFIED_STATUS
        entry["验证窗口回执"] = receipt["receipt_id"]

        # 状态流转统一走领域服务，路由与本服务都不直接改状态机。
        from app.services.model_simulation import ModelSimulationService
        ModelSimulationService().run_action(entry_id, VERIFY_ACTION)

        return {
            "ok": True,
            "decision": "验证通过",
            "message": "模型验证通过，已按回执确认验证窗口",
            "entry": entry,
            "confirmed_window": confirmed,
        }

    @staticmethod
    def _normalize_ids(selected_ids: list[int]) -> list[int]:
        chosen: list[int] = []
        for raw in selected_ids:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                raise WindowError(f"所选记录标识 {raw!r} 无法识别", 422)
            if rid not in chosen:
                chosen.append(rid)
        return chosen

    @staticmethod
    def _check_selection(
        receipt: dict[str, Any], legal_ids: list[int], chosen_ids: list[int]
    ) -> list[dict[str, Any]]:
        """逐条核对手选记录：仍待核验、邻站同名点、窗口外记录都给出拒绝原因。"""
        station = find_station(str(receipt["station"].get("站点编号")))
        window = receipt["window"]
        start_dt = parse_moment(window.get("start_iso") or window.get("start"))
        end_dt = parse_moment(window.get("end_iso") or window.get("end"))
        rejections: list[dict[str, Any]] = []
        for rid in chosen_ids:
            if rid in legal_ids:
                continue
            row = store.find(CURRENT_MODULE, rid)
            if row is None:
                rejections.append({"id": rid, "原因": "海流记录不存在或已归档"})
                continue
            moment = parse_moment(row.get("测量时间"))
            if moment is None or start_dt is None or end_dt is None or not start_dt <= moment < end_dt:
                rejections.append({"id": rid, "原因": "测量时刻不在回执窗口内"})
                continue
            rejections.append({
                "id": rid,
                "原因": _reject_reason(row, station) or "记录不在回执合法观测集合内",
            })
        return rejections

    # ---------- 已确认验证窗口 ----------

    def confirmed_window(self, entry_id: int) -> dict[str, Any]:
        """按当时确认的时间窗口回查：快照在验证通过时冻结，不受后补数据影响。"""
        entry = store.find(MODEL_MODULE, entry_id)
        if entry is None:
            raise WindowError(f"模拟记录 {entry_id} 不存在或已归档", 404)
        confirmed = store.validation_windows.get(entry_id)
        if confirmed is None:
            raise WindowError(f"模拟记录 {entry_id} 尚未确认验证窗口", 404)
        return confirmed
