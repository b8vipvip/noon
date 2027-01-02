"""Real Chromium acceptance against a loopback API and disposable database.

Run with PYTHONPATH=backend python frontend/test_dashboard_browser.py.
No Noon accounts, production tokens, external requests or production data are used.
"""
import os
import json
import socket
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

TOKEN = "browser-fixture-admin-token"
INDEX = Path(__file__).resolve().with_name("index.html")


def seed(request):
    def post(path, payload=None, headers=None):
        response = request.post("/api/v1/" + path, data=payload, headers=headers)
        assert response.ok, f"{path}: {response.status} {response.text()}"
        return response.json()

    product = post("products", {
        "sku": "BROWSER-TRACE-SKU", "name": "Browser trace fixture",
        "pbarcode": "BROWSER-TRACE-BAR", "length_cm": 20, "width_cm": 20,
        "height_cm": 2, "weight_kg": 0.18,
    })
    post("products", {"sku": "BROWSER-ALTERNATE-SKU", "name": "Alternate browser fixture"})
    post("fbn/warehouse-snapshots", {
        "snapshot_ref": "BROWSER-FBN-SNAPSHOT", "country": "sa",
        "as_of": "2026-12-29T10:00:00Z", "source_ref": "browser fixture snapshot",
        "lines": [{"product_id": product["id"], "on_hand_quantity": 10,
                   "reserved_quantity": 1, "damaged_quantity": 1}],
    })
    supplier = post("suppliers", {"name": "Browser fixture supplier", "country": "China"})
    post(f"suppliers/{supplier['id']}/qualification", {
        "qualification_status": "approved",
        "evidence": {
            "business_registration_ref": "DOC:business-registration",
            "vat_or_tax_registration_ref": "DOC:tax-registration",
            "formal_quote_ref": "DOC:formal-quote",
            "sample_approval_ref": "DOC:sample-approval",
            "product_spec_ref": "DOC:product-spec",
            "origin_evidence_ref": "DOC:origin-evidence",
        },
    })
    order = post("purchase-orders", {
        "order_no": "BROWSER-TRACE-PO", "supplier_id": supplier["id"],
        "currency": "CNY", "lines": [{"product_id": product["id"], "quantity": 10,
                                     "unit_cost": "12.00"}],
    })
    order_id, po_line = order["id"], order["lines"][0]["id"]
    post(f"purchase-orders/{order_id}/approve")
    post(f"purchase-orders/{order_id}/receive",
         {"lines": [{"purchase_order_line_id": po_line, "quantity": 8}]},
         {"Idempotency-Key": "BROWSER-TRACE-RECEIPT"})
    post(f"purchase-orders/{order_id}/landed-cost-allocations", {
        "allocation_ref": "BROWSER-TRACE-COST", "shipping_cost": "16.00",
        "customs_cost": "4.00", "handling_cost": "0.00",
        "lines": [{"purchase_order_line_id": po_line, "quantity": 5}],
    })
    plan = post("fbn/inbound-plans", {
        "plan_no": "BROWSER-TRACE-PLAN", "country": "sa",
        "lines": [{"product_id": product["id"], "quantity": 6}],
    })
    for idx, qty in enumerate((2, 4), 1):
        post(f"fbn/inbound-plans/{plan['id']}/procurement-sources", {
            "source_ref": f"BROWSER-SOURCE-{idx}",
            "lines": [{"inbound_plan_line_id": plan["lines"][0]["id"],
                       "purchase_order_line_id": po_line, "quantity": qty}],
        })
    return plan["id"]


