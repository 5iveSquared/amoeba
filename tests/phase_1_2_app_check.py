from pathlib import Path

from playwright.sync_api import expect, sync_playwright


SCREENSHOT = Path(__file__).resolve().parent / "command-bridge-home.png"


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1100})
        page = context.new_page()

        page.goto("http://localhost:3000")
        page.wait_for_load_state("networkidle")
        page.evaluate("localStorage.removeItem('amoeba.actual.v1')")
        page.reload()
        page.wait_for_load_state("networkidle")

        expect(page.get_by_role("heading", name="Captain's Briefing")).to_be_visible()
        expect(page.get_by_text("Crew Status")).to_be_visible()
        expect(page.locator("select[aria-label='Business switcher']")).to_contain_text("All Companies")

        page.goto("http://localhost:3000/customers/cust_sarah")
        expect(page.get_by_role("heading", name="Sarah Chen")).to_be_visible()
        expect(page.get_by_text("Customer Details")).to_be_visible()

        page.goto("http://localhost:3000/orders/ord_table")
        expect(page.get_by_role("heading", name="ORD-1042")).to_be_visible()
        expect(page.get_by_text("Order Details")).to_be_visible()

        page.goto("http://localhost:3000/invoices/inv_consulting")
        expect(page.get_by_role("heading", name="INV-2201")).to_be_visible()
        expect(page.get_by_text("Invoice Details")).to_be_visible()

        page.goto("http://localhost:3000/accounting/txn_lumber")
        expect(page.get_by_role("heading", name="Expense")).to_be_visible()
        expect(page.get_by_text("Transaction Details")).to_be_visible()

        page.goto("http://localhost:3000/documents/doc_receipt")
        expect(page.get_by_role("heading", name="Walnut lumber receipt")).to_be_visible()
        expect(page.get_by_text("Document Details")).to_be_visible()

        page.goto("http://localhost:3000/approvals/appr_seed_publish")
        expect(page.get_by_role("heading", name="Publish Driftline homepage")).to_be_visible()
        expect(page.get_by_text("Approval Details")).to_be_visible()

        page.goto("http://localhost:3000/dashboard")
        expect(page.get_by_role("heading", name="Dashboard")).to_be_visible()

        page.get_by_role("button", name="Continue workflow").click()
        expect(page).to_have_url("http://localhost:3000/invoices")
        expect(page.get_by_text("INV-2202").first).to_be_visible()

        page.get_by_role("button", name="INV-2202").click()
        expect(page.get_by_text("Invoice Details")).to_be_visible()

        page.get_by_role("button", name="Create payment link").first.click()
        expect(page.get_by_text("Stripe link ready").first).to_be_visible()

        page.get_by_role("button", name="Mark paid").click()
        expect(page).to_have_url("http://localhost:3000/approvals")
        expect(page.get_by_text("Mark INV-2202 as paid").first).to_be_visible()

        page.get_by_role("button", name="Approve").first.click()
        expect(page.get_by_text("Approval approved").first).to_be_visible()

        page.get_by_role("button", name="Invoices").click()
        expect(page).to_have_url("http://localhost:3000/invoices")
        expect(page.get_by_text("Paid").first).to_be_visible()

        page.get_by_role("button", name="Audit Logs").click()
        expect(page).to_have_url("http://localhost:3000/audit-logs")
        expect(page.get_by_text("Approval approved").first).to_be_visible()

        page.goto("http://localhost:3000/accounting")
        expect(page.get_by_role("heading", name="Accounting")).to_be_visible()

        page.goto("http://localhost:3000")
        page.wait_for_timeout(2800)
        page.mouse.move(900, 120)
        page.screenshot(path=str(SCREENSHOT), full_page=True)
        browser.close()

    print(f"Verified Command Bridge home and dashboard Phase 1/2 flow. Screenshot: {SCREENSHOT}")


if __name__ == "__main__":
    main()
