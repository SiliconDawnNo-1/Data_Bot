#!/usr/bin/env python3
"""Web 工作台浏览器冒烟验证（真实引擎 + 系统 Chrome，可重复运行）。

用法：
    uv run --with playwright python scripts/verify_web_console.py --base http://127.0.0.1:8001

覆盖：身份与 RLS、白盒推导、表格/图表、部分未就绪、澄清后续跑、
诊断面板、反馈、KPI 看板、认证技能、订阅快照、纠偏治理弹窗、移动端无横向溢出。
产物：artifacts/frontend-refactor/verify/*.png 与 summary.json。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "frontend-refactor" / "verify"

checks: list[dict[str, object]] = []
console_errors: list[str] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    checks.append({"check": name, "ok": ok, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def shot(page: Page, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)


def shot_locator(locator, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    locator.screenshot(path=str(OUT / f"{name}.png"))


def wait_idle(page: Page) -> None:
    page.wait_for_load_state("networkidle")


def open_console(page: Page, base: str) -> None:
    page.goto(f"{base}/console/", wait_until="networkidle")
    expect(page.locator("#conn-badge")).to_have_text("在线", timeout=15_000)
    expect(page.locator(".empty-state")).to_be_visible(timeout=10_000)


def ask(page: Page, query: str) -> None:
    page.fill("#query-input", query)
    page.click("#send-button")


def latest_run(page: Page):
    return page.locator(".thread").last.locator(".run").last


def wait_run_done(page: Page) -> None:
    expect(latest_run(page).locator("[data-run-status]")).not_to_have_text("运行中", timeout=45_000)
    expect(latest_run(page).locator("[data-run-status]")).not_to_have_text("等待澄清", timeout=5_000)


def switch_user(page: Page, user: str) -> None:
    page.select_option("#user-select", user)
    expect(page.locator("#conn-badge")).to_have_text("在线", timeout=15_000)
    expect(page.locator(".empty-state")).to_be_visible(timeout=10_000)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=not args.headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: console_errors.append(str(exc)))

        try:
            # 1. 身份、RLS 与基础问数
            open_console(page, args.base)
            shot(page, "01-empty")
            expect(page.locator("#identity-scope")).to_contain_text("CN_EAST")
            record("bootstrap 在线且 RLS 范围可见", True, "u_sales_east → CN_EAST")

            ask(page, "销售部2026年10月各销售大区净收入")
            wait_run_done(page)
            run = latest_run(page)
            expect(run.locator(".table-block table")).to_be_visible(timeout=30_000)
            expect(run.locator(".receipt-card")).to_be_visible(timeout=15_000)
            receipt_text = run.locator(".receipt-card").inner_text()
            record("华东销售 RLS 回执注入", "SCOPED:CN_EAST" in receipt_text, receipt_text[:120])
            rows = run.locator(".table-block tbody tr").count()
            record("钻取结果表渲染", rows >= 1, f"{rows} 行")
            shot(page, "02-rls-result")

            # 2. 高管未锁账：部分未就绪必须显式空值
            switch_user(page, "u_exec_ceo")
            ask(page, "2026年11月财务口径净收入")
            wait_run_done(page)
            run = latest_run(page)
            expect(run.locator(".table-block table")).to_be_visible(timeout=30_000)
            body_text = run.inner_text()
            record("部分未就绪凭证可见", "部分未就绪" in body_text, "")
            table_text = run.locator(".table-block").inner_text()
            record(
                "未就绪空值不当 0",
                "未就绪" in table_text and "DATA_NOT_READY" not in table_text and "—" in table_text,
                table_text.replace("\n", " ")[:120],
            )
            shot(page, "03-partial-not-ready")
            shot_locator(run, "03-partial-run")

            # 3. 图表：高管权限下多行钻取
            ask(page, "销售部2026年10月各销售大区净收入")
            wait_run_done(page)
            run = latest_run(page)
            expect(run.locator(".chart canvas")).to_be_visible(timeout=30_000)
            expect(run.locator(".chart[data-ready='true']")).to_be_visible(timeout=30_000)
            bound_rows = run.locator(".chart").last.get_attribute("data-rows")
            record("ECharts 图表绑定真实数据", bool(bound_rows) and int(bound_rows) >= 2, f"rows={bound_rows}")
            shot(page, "04-chart")
            shot_locator(run, "04-chart-run")

            # 4. 未定义阈值 → 澄清 → 同一条提问内继续运行
            ask(page, "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？")
            expect(page.locator(".thread").last.locator(".clarify-card")).to_be_visible(timeout=30_000)
            record("澄清卡出现", True, "UNDEFINED_THRESHOLD_CONSTANT")
            shot(page, "05-clarification")
            page.locator(".thread").last.locator(".clarify-option", has_text="60 分").click()
            wait_run_done(page)
            thread = page.locator(".thread").last
            expect(thread.locator(".run")).to_have_count(2, timeout=30_000)
            record("澄清答案在同步内续跑", True, "2 次运行")
            expect(thread.locator(".clarify-resolved")).to_be_visible()
            record("原澄清卡标记已选择", True, "")
            expect(thread.locator(".run").last.locator(".table-block table")).to_be_visible(timeout=30_000)
            record("澄清后续跑返回 What-If 结果", True, "")

            # 5. 诊断面板与反馈
            latest_run(page).locator('[data-action="diagnose"]').click()
            expect(page.locator("#inspector-body")).to_contain_text("白盒诊断", timeout=20_000)
            page.wait_for_function(
                "() => /L0_CACHE_KV|L1_FAST_OLAP|L2_HEAVY_FEDERATED|L2_RCA_SKILL/.test(document.querySelector('#inspector-body').innerText)",
                timeout=20_000,
            )
            inspector_text = page.locator("#inspector-body").inner_text()
            record(
                "诊断面板展示车道与 Gate",
                "车道" in inspector_text and "Gate 1" in inspector_text,
                inspector_text.replace("\n", " ")[:100],
            )
            page.locator("#inspector-body").get_by_role("button", name="有帮助").click()
            expect(page.locator("#inspector-body")).to_contain_text("已记录", timeout=15_000)
            record("结果反馈提交", True, "")
            shot(page, "06-inspector")

            # 6. 纠偏弹窗（只验证可打开与模板，不写库）
            latest_run(page).locator(".step .fix").first.click()
            expect(page.locator("#modal-backdrop")).to_be_visible()
            patch = page.input_value("#correction-patch")
            record("纠偏弹窗与结构化模板", patch.strip().startswith("{") and "filter_binding" in patch, patch[:80])
            page.click("#correction-cancel")
            expect(page.locator("#modal-backdrop")).to_be_hidden()

            # 7. KPI 看板
            page.click('[data-view="kpi"]')
            expect(page.locator("#view-kpi")).to_be_visible()
            expect(page.locator(".kpi-card").first).to_be_visible(timeout=20_000)
            expect(page.locator(".kpi-card").first).not_to_contain_text("加载中")
            expect(page.locator(".kpi-card h3").first).to_contain_text("净收入")
            value_text = page.locator(".kpi-value").first.inner_text()
            record("KPI 卡片含业务标题与数值", value_text.strip() != "" and "未就绪" not in value_text, value_text)
            shot(page, "07-kpi")

            # 8. 认证技能：发起 → 槽位就绪 → 执行
            page.click('[data-view="skills"]')
            expect(page.locator("#view-skills")).to_be_visible()
            skill = page.locator(".skill-card").filter(has_text="营收异动诊断").first
            expect(skill).to_be_visible(timeout=20_000)
            skill.get_by_role("button", name="发起技能会话").click()
            expect(skill.locator(".badge").filter(has_text="槽位就绪")).to_be_visible(timeout=20_000)
            record("技能会话槽位就绪", True, "营收异动诊断")
            skill.get_by_role("button", name=re.compile("执行剧本")).click()
            expect(skill.locator(".badge").filter(has_text="探索性").first).to_be_visible(timeout=45_000)
            expect(skill.locator(".table-block table").first).to_be_visible(timeout=20_000)
            record("技能剧本真实执行", True, "")
            shot(page, "08-skills")
            shot_locator(skill, "08-skill-result")

            # 9. 订阅快照
            page.click('[data-view="subscriptions"]')
            expect(page.locator("#view-subscriptions")).to_be_visible()
            sub = page.locator(".sub-card").first
            expect(sub).to_be_visible(timeout=20_000)
            sub.get_by_role("button", name="运行 ").click()
            expect(sub.locator(".sub-result")).to_contain_text("SUCCESS", timeout=30_000)
            sub.get_by_role("button", name="查看快照").click()
            expect(sub.locator(".sub-result .table-block")).to_be_visible(timeout=20_000)
            record("订阅运行 + 快照表返回", True, "")
            shot(page, "09-subscriptions")

            # 10. 纠偏治理
            page.click('[data-view="governance"]')
            expect(page.locator("#view-governance")).to_be_visible()
            expect(page.locator("#approval-panel")).to_be_visible()
            expect(page.locator("#rules-list")).not_to_contain_text("加载中", timeout=20_000)
            record("治理页加载规则/审批台", True, "")
            shot(page, "10-governance")

            # 11. 移动端：抽屉与无横向溢出
            mobile = browser.new_page(viewport={"width": 390, "height": 844}, locale="zh-CN")
            mobile.goto(f"{args.base}/console/", wait_until="networkidle")
            expect(mobile.locator("#conn-badge")).to_have_text("在线", timeout=15_000)
            shot(mobile, "11-mobile")
            mobile.click("#inspector-toggle")
            expect(mobile.locator("body")).to_have_class(re.compile("inspector-open"))
            mobile.wait_for_timeout(300)
            shot(mobile, "11b-mobile-inspector")
            mobile.click("#inspector-close")
            expect(mobile.locator("body")).not_to_have_class(re.compile("inspector-open"))
            mobile.wait_for_timeout(350)
            overflow = mobile.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            record("移动端抽屉与无横向滚动", overflow <= 1, f"overflow={overflow}px")
            mobile.close()

            record("浏览器控制台无 error", not console_errors, "; ".join(console_errors[:3]))
        except Exception as exc:  # noqa: BLE001 - 验证脚本需要保留完整现场
            record("执行异常", False, f"{type(exc).__name__}: {exc}")
            with contextlib.suppress(Exception):
                shot(page, "99-failure")
        finally:
            browser.close()

    summary = {
        "base": args.base,
        "ran_at": datetime.now(UTC).isoformat(),
        "checks": checks,
        "console_errors": console_errors,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [c for c in checks if not c["ok"]]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
