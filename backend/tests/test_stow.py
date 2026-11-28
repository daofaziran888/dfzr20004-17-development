"""装载拆配业务测试：批量拆配、舱容冲突、不可拆约束、装船锁定、回执校验、分段续做。

每个用例都从干净的内存仓库开始（``reset_store``），避免舱容和回执互相污染。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_store():
    """每个用例重置内存仓库，舱容从零开始配置。"""
    store.__init__()
    yield
    store.__init__()


def _manifest(name: str, weight: float, **flags) -> int:
    resp = client.post("/api/cargo_manifest", json={
        "values": {
            "货物品名": name, "托运重量": weight,
            "装货港": "重庆朝天门", "卸货港": "武汉阳逻港", **flags,
        }
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"], data["message"]
    return int(data["entry"]["id"])


def _holds(front: float, back: float) -> None:
    resp = client.put("/api/stow/holds", json={
        "holds": [{"舱位": "前舱", "舱容": front}, {"舱位": "后舱", "舱容": back}],
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"], resp.json()


def _batch(ids: list[int], allocations: list[dict] | None = None) -> dict:
    resp = client.post("/api/stow/receipts", json={
        "manifest_ids": ids, "allocations": allocations,
    })
    return {"http_status": resp.status_code, **resp.json()}


def _line(receipt: dict, manifest_id: int) -> dict:
    return next(l for l in receipt["manifest_lines"] if l["manifest_id"] == manifest_id)


def _hold(receipt: dict, name: str) -> dict:
    return next(h for h in receipt["holds"] if h["舱位"] == name)


# ── 批量拆配与逐票分舱 ────────────────────────────────────────────────

def test_batch_auto_split_reports_each_manifest_and_remainder():
    """25 吨封签票 + 两张 12 吨可拆票，前后舱余量 27 / 17：逐票给出分舱与余量。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    a = _manifest("散煤甲", 12)
    b = _manifest("散煤乙", 12)
    _holds(27, 17)

    receipt = _batch([seal, a, b])
    assert receipt["http_status"] == 200 and receipt["ok"], receipt
    assert receipt["回执编号"].startswith("STOW-")

    seal_line = _line(receipt, seal)
    assert seal_line["可拆配"] is False and seal_line["海关封签"] is True
    # 封签票整票只在一个舱
    assert len(seal_line["舱位"]) == 1
    assert seal_line["已安排重量"] + seal_line["未安排重量"] == pytest.approx(25)

    total_allocated = 0.0
    for mid, weight in ((seal, 25), (a, 12), (b, 12)):
        line = _line(receipt, mid)
        allocated = sum(h["weight"] for h in line["舱位"])
        assert allocated == pytest.approx(line["已安排重量"])
        assert line["已安排重量"] + line["未安排重量"] == pytest.approx(weight)
        total_allocated += allocated
    # 货量 49 吨，舱容 44 吨：两舱占满，最后一票剩 5 吨未安排
    assert total_allocated == pytest.approx(44)
    assert _line(receipt, b)["未安排重量"] == pytest.approx(5)
    assert len(_line(receipt, b)["舱位"]) == 2
    assert receipt["未安排重量"] == pytest.approx(5)
    for hold in ("前舱", "后舱"):
        assert _hold(receipt, hold)["剩余"] == pytest.approx(0)
    assert receipt["守恒"] is True


def test_oversized_batch_leaves_unallocated_remainder():
    """货量超过舱容时，装不下的部分逐票列为未安排，不丢重量。"""
    m1 = _manifest("大件A", 30)
    m2 = _manifest("大件B", 20)
    _holds(25, 10)

    receipt = _batch([m1, m2])
    assert receipt["http_status"] == 200, receipt
    assert receipt["未安排重量"] == pytest.approx(15)
    assert receipt["守恒"] is True
    for mid, weight in ((m1, 30), (m2, 20)):
        line = _line(receipt, mid)
        assert line["已安排重量"] + line["未安排重量"] == pytest.approx(weight)
    # 两舱都被占满
    assert _hold(receipt, "前舱")["剩余"] == pytest.approx(0)
    assert _hold(receipt, "后舱")["剩余"] == pytest.approx(0)


# ── 不可拆约束 ────────────────────────────────────────────────────────

