"""海流时段取样回执与模型验证窗口的集成测试。

覆盖：半开窗口、键集翻页（不漏午夜）、同秒按测量身份排序、速向同源、
邻站同名点拒绝、仍待核验手选记录拒绝、迟到数据暂扣验证响应、
已确认验证窗口快照不受后补数据影响。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import store

client = TestClient(app)

STATION = "黄海监测站"
NIGHT_START = "2026-06-01 23:00"
NIGHT_END = "2026-06-02 01:00"


@pytest.fixture(autouse=True)
def _reset_store():
    """每个用例后恢复种子数据并清空回执/验证窗口，保证用例互不影响。"""
    yield
    store.reset()


def _sample(station=STATION, start=NIGHT_START, end=NIGHT_END, **params):
    resp = client.get(
        "/api/current_measure/window",
        params={"station": station, "start": start, "end": end, **params},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _create_current(moment, speed="0.46", direction="东北20°", station=STATION):
    resp = client.post("/api/current_measure", json={"values": {
        "测量站点": station, "流速数据": speed, "流向数据": direction,
        "测量层次": "表层", "测量方法": "ADCP", "测量人": "赵海流",
        "测量时间": moment, "备注说明": "夜班迟到补报",
    }})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True, body
    return body["entry"]["id"]


def _verify_current(entry_id):
    """把海流记录从待测量推进到已校验。"""
    for action in ("开始测量", "提交数据"):
        resp = client.post(f"/api/current_measure/{entry_id}/actions", json={"action": action})
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True, resp.text


def _create_model(submit=True):
    resp = client.post("/api/model_simulation", json={"values": {
        "模拟主题": "夜班跨日海流验证", "模型类型": "FVCOM", "输入参数": "流场初始场",
        "模拟结果": "漂移轨迹吻合", "验证状态": "待验证", "操作人": "孙模型",
        "模拟日期": "2026-06-02", "备注说明": "夜班窗口验证",
    }})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True, body
    model_id = body["entry"]["id"]
    actions = ["开始模拟", "提交结果"] if submit else ["开始模拟"]
    for action in actions:
        resp = client.post(f"/api/model_simulation/{model_id}/actions", json={"action": action})
        assert resp.json()["ok"] is True, resp.text
    return model_id


def _validate(model_id, receipt_id, selected_ids=None):
    payload = {"receipt_id": receipt_id}
    if selected_ids is not None:
        payload["selected_ids"] = selected_ids
    resp = client.post(f"/api/model_simulation/{model_id}/validate", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestWindowSampling:
    """时段窗口取样：半开区间、稳定排序、回执签发。"""

    def test_half_open_window_sorted_with_receipt(self):
        payload = _sample()
        items = payload["items"]
        times = [item["测量时间"] for item in items]
        assert times == ["2026-06-01 23:00", "2026-06-01 23:30", "2026-06-02 00:30"]
        # 窗口含起点不含终点：01:00 的行进不了本轮
        assert "2026-06-02 01:00" not in times
        assert 9 not in [item["id"] for item in items]
        # 回执与窗口内容一致
        receipt = payload["receipt"]
        assert receipt["observation_ids"] == [item["id"] for item in items]
        assert receipt["station"]["站点编号"] == "BH-001"
        assert receipt["window"] == {
            "start": NIGHT_START, "end": NIGHT_END,
            "start_iso": "2026-06-01T23:00:00", "end_iso": "2026-06-02T01:00:00",
        }

    def test_same_second_readings_tiebreak_by_id(self):
        """同秒读数用测量身份(id)区分，排序稳定。"""
        payload = _sample(start="2026-06-03 23:00", end="2026-06-03 23:59")
        ids = [item["id"] for item in payload["items"]]
        assert ids == [12, 13]
        assert {item["测量时间"] for item in payload["items"]} == {"2026-06-03 23:00"}

    def test_speed_direction_from_same_reading(self):
        """回执里每条的流速流向必须来自同一条原始读数。"""
        payload = _sample()
        for obs in payload["receipt"]["observations"]:
            row = client.get(f"/api/current_measure/{obs['id']}").json()
            assert obs["流速数据"] == row["流速数据"]
            assert obs["流向数据"] == row["流向数据"]

    def test_rejected_lists_pending_and_neighbor(self):
        """窗口内仍待核验与邻站同名点都列入拒绝清单，不进合法集合。"""
        payload = _sample()
        rejected = {item["id"]: item["原因"] for item in payload["rejected"]}
        assert "待核验" in rejected[10]
        assert "邻站同名点" in rejected[11]
        ids = [item["id"] for item in payload["items"]]
        assert 10 not in ids and 11 not in ids

    def test_neighbor_record_belongs_to_its_own_station(self):
        """邻站同名点在邻站自己的窗口里是合法的；原站记录同样被反向拒绝。"""
        payload = _sample(station="BH-006")
        assert [item["id"] for item in payload["items"]] == [11]
        rejected = {item["id"]: item["原因"] for item in payload["rejected"]}
        assert "邻站同名点" in rejected[6]
        assert "BH-001" in rejected[6]

    def test_station_resolvable_by_code_and_name(self):
        by_name = _sample(station="黄海监测站")
        by_code = _sample(station="BH-001")
        assert by_name["receipt"]["receipt_id"] == by_code["receipt"]["receipt_id"]

    def test_invalid_window_params(self):
        resp = client.get("/api/current_measure/window", params={
            "station": STATION, "start": "2026-06-02 01:00", "end": NIGHT_START})
        assert resp.status_code == 422
        resp = client.get("/api/current_measure/window", params={
            "station": STATION, "start": "not-a-time", "end": NIGHT_END})
        assert resp.status_code == 422
        resp = client.get("/api/current_measure/window", params={
            "station": "不存在的站", "start": NIGHT_START, "end": NIGHT_END})
        assert resp.status_code == 404
        # 坏游标
        resp = client.get("/api/current_measure/window", params={
            "station": STATION, "start": NIGHT_START, "end": NIGHT_END, "cursor": "bad-cursor"})
        assert resp.status_code == 422


class TestKeysetPagination:
    """键集翻页：迟到补报不会顶掉午夜记录，不重不漏。"""

    def test_pagination_never_misses_midnight(self):
        start, end = "2026-06-10 23:00", "2026-06-11 01:00"
        id_a = _create_current("2026-06-10 23:00", speed="0.31", direction="北偏东5°")
        _verify_current(id_a)
        id_b = _create_current("2026-06-10 23:30", speed="0.33", direction="北偏东8°")
        _verify_current(id_b)
        id_d = _create_current("2026-06-11 00:30", speed="0.37", direction="东北15°")
        _verify_current(id_d)

        page1 = _sample(start=start, end=end, size=2)
        assert [item["id"] for item in page1["items"]] == [id_a, id_b]
        assert page1["has_more"] is True
        cursor = page1["next_cursor"]
        assert cursor

        # 翻页间隙，午夜整点补报一笔迟到海流并校验入库
        id_c = _create_current("2026-06-11 00:00", speed="0.35", direction="东北12°")
        _verify_current(id_c)

        page2 = _sample(start=start, end=end, size=2, cursor=cursor)
        ids2 = [item["id"] for item in page2["items"]]
        # 午夜这条记录必须出现在第二页，且没有重复
        assert ids2 == [id_c, id_d]
        assert page2["has_more"] is False
        assert page2["next_cursor"] is None
        assert [id_a, id_b] + ids2 == [id_a, id_b, id_c, id_d]

    def test_pagination_covers_whole_window_without_gaps(self):
        seen: list[int] = []
        cursor = None
        for _ in range(5):
            params = {"size": 1}
            if cursor:
                params["cursor"] = cursor
            page = _sample(**params)
            seen.extend(item["id"] for item in page["items"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert seen == [6, 7, 8]
        assert len(set(seen)) == 3


class TestReceiptFreshness:
    """回执新鲜度：同一时间范围出现两份观测集合时，回执须说明可否继续验证。"""

    def test_receipt_detail_links_measurements(self):
        """重新打开验证页面时，凭回执可从接口检查实际采用的测量条目和速向。"""
        payload = _sample()
        receipt_id = payload["receipt"]["receipt_id"]
        detail = client.get(f"/api/current_measure/receipts/{receipt_id}").json()
        assert detail["decision"] == "可继续验证"
        assert [obs["id"] for obs in detail["observations"]] == [6, 7, 8]
        for obs in detail["observations"]:
            row = client.get(f"/api/current_measure/{obs['id']}").json()
            assert (obs["流速数据"], obs["流向数据"]) == (row["流速数据"], row["流向数据"])

    def test_late_verified_record_marks_receipt_stale(self):
        payload = _sample()
        receipt_id = payload["receipt"]["receipt_id"]
        late_id = _create_current("2026-06-02 00:00", speed="0.45", direction="东北18°")
        _verify_current(late_id)
        detail = client.get(f"/api/current_measure/receipts/{receipt_id}").json()
        assert detail["decision"] == "需重查窗口"
        assert late_id in detail["current_observation_ids"]

    def test_late_unverified_record_keeps_receipt_fresh(self):
        """迟到但仍待核验的记录不改变合法集合，回执仍可继续验证。"""
        payload = _sample()
        receipt_id = payload["receipt"]["receipt_id"]
        _create_current("2026-06-02 00:00")  # 待测量，未校验
        detail = client.get(f"/api/current_measure/receipts/{receipt_id}").json()
        assert detail["decision"] == "可继续验证"

    def test_receipt_not_found(self):
        assert client.get("/api/current_measure/receipts/WR-UNKNOWN").status_code == 404


class TestModelValidation:
    """凭回执验证模型：暂扣、拒绝、确认窗口快照。"""

    def test_night_shift_late_record_scenario(self):
        """完整夜班场景：迟到记录暂扣一次验证响应，恢复重查后确认窗口。"""
        # 1. 模型员翻页浏览夜班窗口，拿到时段取样回执
        payload = _sample()
        receipt = payload["receipt"]
        assert receipt["observation_ids"] == [6, 7, 8]

        # 2. 模拟记录进入已提交
        model_id = _create_model()

        # 3. 午夜整点补报一笔迟到海流并校验入库
        late_id = _create_current("2026-06-02 00:00", speed="0.45", direction="东北18°")
        _verify_current(late_id)

        # 4. 凭已翻过的窗口回执提交验证 → 响应暂扣，需重查窗口
        body = _validate(model_id, receipt["receipt_id"])
        assert body["ok"] is False
        assert body["decision"] == "需重查窗口"
        assert late_id in body["current_observation_ids"]
        assert body["receipt_observation_ids"] == [6, 7, 8]
        # 暂扣期间模型状态不被改变
        assert client.get(f"/api/model_simulation/{model_id}").json()["status"] == "已提交"
        assert client.get(f"/api/model_simulation/{model_id}/validation-window").status_code == 404

        # 5. 回执详情同样说明需重查
        detail = client.get(f"/api/current_measure/receipts/{receipt['receipt_id']}").json()
        assert detail["decision"] == "需重查窗口"

        # 6. 恢复后重新取样：新回执包含 00:00 迟到记录，01:00 终点行仍未进本轮
        payload2 = _sample()
        receipt2 = payload2["receipt"]
        assert receipt2["receipt_id"] != receipt["receipt_id"]
        assert receipt2["observation_ids"] == [6, 7, late_id, 8]
        times2 = [obs["测量时间"] for obs in receipt2["observations"]]
        assert "2026-06-02 00:00" in times2
        assert "2026-06-02 01:00" not in times2
        assert 9 not in receipt2["observation_ids"]

        # 7. 凭新回执验证通过
        body = _validate(model_id, receipt2["receipt_id"])
        assert body["ok"] is True
        assert body["decision"] == "验证通过"
        assert body["entry"]["status"] == "已验证"
        assert body["entry"]["验证窗口回执"] == receipt2["receipt_id"]

        # 8. 已确认验证窗口完整列出本次纳入的合法观测身份及其原始时刻
        confirmed = client.get(f"/api/model_simulation/{model_id}/validation-window").json()
        assert confirmed["observation_ids"] == [6, 7, late_id, 8]
        assert [obs["测量时间"] for obs in confirmed["observations"]] == [
            "2026-06-01 23:00", "2026-06-01 23:30", "2026-06-02 00:00", "2026-06-02 00:30",
        ]
        assert all(
            obs["流速数据"] and obs["流向数据"] for obs in confirmed["observations"]
        )

        # 9. 再补一笔更迟的数据：已确认窗口回查不受后补数据影响
        later_id = _create_current("2026-06-02 00:45", speed="0.49", direction="东北28°")
        _verify_current(later_id)
        confirmed2 = client.get(f"/api/model_simulation/{model_id}/validation-window").json()
        assert confirmed2["observation_ids"] == confirmed["observation_ids"]
        assert confirmed2["fingerprint"] == confirmed["fingerprint"]

        # 10. 已验证的模型不允许重复验证
        body = _validate(model_id, receipt2["receipt_id"])
        assert body["ok"] is False
        assert body["decision"] == "拒绝计算"

    def test_reject_pending_manual_selection(self):
        """手选仍待核验的记录，拒绝计算验证结果。"""
        payload = _sample()
        model_id = _create_model()
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[6, 10])
        assert body["ok"] is False
        assert body["decision"] == "拒绝计算"
        reasons = {item["id"]: item["原因"] for item in body["rejections"]}
        assert "待核验" in reasons[10]
        # 拒绝后模型仍在已提交，未产生确认窗口
        assert client.get(f"/api/model_simulation/{model_id}").json()["status"] == "已提交"
        assert client.get(f"/api/model_simulation/{model_id}/validation-window").status_code == 404

    def test_reject_neighbor_same_name_point_then_return(self):
        """误选邻站同名点被拒绝；处理完再返回原站查询结果不变。"""
        payload = _sample()
        model_id = _create_model()
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[6, 11])
        assert body["ok"] is False
        assert body["decision"] == "拒绝计算"
        reasons = {item["id"]: item["原因"] for item in body["rejections"]}
        assert "邻站同名点" in reasons[11]
        assert "BH-006" in reasons[11]
        # 处理完误选记录后返回原站查询：合法集合与回执都不变
        again = _sample()
        assert [item["id"] for item in again["items"]] == [6, 7, 8]
        assert again["receipt"]["receipt_id"] == payload["receipt"]["receipt_id"]
        # 用合法子集重新提交可以通过
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[6, 7, 8])
        assert body["ok"] is True
        confirmed = client.get(f"/api/model_simulation/{model_id}/validation-window").json()
        assert confirmed["observation_ids"] == [6, 7, 8]

    def test_reject_unknown_or_out_of_window_selection(self):
        payload = _sample()
        model_id = _create_model()
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[6, 9999])
        assert body["ok"] is False
        reasons = {item["id"]: item["原因"] for item in body["rejections"]}
        assert "不存在" in reasons[9999]
        # 窗口外记录（01:00 终点行）同样被拒绝
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[6, 9])
        reasons = {item["id"]: item["原因"] for item in body["rejections"]}
        assert "不在回执窗口内" in reasons[9]

    def test_model_not_submitted_refused(self):
        payload = _sample()
        model_id = _create_model(submit=False)  # 仅到 模拟中
        body = _validate(model_id, payload["receipt"]["receipt_id"])
        assert body["ok"] is False
        assert body["decision"] == "拒绝计算"
        assert "提交" in body["message"]

    def test_validate_with_unknown_receipt_404(self):
        model_id = _create_model()
        resp = client.post(
            f"/api/model_simulation/{model_id}/validate",
            json={"receipt_id": "WR-UNKNOWN"},
        )
        assert resp.status_code == 404

    def test_confirmed_window_404_when_not_validated(self):
        model_id = _create_model()
        resp = client.get(f"/api/model_simulation/{model_id}/validation-window")
        assert resp.status_code == 404

    def test_partial_selection_confirmed_window_lists_only_chosen(self):
        """手选合法子集验证时，确认窗口只列出本次纳入的观测。"""
        payload = _sample()
        model_id = _create_model()
        body = _validate(model_id, payload["receipt"]["receipt_id"], selected_ids=[7, 8])
        assert body["ok"] is True
        confirmed = client.get(f"/api/model_simulation/{model_id}/validation-window").json()
        assert confirmed["observation_ids"] == [7, 8]
        assert [obs["测量时间"] for obs in confirmed["observations"]] == [
            "2026-06-01 23:30", "2026-06-02 00:30",
        ]