def verify_browser(base, plan_id, playwright):
    browser = playwright.chromium.launch()
    try:
        context = browser.new_context(viewport={"width": 1440, "height": 900},
                                      reduced_motion="reduce")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(base + "/") else route.abort())
        page.goto(base)
        expect(page.locator("#login")).to_be_visible()
        expect(page.locator("#app")).to_be_hidden()
        page.locator("#token").fill("invalid-fixture-token")
        page.locator("#loginBtn").click()
        expect(page.locator("#loginMsg")).to_contain_text("令牌无效")
        expect(page.locator("#app")).to_be_hidden()
        page.evaluate("sessionStorage.setItem('noon_admin_token', 'expired-fixture-token')")
        page.reload()
        expect(page.locator("#loginMsg")).to_contain_text("令牌无效")
        expect(page.locator("#app")).to_be_hidden()
        assert page.evaluate("sessionStorage.getItem('noon_admin_token')") is None
        page.locator("#token").fill(TOKEN)
        page.locator("#loginBtn").click()
        expect(page.locator("#app")).to_be_visible()
        expect(page.locator("#login")).to_be_hidden()
        # Supplier RFQ and textile quote workflow: real UI -> isolated test API.
        page.locator('nav a[href="#supplySection"]').click()
        expect(page.locator("#rfqSupplier option").nth(1)).to_be_attached()
        page.locator("#rfqSupplier").select_option(label="Browser fixture supplier")
        page.locator("#rfqProduct").select_option(label="BROWSER-TRACE-SKU · Browser trace fixture")
        page.locator("#rfqNumber").fill("RFQ-BROWSER-20270101")
        page.locator("#rfqChannel").select_option("email")
        page.locator("#rfqContactName").fill("Amina Sales")
        page.locator("#rfqRecipient").fill("sales@supplier.example")
        page.locator("#rfqSubject").fill("Shemagh textile RFQ")
        page.locator("#rfqSourceUrl").fill("https://supplier.example/rfq")
        page.locator("#rfqAttachmentRefs").fill("https://supplier.example/catalogue.pdf")
        page.locator("#rfqNotes").fill("Request 10/30/50/100 pcs and sample.")
        page.locator("#rfqSave").click()
        expect(page.locator("#rfqRecords")).to_contain_text("RFQ-BROWSER-20270101")
        expect(page.locator("#rfqRecords")).to_contain_text("Browser fixture supplier")
        expect(page.locator("#rfqRecords a").first).to_have_attribute("href", "https://supplier.example/catalogue.pdf")
        rfq_row = page.locator("#rfqRecords .task").first
        rfq_row.locator("select").select_option("sent")
        rfq_row.locator(".rfq-followup-notes").fill("Sent RFQ; awaiting MOQ and sample quote.")
        rfq_row.get_by_role("button", name="保存状态/跟进").click()
        expect(rfq_row).to_contain_text("已发送")
        expect(rfq_row).to_contain_text("Amina Sales")
        expect(rfq_row).to_contain_text("awaiting MOQ and sample quote.")
        expect(rfq_row).to_contain_text("最近跟进")

        page.locator("#quoteSupplier").select_option(label="Browser fixture supplier")
        page.locator("#quoteProduct").select_option(label="BROWSER-TRACE-SKU · Browser trace fixture")
        page.locator("#quoteRfq").select_option(label="RFQ-BROWSER-20270101 · Browser fixture supplier · sent")
        page.locator("#quoteNumber").fill("QUOTE-BROWSER-TEXTILE-01")
        page.locator("#quoteCurrency").select_option("CNY")
        page.locator("#quoteUnitCost").fill("32.50")
        page.locator("#quoteMoq").fill("10")
        page.locator("#quoteLeadTime").fill("14")
        page.locator("#quoteFiber").fill("100% cotton")
        page.locator("#quoteGsm").fill("115")
        page.locator("#quoteYarn").fill("40s x 40s")
        page.locator("#quoteWeave").fill("plain weave, brushed")
        page.locator("#quoteDimensions").fill("55 x 55 in")
        page.locator("#quoteOrigin").select_option("CN")
        page.locator("#quotePackLength").fill("28")
        page.locator("#quotePackWidth").fill("22")
        page.locator("#quotePackHeight").fill("2")
        page.locator("#quotePackWeight").fill("0.35")
        page.locator("#quoteTestReports").fill("https://supplier.example/cotton-test.pdf")
        page.locator("#quoteSave").click()
        expect(page.locator("#quoteComparison")).to_contain_text("100% cotton")
        expect(page.locator("#quoteComparison")).to_contain_text("plain weave, brushed")
        expect(page.locator("#quoteComparison")).to_contain_text("RFQ-BROWSER-20270101")
        expect(page.locator("#quoteComparison")).to_contain_text("55 x 55 in")
        expect(page.locator("#tierQuote option").nth(1)).to_be_attached()
        tier_option = page.locator("#tierQuote option").nth(1).get_attribute("value")
        assert tier_option
        page.locator("#tierQuote").select_option(tier_option)
        page.locator("#tierQty").fill("10")
        page.locator("#tierCost").fill("32.50")
        page.locator("#tierIncoterm").select_option(label="DAP")
        page.locator("#tierPlace").fill("Riyadh, Saudi Arabia")
        page.locator("#tierShipping").fill("35")
        page.locator("#tierSample").fill("10")
        page.locator("#tierPackaging").fill("1.5")
        page.locator("#tierLeadTime").fill("14")
        page.locator("#tierValidUntil").fill("2027-12-31")
        page.locator("#tierPayment").fill("30% deposit, balance before shipment")
        page.locator("#tierSave").click()
        expect(page.locator("#tierRecords")).to_contain_text("≥ 10 件")
        expect(page.locator("#tierRecords")).to_contain_text("DAP")
        # Task pricing analysis defaults VAT by market currency, while preserving
        # Task pricing analysis defaults VAT by market currency, while preserving
        # a user-entered override when the market is changed afterwards.
        page.locator("#taskType").select_option("pricing_analysis")
        expect(page.locator("#taskVatRate")).to_have_value("15")
        page.locator("#taskCurrency").select_option("AED")
        expect(page.locator("#taskVatRate")).to_have_value("5")
        page.locator("#taskVatRate").fill("7")
        page.locator("#taskCurrency").select_option("SAR")
        expect(page.locator("#taskVatRate")).to_have_value("7")
        # Global China Directship has a separate net-payout calculator and must not
        # reuse FBN VAT/referral/storage assumptions.
        expect(page.locator("#globalChinaWorkbench")).to_contain_text("Noon Global China Directship")
        page.locator("#globalChinaCalculate").click()
        expect(page.locator("#globalChinaResult")).to_contain_text("请先选择")
        # KSA FBN fee estimation must use the current API and an explicit
        # Seller Lab-confirmed size tier; it must never infer packaging class.
        page.locator("#profitCountry").select_option("sa")
        page.locator("#profitPrice").fill("100")
        page.locator("#ksaFbnEstimate").click()
        expect(page.locator("#ksaFbnFeeResult")).to_contain_text("必须先选择 Seller Lab 确认的尺寸等级")
        page.locator("#ksaFbnSizeTier").select_option("standard_parcel")
        page.locator("#ksaFbnPhysicalWeight").fill("0.18")
        page.locator("#ksaFbnLength").fill("30")
        page.locator("#ksaFbnWidth").fill("20")
        page.locator("#ksaFbnHeight").fill("2")
        page.locator("#ksaFbnEstimate").click()
        expect(page.locator("#ksaFbnFeeResult")).to_contain_text("SAR 36.62 / 件")
        expect(page.locator("#profitReferral")).to_have_value("27")
        expect(page.locator("#profitFulfilment")).to_have_value("9.50")
        expect(page.locator("#profitStorage")).to_have_value("0.12")
        page.locator("#profitPrice").fill("25")
        page.locator("#ksaFbnEstimate").click()
        expect(page.locator("#ksaFbnFeeResult")).to_contain_text("exactly SAR 25")
        expect(page.locator("#globalChinaSku option[value=BROWSER-TRACE-SKU]")).to_have_count(1)
        page.locator("#globalChinaSku").select_option("BROWSER-TRACE-SKU")
        page.locator("#globalChinaProductCost").fill("28")
        page.locator("#globalChinaTargetProfit").fill("20")
        page.locator("#globalChinaDomesticShipping").fill("3")
        page.locator("#globalChinaOtherReserve").fill("2")
        page.locator("#globalChinaFx").fill("7.2")
        page.locator("#globalChinaWeight").fill("0.25")
        page.locator("#globalChinaLength").fill("30")
        page.locator("#globalChinaWidth").fill("25")
        page.locator("#globalChinaHeight").fill("2")
        page.locator("#globalChinaCalculate").click()
        expect(page.locator("#globalChinaResult")).to_contain_text("USD 7.36")
        expect(page.locator("#globalChinaResult")).to_contain_text("计费重量 0.30kg")
        expect(page.locator("#globalChinaResult")).to_contain_text("BROWSER-TRACE-SKU")
        page.locator("#globalChinaTargetProfit").fill("21")
        expect(page.locator("#globalChinaResult")).not_to_contain_text("USD 7.36")
        expect(page.locator("#globalChinaResult")).to_contain_text("重新计算")
        page.locator("#globalChinaCalculate").click()
        expect(page.locator("#globalChinaResult")).to_contain_text("USD 7.50")
        # A delayed response for a previous assumption must never overwrite the new state.
        page.evaluate("""() => {
          window.__transferOriginalFetch = window.fetch.bind(window);
          window.fetch = (url, options) => String(url).includes("/global-china-transfer-price/calculate")
            ? new Promise(resolve => {
                window.__transferPayload = JSON.parse(options.body);
                window.__transferResolve = resolve;
              })
            : window.__transferOriginalFetch(url, options);
        }""")
        page.locator("#globalChinaCalculate").click()
        expect(page.locator("#globalChinaCalculate")).to_be_disabled()
        assert page.evaluate("window.__transferPayload.product_cost_cny") == "28"
        assert page.evaluate("window.__transferPayload.cny_per_usd") == "7.2"
        page.locator("#globalChinaSku").select_option("BROWSER-ALTERNATE-SKU")
        expect(page.locator("#globalChinaProductCost")).to_have_value("")
        expect(page.locator("#globalChinaWeight")).to_have_value("")
        expect(page.locator("#globalChinaFx")).to_have_value("7.2")
        expect(page.locator("#globalChinaResult")).to_contain_text("SKU 已变更")
        expect(page.locator("#globalChinaCalculate")).to_be_enabled()
        page.evaluate("""async () => {
          window.__transferResolve(new Response(JSON.stringify({sku:"BROWSER-TRACE-SKU"}), {
            status: 200, headers: {"Content-Type":"application/json"}
          }));
          await new Promise(resolve => setTimeout(resolve, 0));
          window.fetch = window.__transferOriginalFetch;
        }""")
        expect(page.locator("#globalChinaResult")).to_contain_text("SKU 已变更")
        page.locator("#globalChinaCalculate").click()
        expect(page.locator("#globalChinaResult")).to_contain_text("有效的商品成本")
        # Supplier leads can be recorded with provenance notes, and formal quotes
        # are compared only within the same currency.
        expect(page.locator("#supplierDirectory")).to_contain_text("Browser fixture supplier")
        page.locator("#supplierName").fill("Browser fixture lead supplier")
        page.locator("#supplierCountry").fill("China")
        page.locator("#supplierWebsite").fill("https://example.test/supplier")
        page.locator("#supplierNotes").fill("LEAD_ONLY; public listing only; not approved for purchase.")
        page.locator("#supplierCreate").click()
        expect(page.locator("#supplierDirectory")).to_contain_text("Browser fixture lead supplier")
        expect(page.locator("#supplierDirectory")).to_contain_text("LEAD_ONLY")

        # The qualification console must reject incomplete evidence, then save a
        # complete evidence set through the authenticated API without using prod data.
        page.locator("#qualificationSupplier").select_option(label="Browser fixture lead supplier · 待尽调")
        page.locator("#qualificationStatus").select_option("approved")
        page.locator("#qualificationBusinessRef").fill("DOC:business-registration")
        page.locator("#qualificationSave").click()
        expect(page.locator("#qualificationMessage")).to_contain_text("税务登记/VAT 证明")
        page.locator("#qualificationTaxRef").fill("DOC:tax-registration")
        page.locator("#qualificationQuoteRef").fill("DOC:formal-quote")
        page.locator("#qualificationSampleRef").fill("DOC:sample-approval")
        page.locator("#qualificationSpecRef").fill("DOC:product-spec")
        page.locator("#qualificationOriginRef").fill("DOC:origin-evidence")
        page.locator("#qualificationNotes").fill("Browser fixture evidence verified.")
        page.locator("#qualificationSave").click()
        expect(page.locator("#qualificationMessage")).to_contain_text("已通过审核")
        expect(page.locator("#supplierDirectory")).to_contain_text("已通过审核")

        page.locator("#supplierLeadTarget").select_option(label="Browser fixture lead supplier")
        page.locator("#supplierLeadWebsite").fill("https://example.test/verified-contact")
        page.locator("#supplierLeadNotes").fill("Official contact verified in browser fixture.")
        page.locator("#supplierLeadSave").click()
        expect(page.locator("#supplierLeadMessage")).to_contain_text("已通过审核")
        expect(page.locator("#supplierDirectory")).to_contain_text("Official contact verified in browser fixture.")

        page.locator("#quoteSupplier").select_option(label="Browser fixture supplier")
        page.locator("#quoteProduct").select_option(label="BROWSER-TRACE-SKU · Browser trace fixture")
        page.locator("#quoteNumber").fill("Q-BROWSER-CNY")
        page.locator("#quoteCurrency").select_option("CNY")
        page.locator("#quoteUnitCost").fill("12.00")
        page.locator("#quoteMoq").fill("10")
        page.locator("#quoteLeadTime").fill("14")
        page.locator("#quoteNotes").fill("Written quote fixture; freight excluded.")
        page.locator("#quoteSave").click()
        expect(page.locator("#quoteMessage")).to_contain_text("正式报价已保存")
        expect(page.locator("#quoteComparison")).to_contain_text("Q-BROWSER-CNY")

        page.locator("#quoteNumber").fill("Q-BROWSER-USD")
        page.locator("#quoteCurrency").select_option("USD")
        page.locator("#quoteUnitCost").fill("4.20")
        page.locator("#quoteMoq").fill("5")
        page.locator("#quoteLeadTime").fill("12")
        page.locator("#quoteNotes").fill("USD quote fixture; freight excluded.")
        page.locator("#quoteSave").click()
        expect(page.locator("#quoteComparison")).to_contain_text("CNY 报价")
        expect(page.locator("#quoteComparison")).to_contain_text("USD 报价")
        expect(page.locator("#quoteComparison")).to_contain_text("Q-BROWSER-CNY")
        expect(page.locator("#quoteComparison")).to_contain_text("Q-BROWSER-USD")
        expect(page.locator("#quoteComparison")).to_contain_text("Different currencies are deliberately not converted")
        # FBN readiness must not infer failure from an empty FBP/FBPI partner-warehouse directory.
        page.route("**/api/v1/noon/test-connection", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"authenticated":true,"identity_verified":true,"project_code":"FIXTURE"}'
        ))
        page.route("**/api/v1/noon/warehouses/list", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"warehouses":[],"pages":1,"has_more":false,"next_token":null}'
        ))
        def category_schema(route):
            category = route.request.post_data_json.get("category_code")
            attributes = [
                {"attribute_code": "product_title", "attribute_type": "ATTRIBUTE_TYPE_TEXT", "is_mandatory": True},
                {"attribute_code": "department", "attribute_type": "ATTRIBUTE_TYPE_SELECT", "is_mandatory": True,
                 "attribute_options": ["men", "unisex", "adult_unisex"]},
                {"attribute_code": "colour_family", "attribute_type": "ATTRIBUTE_TYPE_SELECT", "is_mandatory": False,
                 "attribute_options": ["white", "red"]},
                {"attribute_code": "country_of_origin", "attribute_type": "ATTRIBUTE_TYPE_SELECT", "is_mandatory": False,
                 "attribute_options": ["china", "india"]},
            ]
            if category == "apparel-traditional_wear-shemagh":
                attributes.extend([
                    {"attribute_code": "material", "attribute_type": "ATTRIBUTE_TYPE_SELECT", "is_mandatory": False,
                     "attribute_options": ["cotton", "polyester"]},
                    {"attribute_code": "weave_type", "attribute_type": "ATTRIBUTE_TYPE_SELECT", "is_mandatory": False,
                     "attribute_options": ["woven", "knitted"]},
                ])
            else:
                attributes[1]["attribute_options"] = ["adult_unisex", "women"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"category_code": category, "attributes": attributes}))
        page.route("**/api/v1/noon/content/category-attributes", category_schema)
        page.locator("#noonFbnPreflight").click()
        expect(page.locator("#noonFbnPreflightMsg")).to_contain_text("Noon Service Account 身份认证成功")
        expect(page.locator("#noonFbnPreflightMsg")).to_contain_text("Partner 仓库目录当前返回 0 条")
        expect(page.locator("#noonFbnPreflightMsg")).to_contain_text("不影响 FBN 仓库判断")
        expect(page.locator("#noonFbnPreflightMsg")).to_contain_text("FBN 使用 Noon 履约仓")
        expect(page.locator("#noonFbnPreflightMsg")).not_to_contain_text("KSA FBN 仓库授权尚未确认")
        expect(page.locator("#noonFbnPreflight")).to_be_enabled()
        # The product draft must use the currently selected Noon category schema,
        # and may not proceed with stale or unverified option lists.
        page.locator("#contentProductCreate").click()
        expect(page.locator("#contentProductMsg")).to_contain_text("请先点击")
        page.locator("#contentCategoryCheck").click()
        expect(page.locator("#contentDepartment option[value='adult_unisex']")).to_have_count(1)
        expect(page.locator("#contentMaterial option[value='cotton']")).to_have_count(1)
        expect(page.locator("#contentColour option[value='white']")).to_have_count(1)
        expect(page.locator("#contentOrigin option[value='china']")).to_have_count(1)
        expect(page.locator("#contentWeaveType option[value='woven']")).to_have_count(1)
        page.locator("#contentCategory").select_option("apparel-traditional_wear-ghatra")
        page.locator("#contentProductCreate").click()
        expect(page.locator("#contentProductMsg")).to_contain_text("当前所选类目的官方选项")
        page.locator("#contentCategoryCheck").click()
        expect(page.locator("#contentCategoryAttrs")).to_contain_text("apparel-traditional_wear-ghatra")
        expect(page.locator("#contentDepartment option[value='adult_unisex']")).to_have_count(1)
        expect(page.locator("#contentDepartment option[value='men']")).to_have_count(0)
        expect(page.locator("#contentMaterial option")).to_have_count(1)
        expect(page.locator("#contentWeaveType option")).to_have_count(1)
        expect(page.locator("#contentOrigin option[value='china']")).to_have_count(1)
        page.unroute_all()
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(base + "/") else route.abort())
        expect(page.locator("#fbnPlans")).to_contain_text("BROWSER-TRACE-PLAN")
        # A late response for an older filter must not append stale rows after a newer refresh.
        page.evaluate("""() => {
          window.__queueResolvers = [];
          window.__queueOriginalFetch = window.fetch.bind(window);
          window.fetch = (url, options) => String(url).includes("/api/v1/fbn/warehouse-snapshot-exceptions")
            ? new Promise(resolve => window.__queueResolvers.push(resolve))
            : window.__queueOriginalFetch(url, options);
          loadFbnSnapshotExceptionQueue(true);
          $("fbnQueueCountry").value = "sa";
          loadFbnSnapshotExceptionQueue(true);
        }""")
        expect(page.locator("#fbnQueueItems")).to_be_empty()
        page.evaluate("""async () => {
          const payload = sku => ({
            items: [{
              snapshot_id: 1, snapshot_ref: "QUEUE-FIXTURE", country: "sa",
              snapshot_as_of: "2026-12-30T00:00:00Z", product_id: 1, sku,
              exception_type: "on_hand_decreased", review_status: "reviewed",
              work_status: "resolved", latest_outcome: "corrected_at_source",
              resolution_ref: "QUEUE-FIXTURE-REF", evidence_ref: null, notes: "fixture",
              reviewed_at: "2026-12-30T00:00:00Z", review_event_count: 1, review_history: []
            }],
            summary: {total: 1, open: 0, resolved: 1, unreviewed: 0},
            next_cursor: null, has_more: false, page_size: 200, summary_scope: "page"
          });
          const response = value => new Response(JSON.stringify(value), {
            status: 200, headers: {"Content-Type": "application/json"}
          });
          window.__queueResolvers[0](response(payload("STALE-QUEUE-RESULT")));
          await new Promise(resolve => setTimeout(resolve, 0));
          window.__queueResolvers[1](response(payload("LATEST-QUEUE-RESULT")));
        }""")
        expect(page.locator("#fbnQueueItems")).to_contain_text("LATEST-QUEUE-RESULT")
        expect(page.locator("#fbnQueueItems")).not_to_contain_text("STALE-QUEUE-RESULT")
        expect(page.locator("#fbnQueueRefresh")).to_be_enabled()
        page.evaluate("window.fetch = window.__queueOriginalFetch; delete window.__queueOriginalFetch; delete window.__queueResolvers")
        # Invalid input cancels an older in-flight request; its stale finally
        # handler must not leave the queue controls permanently disabled.
        page.evaluate("""() => {
          window.__invalidQueueResolvers = [];
          window.__queueOriginalFetch = window.fetch.bind(window);
          window.fetch = (url, options) => String(url).includes("/api/v1/fbn/warehouse-snapshot-exceptions")
            ? new Promise(resolve => window.__invalidQueueResolvers.push(resolve))
            : window.__queueOriginalFetch(url, options);
          $("fbnQueueSku").value = "VALID-SKU";
          loadFbnSnapshotExceptionQueue(true);
          $("fbnQueueSku").value = "X".repeat(129);
          loadFbnSnapshotExceptionQueue(true);
        }""")
        expect(page.locator("#fbnQueueMsg")).to_contain_text("SKU 编码不能超过 128 个字符")
        expect(page.locator("#fbnQueueRefresh")).to_be_enabled()
        expect(page.locator("#fbnQueueLoadMore")).to_be_enabled()
        page.evaluate("""async () => {
          const stale = {items: [], summary: {}, next_cursor: null, has_more: false};
          window.__invalidQueueResolvers[0](new Response(JSON.stringify(stale), {
            status: 200, headers: {"Content-Type": "application/json"}
          }));
          await new Promise(resolve => setTimeout(resolve, 0));
        }""")
        expect(page.locator("#fbnQueueMsg")).to_contain_text("SKU 编码不能超过 128 个字符")
        page.evaluate("window.fetch = window.__queueOriginalFetch; delete window.__queueOriginalFetch; delete window.__invalidQueueResolvers")
        page.locator(".sidebar nav a[href='#fbnInboundWorkbench']").click()
        assert page.evaluate("location.hash") == "#fbnInboundWorkbench"
        button = page.get_by_role("button", name="采购 → GRN 追溯")
        panel = page.locator(".trace-panel")
        expect(panel).to_be_hidden()
        path = f"**/api/v1/fbn/inbound-plans/{plan_id}/procurement-grn-trace"
        def unavailable(route):
            route.fulfill(status=503, body="fixture retry")
        page.route(path, unavailable)
        button.click()
        expect(panel).to_contain_text("追溯读取失败")
        expect(button).to_be_enabled()
        page.unroute(path, unavailable)
        button.click()
        expect(panel).to_contain_text("SKU 采购 → FBN → GRN 数量追溯")
        expect(panel).to_contain_text("BROWSER-TRACE-SKU")
        for label, value in (("计划入仓", "6"), ("采购映射", "6"),
                             ("采购已收货", "8"), ("已分摊入仓成本", "5")):
            cell = panel.locator(".grn-summary-cell").filter(has_text=label)
            expect(cell.locator("strong")).to_have_text(value)
        # This transcript is generated by the real API, not intercepted fixture JSON.
        expect(panel.get_by_text("采购来源 BROWSER-TRACE-PO", exact=False)).to_have_count(2)
        # Noon report download action is stable across repeated status refreshes.
        page.route("**/api/v1/noon/reports/exports", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='[{"id":1,"export_code":"EXP-BROWSER-001","export_category_code":"SALES","params":{},"export_status":"PROCESSING","created_at":"2026-12-30T00:00:00Z","updated_at":"2026-12-30T00:00:00Z"}]'
        ))
        page.route("**/api/v1/noon/reports/exports/EXP-BROWSER-001/refresh", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"export_code":"EXP-BROWSER-001","export_category_code":"SALES","export_status":"COMPLETED","download_url":"https://cdn.example.test/report.csv?signature=opaque","updated_at":"2026-12-30T00:01:00Z"}'
        ))
        page.evaluate("refreshNoonExports()")
        export_row = page.locator("#noonExports .task").filter(has_text="EXP-BROWSER-001")
        refresh_export = export_row.get_by_role("button", name="查询状态")
        refresh_export.click()
        expect(export_row.get_by_role("link", name="下载 Noon 报表")).to_have_count(1)
        refresh_export.click()
        expect(export_row.get_by_role("link", name="下载 Noon 报表")).to_have_count(1)
        expect(export_row.get_by_role("link", name="下载 Noon 报表")).to_have_attribute(
            "href", "https://cdn.example.test/report.csv?signature=opaque"
        )
        # Two synchronous handler invocations must enqueue only one real Noon export request.
        creation_requests = []
        def create_export_once(route):
            if route.request.method == "POST":
                creation_requests.append(route.request.post_data_json)
                route.fulfill(status=201, content_type="application/json", body=json.dumps({
                    "id": 2, "export_code": "EXP-BROWSER-CREATE-001",
                    "export_category_code": "SALES", "export_status": "REQUESTED",
                }))
            else:
                route.fallback()
        page.route("**/api/v1/noon/reports/exports", create_export_once)
        page.evaluate("""() => {
          noonReportCategoriesCache = [{export_category_code: "SALES", params: {fields: {}}}];
          renderNoonReportCategories();
        }""")
        page.locator("#noonReportCategory").select_option("SALES")
        page.locator("#noonReportParams").fill("{}")
        page.evaluate("""() => {
          window.noonConfirmCount = 0;
          window.confirm = () => { window.noonConfirmCount += 1; return true; };
          const handler = document.querySelector("#createNoonReport").onclick;
          handler();
          handler();
        }""")
        expect(page.locator("#noonReportCategoryInfo")).to_contain_text("Noon 已接受导出任务")
        expect(page.locator("#createNoonReport")).to_be_enabled()
        assert len(creation_requests) == 1, creation_requests
        assert page.evaluate("window.noonConfirmCount") == 1
        page.unroute("**/api/v1/noon/reports/exports", create_export_once)

        # Preparing the FBN report parameters is local-only and must not submit an export.
        page.evaluate("""() => {
          noonReportCategoriesCache = [{
            export_category_code: "fbn_inventory_fbninventorydetailreport",
            params: {fields: {close_date: {required: true}, country: {required: true}}}
          }];
          renderNoonReportCategories();
        }""")
        # Explicit fixture date avoids depending on the CI runner calendar day.
        page.locator("#fbnReportCloseDate").fill("2026-12-29")
        page.locator("#fbnReportCountry").select_option("sa")
        page.locator("#prepareFbnInventoryExport").click()
        expect(page.locator("#noonReportCategory")).to_have_value("fbn_inventory_fbninventorydetailreport")
        assert json.loads(page.locator("#noonReportParams").input_value()) == {"close_date": "2026-12-29", "country": "sa"}
        expect(page.locator("#noonReportCategoryInfo")).to_contain_text("尚未向 Noon 提交")
        # Preview a Noon FBN inventory CSV through the authenticated API.
        page.locator("#fbnReportCloseDate").fill("2026-12-29")
        page.locator("#fbnReportCountry").select_option("sa")
        page.locator("#fbnReportFile").set_input_files({
            "name": "synthetic-fbn-inventory.csv",
            "mimeType": "text/csv",
            "buffer": (
                b"close_date,sku,psku_canonical,warehouse_code,country,warehouse_type,inventory_type,qty\n"
                b"2026-12-29,BROWSER-FBN-REPORT-SKU,BROWSER-TRACE-SKU,JED1,sa,fbn,Saleable live,7\n"
                b"2026-12-29,NOON-UNMAPPED-1,UNKNOWN-PSKU,JED1,sa,fbn,Researching,2\n"
            ),
        })
        page.locator("#previewFbnInventoryReport").click()
        expect(page.locator("#fbnInventoryReportPreview")).to_contain_text("校验通过")
        expect(page.locator("#fbnInventoryReportPreview")).to_contain_text("saleable live=7")
        expect(page.locator("#fbnInventoryReportPreview")).to_contain_text("未导入或修改库存")
        page.locator("#stageFbnInventoryReport").click()
        expect(page.locator("#fbnInventoryReportPreview")).to_contain_text("原始报表已安全暂存")
        expect(page.locator("#fbnInventoryReportPreview")).to_contain_text("库存未导入、未修改")
        page.locator("#refreshFbnStagedReports").click()
        expect(page.locator("#fbnStagedReportSelect")).to_contain_text("synthetic-fbn-inventory.csv")
        staged_ref = page.locator("#fbnStagedReportSelect option").nth(1).get_attribute("value")
        assert staged_ref
        page.locator("#fbnStagedReportSelect").select_option(staged_ref)
        page.locator("#reconcileFbnStagedReport").click()
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("来源完整性：verified")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("unmapped=1")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("同日库存快照：BROWSER-FBN-SNAPSHOT")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("available 报表 7 / 快照 8 / 差异 -1")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("未映射库存类型：researching")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("未修改库存、采购单")
        page.locator("#loadFbnStagedPreview").click()
        expect(page.locator("#fbnStagedPreviewRows")).to_contain_text("BROWSER-FBN-REPORT-SKU")

        # Deterministic out-of-order responses, without sleeps or real Noon calls.
        # Even switching back to the same ref must invalidate the old request.
        page.evaluate("""() => {
          const originalFetch = window.fetch;
          const deferred = [];
          window.fetch = (url, ...args) => {
            if (String(url).includes("/fbn-inventory/stages/") &&
                /\\/preview\\?|\\/reconciliation$/.test(String(url))) {
              return new Promise(resolve => deferred.push(resolve));
            }
            return originalFetch(url, ...args);
          };
          const select = document.querySelector("#fbnStagedReportSelect");
          const originalRef = select.value;
          const oldPreview = loadFbnStagedPreview(0);
          const oldReconciliation = document.querySelector("#reconcileFbnStagedReport").onclick();
          select.add(new Option("Other report", "TEST-OTHER"));
          select.value = "TEST-OTHER";
          select.dispatchEvent(new Event("change"));
          select.value = originalRef;
          select.dispatchEvent(new Event("change"));
          const newPreview = loadFbnStagedPreview(0);
          const newReconciliation = document.querySelector("#reconcileFbnStagedReport").onclick();
          window.fbnFinishNew = async () => {
            deferred[2](new Response(JSON.stringify({
              country:"sa",close_date:"2026-12-29",row_count:1,offset:0,returned:1,
              next_offset:null,has_more:false,source_sha256:"new-hash",
              preview_rows:[{sku:"CURRENT-REPORT"}]
            })));
            deferred[3](new Response(JSON.stringify({
              country:"sa",close_date:"2026-12-29",row_count:1,unique_noon_sku_count:1,
              source_integrity:"CURRENT-VERIFIED",mapping_counts:{matched_by_psku:1},
              mapping_coverage_percent:100,qty_by_inventory_type:{},mapping_rule:"test",
              sku_mappings:[],snapshot_comparison:{status:"no_snapshot"}
            })));
            await Promise.all([newPreview,newReconciliation]);
          };
          window.fbnFinishOld = async () => {
            deferred[0](new Response(JSON.stringify({
              country:"ae",close_date:"2026-12-28",row_count:1,offset:0,returned:1,
              next_offset:null,has_more:false,source_sha256:"old-hash",
              preview_rows:[{sku:"STALE-REPORT"}]
            })));
            deferred[1](new Response(JSON.stringify({detail:"STALE-ERROR"}),{status:409}));
            await Promise.all([oldPreview,oldReconciliation]);
            window.fetch = originalFetch;
          };
        }""")
        page.evaluate("window.fbnFinishNew()")
        expect(page.locator("#fbnStagedPreviewRows")).to_contain_text("CURRENT-REPORT")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("CURRENT-VERIFIED")
        page.evaluate("window.fbnFinishOld()")
        expect(page.locator("#fbnStagedPreviewRows")).to_contain_text("CURRENT-REPORT")
        expect(page.locator("#fbnStagedPreviewRows")).not_to_contain_text("STALE-REPORT")
        expect(page.locator("#fbnStagedReportReconciliation")).to_contain_text("CURRENT-VERIFIED")
        expect(page.locator("#fbnStagedReportReconciliation")).not_to_contain_text("STALE-ERROR")

        # Refresh clears the report selection, previous result and pagination.
        page.locator("#refreshFbnStagedReports").click()
        expect(page.locator("#fbnStagedReportSelect")).to_contain_text("synthetic-fbn-inventory.csv")
        expect(page.locator("#fbnStagedReportSelect")).to_have_value("")
        expect(page.locator("#fbnStagedPreviewPageStatus")).to_contain_text("尚未读取原始明细")
        expect(page.locator("#loadFbnStagedPreview")).to_be_disabled()
        expect(page.locator("#prevFbnStagedPreview")).to_be_disabled()
        expect(page.locator("#nextFbnStagedPreview")).to_be_disabled()
        expect(page.locator("#reconcileFbnStagedReport")).to_be_disabled()
        expect(page.locator("#fbnStagedReportReconciliation")).not_to_contain_text("CURRENT-VERIFIED")
        assert not errors, errors
        page.unroute_all()

        page.reload()
        expect(page.locator("#login")).to_be_hidden()
        expect(page.locator("#app")).to_be_visible()
        expect(page.locator("#fbnPlans")).to_contain_text("BROWSER-TRACE-PLAN")
        page.set_viewport_size({"width": 390, "height": 844})
        button.click()
        expect(panel).to_contain_text("BROWSER-TRACE-SKU")
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), "trace panel overflows on mobile"
        assert not errors, errors
        print("Chromium: login, stale session, navigation, retry, live trace quantities, mobile trace layout passed")
        context.close()
    finally:
        browser.close()


def main():
    with TemporaryDirectory(prefix="noon-browser-") as tmp:
        # Set environment before importing app so no development or production database is used.
        os.environ.update(ENVIRONMENT="production", DATABASE_URL=f"sqlite:///{tmp}/browser.db",
                          ADMIN_TOKEN=TOKEN, WORKER_TOKEN="browser-fixture-worker-token",
                          NOON_DATA_DIR=f"{tmp}/data")
        import uvicorn
        from fastapi.responses import FileResponse
        from app.main import app

        @app.get("/", include_in_schema=False)
        def dashboard():
            return FileResponse(INDEX)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            port = listener.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 20
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        raise RuntimeError("loopback test API did not start")
                    time.sleep(0.05)
                with sync_playwright() as playwright:
                    request = playwright.request.new_context(base_url=base, extra_http_headers={
                        "Authorization": f"Bearer {TOKEN}"
                    })
                    try:
                        plan_id = seed(request)
                    finally:
                        request.dispose()
                    verify_browser(base, plan_id, playwright)
            finally:
                server.should_exit = True
                thread.join(timeout=20)
                assert not thread.is_alive(), "test server failed to shut down"


if __name__ == "__main__":
    main()