def test_seal_manifest_cannot_be_split_across_holds():
    """海关封签票显式分到两个舱必须被拒绝。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    _holds(27, 17)

    receipt = _batch([seal], allocations=[
        {"manifest_id": seal, "舱位": "前舱", "weight": 12},
        {"manifest_id": seal, "舱位": "后舱", "weight": 13},
    ])
    assert receipt["http_status"] == 400
    assert receipt["ok"] is False
    assert "不可拆" in receipt["message"]


def test_marked_non_splittable_manifest_cannot_be_split():
    """可拆配=否 的运单同样不能分派到两个舱。"""
    m = _manifest("整件设备", 20, 可拆配=False)
    _holds(30, 30)

    receipt = _batch([m], allocations=[
        {"manifest_id": m, "舱位": "前舱", "weight": 10},
        {"manifest_id": m, "舱位": "后舱", "weight": 10},
    ])
    assert receipt["http_status"] == 400
    assert "不可拆" in receipt["message"]

    # 整票落一个舱则通过
    ok = _batch([m], allocations=[{"manifest_id": m, "舱位": "后舱", "weight": 20}])
    assert ok["http_status"] == 200 and ok["ok"], ok
    assert _line(ok, m)["未安排重量"] == pytest.approx(0)


# ── 舱容冲突 ──────────────────────────────────────────────────────────

def test_three_simultaneous_plans_conflict_on_hold_capacity():
    """三份安排同时占用前后舱，后到的检出余量不足而报冲突。"""
    from app.services import stow as stow_service

    ms = [_manifest(f"同时货{i}", 20) for i in range(3)]
    _holds(27, 17)

    results: list[tuple[str, object]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(3)

    def submit(mid: int) -> None:
        barrier.wait()
        try:
            receipt = stow_service.create_batch(
                [mid],
                allocations=[
                    {"manifest_id": mid, "舱位": "前舱", "weight": 12},
                    {"manifest_id": mid, "舱位": "后舱", "weight": 8},
                ],
            )
            with lock:
                results.append(("ok", receipt))
        except stow_service.StowError as exc:
            with lock:
                results.append(("conflict", exc))

    threads = [threading.Thread(target=submit, args=(mid,)) for mid in ms]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    accepted = [r for r in results if r[0] == "ok"]
    rejected = [r for r in results if r[0] == "conflict"]
    assert len(accepted) == 2, results
    assert len(rejected) == 1, results
    conflict = rejected[0][1]
    assert conflict.status == 409
    assert conflict.payload["conflicts"][0]["舱位"] == "前舱"

    holds = {h["舱位"]: h for h in client.get("/api/stow/holds").json()["holds"]}
    assert holds["前舱"]["已占用"] == pytest.approx(24)
    assert holds["后舱"]["已占用"] == pytest.approx(16)
    assert holds["前舱"]["剩余"] == pytest.approx(3)
    assert holds["后舱"]["剩余"] == pytest.approx(1)


def test_explicit_over_capacity_returns_409_with_conflicts():
    """显式分舱超出舱容直接返回 409，并列出各舱超出量。"""
    m = _manifest("超舱货", 40)
    _holds(27, 17)

    receipt = _batch([m], allocations=[{"manifest_id": m, "舱位": "前舱", "weight": 40}])
    assert receipt["http_status"] == 409
    assert receipt["conflicts"][0]["舱位"] == "前舱"
    assert receipt["conflicts"][0]["超出重量"] == pytest.approx(13)
    # 冲突不落账
    assert client.get("/api/stow/receipts").json()["items"] == []


def test_explicit_split_over_original_weight_rejected():
    """分舱重量之和不能超过运单原重量。"""
    m = _manifest("小票", 10)
    _holds(30, 30)
    receipt = _batch([m], allocations=[
        {"manifest_id": m, "舱位": "前舱", "weight": 8},
        {"manifest_id": m, "舱位": "后舱", "weight": 5},
    ])
    assert receipt["http_status"] == 400
    assert "超过原重量" in receipt["message"]


# ── 装船 / 撤回 / 可安排重量 ──────────────────────────────────────────

def test_ship_then_withdraw_keeps_shipped_share():
    """确认一份装船后撤回剩余，已装船份额不退回，逐票核对可安排重量。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    a = _manifest("散煤甲", 12)
    b = _manifest("散煤乙", 12)
    _holds(27, 17)

    receipt = _batch([seal, a, b])
    receipt_id = receipt["id"]
    before = {line["manifest_id"]: line for line in receipt["manifest_lines"]}
    alloc_a = next(h for h in before[a]["舱位"] if h["weight"] > 0)

    # 确认封签票装船
    shipped = client.post(f"/api/stow/receipts/{receipt_id}/ship",
                          json={"manifest_id": seal}).json()
    assert shipped["ok"] and shipped["本次装船重量"] == pytest.approx(25)
    assert shipped["status"] == "部分装船"

    # 撤回剩余
    withdrawn = client.post(f"/api/stow/receipts/{receipt_id}/withdraw", json={}).json()
    assert withdrawn["ok"]
    assert withdrawn["本次撤回重量"] == pytest.approx(19)
    assert withdrawn["已装船重量"] == pytest.approx(25)

    lines = {line["manifest_id"]: line for line in withdrawn["manifest_lines"]}
    # 封签票已装 25，可安排 0；两张可拆票各 12 全部可再安排
    assert lines[seal]["已装船重量"] == pytest.approx(25)
    assert lines[seal]["可安排重量"] == pytest.approx(0)
    assert lines[seal]["已撤回重量"] == pytest.approx(0)
    assert lines[a]["已装船重量"] == pytest.approx(0)
    assert lines[a]["可安排重量"] == pytest.approx(12)
    assert lines[b]["可安排重量"] == pytest.approx(12)
    # 守恒：已安排 + 未安排 + 已撤回 = 原重量
    for mid, weight in ((seal, 25), (a, 12), (b, 12)):
        line = lines[mid]
        assert line["已安排重量"] + line["未安排重量"] + line["已撤回重量"] == pytest.approx(weight)
        assert line["守恒"] is True

    # 撤回后舱容只释放未装船部分
    holds = {h["舱位"]: h for h in withdrawn["holds"]}
    front_occupied = holds["前舱"]["已占用"]
    assert front_occupied == pytest.approx(25)  # 只有封签票占着前舱
    assert holds["前舱"]["剩余"] == pytest.approx(2)
    assert holds["后舱"]["剩余"] == pytest.approx(17)

    # 再次撤回没有可退份额：明确拒绝，已装船 25 吨不会重复退回
    again = client.post(f"/api/stow/receipts/{receipt_id}/withdraw", json={"manifest_id": seal})
    assert again.status_code == 404
    assert again.json()["ok"] is False
    final = client.get(f"/api/stow/receipts/{receipt_id}").json()
    assert final["已装船重量"] == pytest.approx(25)
    assert final["已撤回重量"] == pytest.approx(19)
    assert _line(final, seal)["可安排重量"] == pytest.approx(0)

    # 运单层面的可安排重量
    manifest = client.get(f"/api/stow/manifest/{seal}").json()
    assert manifest["已装船重量"] == pytest.approx(25)
    assert manifest["可安排重量"] == pytest.approx(0)
    assert client.get(f"/api/stow/manifest/{a}").json()["可安排重量"] == pytest.approx(12)


