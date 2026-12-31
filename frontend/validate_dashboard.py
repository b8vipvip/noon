from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DASHBOARD = ROOT / "index.html"


class DashboardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.anchor_targets: list[str] = []
        self.inline_scripts: list[str] = []
        self._in_script = False
        self._script_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag.lower() == "a" and values.get("href", "").startswith("#"):
            self.anchor_targets.append(values["href"][1:])
        if tag.lower() == "script" and not values.get("src"):
            self._in_script = True
            self._script_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            self.inline_scripts.append("".join(self._script_parts))
            self._in_script = False
            self._script_parts = []


def main() -> int:
    source = DASHBOARD.read_text(encoding="utf-8")
    parser = DashboardParser()
    parser.feed(source)
    parser.close()

    duplicates = sorted(key for key, count in Counter(parser.ids).items() if count > 1)
    if duplicates:
        raise SystemExit("Duplicate HTML id attributes: " + ", ".join(duplicates))
    required_snapshot_review_ids = {
        "snapshotReviewCountry", "snapshotReviewSelect", "snapshotReviewRefresh",
        "snapshotReviewMsg", "snapshotReviewList", "fbnQueueCountry",
        "fbnQueueStatus", "fbnQueueType", "fbnQueueRefresh", "fbnQueueSummary", "fbnQueueMsg", "fbnQueueItems", "fbnQueueLoadMore"
    }
    required_snapshot_import_ids = {
        "snapshotImportRef", "snapshotImportCountry", "snapshotImportAsOf",
        "snapshotImportSource", "snapshotImportLines", "snapshotImportNotes",
        "snapshotImportSubmit", "snapshotImportExample", "snapshotImportMsg"
    }
    missing_snapshot_import_ids = sorted(required_snapshot_import_ids - set(parser.ids))
    if missing_snapshot_import_ids:
        raise SystemExit(
            "Snapshot import workbench is missing controls: " + ", ".join(missing_snapshot_import_ids)
        )
    for required_behavior in (
        "SKU 未登记", "同一快照每个 SKU 只能出现一次",
        "报表时间必须是有效的 ISO 8601 时间", "不可变历史记录", "缺失值不能自动当作 0"
    ):
        if required_behavior not in source:
            raise SystemExit("Snapshot import workbench is missing validation: " + required_behavior)
    required_workflow_ids = {
        "supplierName", "productSku", "poSupplier", "profitPrice", "profitPurchase",
        "profitResult", "fbnPlanNo", "snapshotImportSubmit"
    }
    missing_workflow_ids = sorted(required_workflow_ids - set(parser.ids))
    if missing_workflow_ids:
        raise SystemExit("Guided commerce workflow controls are missing: " + ", ".join(missing_workflow_ids))
    for required_visual in (
        "supply-cards", "profit-workspace", "profit-result-panel",
        "fbn-timeline", "UNIT ECONOMICS", "PRODUCT & SOURCING"
    ):
        if required_visual not in source:
            raise SystemExit("Guided commerce workflow presentation is missing: " + required_visual)
    required_live_summary_ids = {"productReadinessSummary", "fbnStatusSummary"}
    missing_live_summary_ids = sorted(required_live_summary_ids - set(parser.ids))
    if missing_live_summary_ids:
        raise SystemExit("Live operations summary containers are missing: " + ", ".join(missing_live_summary_ids))
    for required_visual in ("mini-metrics", "renderMiniMetrics", "productReadinessSummary", "fbnStatusSummary"):
        if required_visual not in source:
            raise SystemExit("Live operations summary rendering is missing: " + required_visual)
    required_task_center_ids = {"taskStatusSummary", "taskTitle", "taskType", "taskPayloadFields", "createBtn"}
    missing_task_center_ids = sorted(required_task_center_ids - set(parser.ids))
    if missing_task_center_ids:
        raise SystemExit("Operations task center controls are missing: " + ", ".join(missing_task_center_ids))
    for required_visual in ("task-composer", "task-presets", "initTaskComposer", "data-task-title", "Worker 正在处理"):
        if required_visual not in source:
            raise SystemExit("Guided operations task center is missing: " + required_visual)
    for required_behavior in (
        "collectTaskPayload", "renderTaskPayloadFields", "TASK_PAYLOAD_FIELDS",
        "taskSellingPrice", "taskProductTitle", "taskEvidence",
        "任务已登记并等待人工审批", "查看 Worker 执行结果"
    ):
        if required_behavior not in source:
            raise SystemExit("Worker task payload mapping is missing: " + required_behavior)
    required_grn_ids = {"grnPlanSelect", "grnLoad", "grnPlanSummary", "grnReconciliationForm", "grnSubmit", "grnMsg", "grnReconciliationResult"}
    missing_grn_ids = sorted(required_grn_ids - set(parser.ids))
    if missing_grn_ids:
        raise SystemExit("FBN GRN reconciliation controls are missing: " + ", ".join(missing_grn_ids))
    for required_behavior in (
        "loadGrnReconciliation", "/grn-reconciliation", "/grn-unidentified-resolutions",
        "每个 SKU 的接收、拒收、未识别数量之和必须等于计划数量",
        "原始提交只读", "不会自动更新 Noon 库存"
    ):
        if required_behavior not in source:
            raise SystemExit("FBN GRN reconciliation workflow is missing: " + required_behavior)
    required_noon_fbn_preflight_ids = {"noonFbnPreflight", "noonFbnPreflightMsg"}
    missing_noon_fbn_preflight_ids = sorted(required_noon_fbn_preflight_ids - set(parser.ids))
    if missing_noon_fbn_preflight_ids:
        raise SystemExit("Noon FBN live readiness preflight controls are missing: " + ", ".join(missing_noon_fbn_preflight_ids))
    for required_behavior in (
        "noonFbnPreflight", "/api/v1/noon/test-connection",
        "/api/v1/noon/warehouses/list", "/api/v1/noon/content/category-attributes",
        "Partner 仓库目录当前返回 0 条", "不影响 FBN 仓库判断",
        "FBN 使用 Noon 履约仓"
    ):
        if required_behavior not in source:
            raise SystemExit("Noon FBN live readiness preflight is missing: " + required_behavior)
    required_workspace_ids = {
        "overviewMetrics", "accountSection", "taskSection", "supplySection",
        "profitWorkbench", "fbnInboundWorkbench", "reportWorkbench", "activitySection"
    }
    missing_workspace_ids = sorted(required_workspace_ids - set(parser.ids))
    if missing_workspace_ids:
        raise SystemExit("Workspace navigation targets are missing: " + ", ".join(missing_workspace_ids))
    missing_navigation_targets = sorted(set(parser.anchor_targets) - set(parser.ids))
    if missing_navigation_targets:
        raise SystemExit("Workspace navigation links have no matching section: " + ", ".join(missing_navigation_targets))
    for required_visual in (
        "AI Commerce Studio", "Royal Ghutrah · Brand Operations", "Your next move", "quick-actions", "initWorkspaceNavigation",
        "--green:#173d32", "grid-template-columns:252px minmax(0,1fr)"
    ):
        if required_visual not in source:
            raise SystemExit("Royal Ghutrah premium workspace styling is missing: " + required_visual)
    missing_snapshot_review_ids = sorted(required_snapshot_review_ids - set(parser.ids))
    if missing_snapshot_review_ids:
        raise SystemExit(
            "Snapshot review workbench is missing controls: " + ", ".join(missing_snapshot_review_ids)
        )
    for required_endpoint in (
        "/api/v1/fbn/warehouse-snapshots",
        "/api/v1/fbn/warehouse-snapshot-exceptions", "exception_type",
        "loadFbnSnapshotExceptionQueue", "review_history", "review_event_count",
        "/exceptions",
    ):
        if required_endpoint not in source:
            raise SystemExit("Snapshot review workbench is missing endpoint reference: " + required_endpoint)
    if not parser.inline_scripts:
        raise SystemExit("Dashboard must contain its application script")
    if "JSON.stringify({fields:Object.fromEntries(required)}" in source:
        raise SystemExit("Noon CreateExport params must be flat; do not nest fields under params.fields")

    node = shutil.which("node")
    if node:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as stream:
            stream.write("\n".join(parser.inline_scripts))
            stream.flush()
            result = subprocess.run([node, "--check", stream.name], text=True, capture_output=True)
        if result.returncode:
            raise SystemExit(result.stderr or result.stdout or "JavaScript syntax check failed")
        print("Dashboard HTML and inline JavaScript validation passed.")
    else:
        print("Dashboard HTML validation passed; JavaScript check skipped (Node.js unavailable).")
    print(f"Validated {len(parser.ids)} unique element IDs and {len(parser.inline_scripts)} inline script block(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