def test_partial_ship_only_locks_shipped_weight():
    """只装一部分时，装船份额锁定、剩余份额仍可撤回。"""
    m = _manifest("分批货", 20)
    _holds(30, 10)
    receipt = _batch([m])
    rid = receipt["id"]

    shipped = client.post(f"/api/stow/receipts/{rid}/ship",
                          json={"manifest_id": m, "weight": 8}).json()
    assert shipped["本次装船重量"] == pytest.approx(8)
    line = _line(shipped, m)
    assert line["已装船重量"] == pytest.approx(8)
    assert line["可安排重量"] == pytest.approx(12)

    withdrawn = client.post(f"/api/stow/receipts/{rid}/withdraw", json={}).json()
    assert withdrawn["本次撤回重量"] == pytest.approx(12)
    line = _line(withdrawn, m)
    assert line["已装船重量"] == pytest.approx(8)
    assert line["已安排重量"] + line["未安排重量"] + line["已撤回重量"] == pytest.approx(20)
    assert line["守恒"] is True


# ── 配载方案逐票校验 ──────────────────────────────────────────────────

def test_load_plan_verifies_against_linked_receipt():
    """装船生成配载方案后，按关联回执逐票逐舱校验重量。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    a = _manifest("散煤甲", 12)
    b = _manifest("散煤乙", 12)
    _holds(27, 17)
    receipt = _batch([seal, a, b])
    rid = receipt["id"]
    lines = {line["manifest_id"]: line for line in receipt["manifest_lines"]}

    shipped = client.post(f"/api/stow/receipts/{rid}/ship", json={"manifest_id": seal}).json()
    plan_ids = shipped["load_plan_ids"]
    assert len(plan_ids) == 1

    verification = client.get(f"/api/stow/load-plan/{plan_ids[0]}/verify").json()
    assert verification["found"] and verification["ok"], verification
    assert verification["receipt_id"] == rid
    assert verification["manifest_id"] == seal
    assert verification["原重量"] == pytest.approx(25)
    assert verification["已装船重量"] == pytest.approx(25)
    assert verification["已安排重量"] + verification["未安排重量"] + \
        verification["已撤回重量"] == pytest.approx(25)

    # 舱位分配文本应能拆回与回执一致的逐舱重量
    plan = client.get(f"/api/load_plan/{plan_ids[0]}").json()
    expected = {h["舱位"]: h["weight"] for h in lines[seal]["舱位"]}
    verified = {line["舱位"]: line["配载方案重量"] for line in verification["lines"]}
    assert verified == pytest.approx(expected)
    assert plan["stow_receipt_id"] == rid
    assert all(check["ok"] for check in verification["checks"])

    # 篡改配载方案后校验应报差异
    store.find("load_plan", plan_ids[0])["舱位分配"] = "前舱24吨"
    tampered = client.get(f"/api/stow/load-plan/{plan_ids[0]}/verify").json()
    assert tampered["ok"] is False
    assert any(not line["ok"] for line in tampered["lines"])


def test_load_plan_without_receipt_fails_verification():
    """未关联回执的旧配载方案无法按回执校验。"""
    plan_id = client.post("/api/load_plan", json={"values": {
        "装载顺序": "旧方案", "舱位分配": "1号舱100吨", "cargo_manifest_id": 1,
    }}).json()["entry"]["id"]
    result = client.get(f"/api/stow/load-plan/{plan_id}/verify").json()
    assert result["found"] is True
    assert result["ok"] is False
    assert "未关联" in result["message"]


# ── 分段续做 ──────────────────────────────────────────────────────────

def test_continuation_separates_in_hold_and_not_yet_called():
    """已在舱的货和还没叫装的货分开返回，可分别续做。"""
    m1 = _manifest("在舱货", 20)
    m2 = _manifest("待叫装货", 15)
    _holds(30, 10)
    receipt = _batch([m1, m2])
    assert receipt["未安排重量"] == pytest.approx(0)
    rid = receipt["id"]

    client.post(f"/api/stow/receipts/{rid}/ship", json={"manifest_id": m1, "weight": 12})

    continuation = client.get(f"/api/stow/receipts/{rid}/continuation").json()
    assert continuation["ok"]
    in_hold = continuation["in_hold"]
    awaiting = continuation["awaiting_load"]
    assert any(item["manifest_id"] == m1 and item["shipped_weight"] == pytest.approx(12)
               for item in in_hold)
    # m1 剩余 8 吨 + m2 全部 15 吨仍在待叫装
    assert sum(item["unshipped_weight"] for item in awaiting) == pytest.approx(23)
    summary = {item["manifest_id"]: item for item in continuation["manifests"]}
    assert summary[m1]["已在舱"] == pytest.approx(12)
    assert summary[m1]["待叫装"] == pytest.approx(8)
    assert summary[m2]["待叫装"] == pytest.approx(15)


def test_reallocate_after_withdraw_reuses_freed_capacity():
    """撤回释放舱容后，未安排份额可重新拆配，已在舱份额保持不动。"""
    big = _manifest("整批煤", 40)
    _holds(25, 10)  # 共 35，初始必然有 5 吨未安排
    receipt = _batch([big])
    assert receipt["未安排重量"] == pytest.approx(5)
    rid = receipt["id"]

    # 未安排部分先重新拆配：没有新增舱容，仍是 5 吨未安排
    still = client.post(f"/api/stow/receipts/{rid}/reallocate", json={}).json()
    assert still["未安排重量"] == pytest.approx(5)

    # 扩大舱容后再续配即可全部落舱
    _holds(30, 15)
    done = client.post(f"/api/stow/receipts/{rid}/reallocate", json={}).json()
    line = _line(done, big)
    assert line["未安排重量"] == pytest.approx(0)
    assert line["已安排重量"] == pytest.approx(40)
    assert line["守恒"] is True

    # 判重：装船一份后撤回剩余，再续配只能补未装部分
    client.post(f"/api/stow/receipts/{rid}/ship", json={"manifest_id": big, "weight": 20})
    client.post(f"/api/stow/receipts/{rid}/withdraw", json={})
    after = client.get(f"/api/stow/receipts/{rid}").json()
    line = _line(after, big)
    assert line["已装船重量"] == pytest.approx(20)
    assert line["可安排重量"] == pytest.approx(20)
    assert line["已安排重量"] + line["未安排重量"] + line["已撤回重量"] == pytest.approx(40)

    regrown = client.post(f"/api/stow/receipts/{rid}/reallocate", json={}).json()
    line = _line(regrown, big)
    # 已装 20 吨仍在舱，加上重新拆配的 20 吨，共 40 吨已安排
    assert line["已装船重量"] == pytest.approx(20)
    assert line["已安排重量"] == pytest.approx(40)
    assert line["已撤回重量"] == pytest.approx(0)
    assert line["守恒"] is True


def test_reallocate_after_ship_does_not_replan_shipped_share():
    """装船后退回剩余、再续配，只重排退回的份额，不把原重量重复安排。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    a = _manifest("散煤甲", 12)
    b = _manifest("散煤乙", 12)
    _holds(27, 17)
    rid = _batch([seal, a, b])["id"]

    client.post(f"/api/stow/receipts/{rid}/ship", json={"manifest_id": seal})
    first = client.post(f"/api/stow/receipts/{rid}/withdraw", json={}).json()
    assert first["已装船重量"] == pytest.approx(25)

    replanned = client.post(f"/api/stow/receipts/{rid}/reallocate", json={}).json()
    assert replanned["已装船重量"] == pytest.approx(25)
    # 退回的 19 吨重新落舱后，只有 5 吨仍安排不下（25 + 12 + 12 = 49 > 44）
    assert replanned["未安排重量"] == pytest.approx(5)
    assert replanned["已撤回重量"] == pytest.approx(0)
    for mid, weight in ((seal, 25), (a, 12), (b, 12)):
        line = _line(replanned, mid)
        assert line["已安排重量"] + line["未安排重量"] + line["已撤回重量"] == pytest.approx(weight)
        assert line["守恒"] is True
    # 舱容不会因为续配被超占或凭空多出来
    for hold in replanned["holds"]:
        assert hold["已占用"] <= hold["舱容"] + 1e-6


def test_continuation_after_withdraw_separates_shipped_from_remaining():
    """装船并撤回后，已在舱的份额和可再叫装的份额分开返回。"""
    seal = _manifest("封签钢卷", 25, 海关封签=True)
    a = _manifest("散煤甲", 12)
    b = _manifest("散煤乙", 12)
    _holds(27, 17)
    rid = _batch([seal, a, b])["id"]
    client.post(f"/api/stow/receipts/{rid}/ship", json={"manifest_id": seal})
    client.post(f"/api/stow/receipts/{rid}/withdraw", json={})

    continuation = client.get(f"/api/stow/receipts/{rid}/continuation").json()
    summary = {item["manifest_id"]: item for item in continuation["manifests"]}
    assert summary[seal]["已在舱"] == pytest.approx(25)
    assert summary[seal]["可安排重量"] == pytest.approx(0)
    assert summary[a]["已在舱"] == pytest.approx(0)
    assert summary[a]["已撤回"] == pytest.approx(12)
    assert summary[a]["可安排重量"] == pytest.approx(12)
    # 撤回的份额不在「已在舱」里重复出现
    assert sum(item["shipped_weight"] for item in continuation["in_hold"]) == pytest.approx(25)
    assert all(item["manifest_id"] != seal for item in continuation["unallocated"])


# ── 舱容配置 ──────────────────────────────────────────────────────────

def test_hold_capacity_cannot_shrink_below_occupied():
    """有货物的舱不能把舱容改小到已占用以下，也不能直接删掉。"""
    m = _manifest("占舱货", 20)
    _holds(27, 17)
    _batch([m])

    resp = client.put("/api/stow/holds", json={
        "holds": [{"舱位": "前舱", "舱容": 10}, {"舱位": "后舱", "舱容": 17}],
    })
    assert resp.status_code == 400
    assert resp.json()["ok"] is False
    assert "已占用" in resp.json()["message"]

    resp = client.put("/api/stow/holds", json={
        "holds": [{"舱位": "后舱", "舱容": 17}],
    })
    assert resp.status_code == 400
    assert resp.json()["ok"] is False
    assert "不能直接移除" in resp.json()["message"]


def test_batch_requires_configured_capacity():
    """没有配置舱容时批量拆配给出明确提示，而不是静默丢货。"""
    m = _manifest("无舱货", 10)
    receipt = _batch([m])
    assert receipt["http_status"] == 400
    assert "舱容" in receipt["message"]


def test_batch_marks_selected_manifests_confirmed():
    """批量拆配一次完成多张运单签收，省去逐张签收。"""
    draft = client.post("/api/cargo_manifest", json={"values": {
        "货物品名": "草稿货", "托运重量": 10, "装货港": "A", "卸货港": "B",
    }}).json()["entry"]
    assert draft["status"] == "草稿"
    _holds(20, 20)
    _batch([draft["id"]])
    signed = client.get(f"/api/cargo_manifest/{draft['id']}").json()
    assert signed["status"] == "已确认"
    assert signed["pending"] is False
