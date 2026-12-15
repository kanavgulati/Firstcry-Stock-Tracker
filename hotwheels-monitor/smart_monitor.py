
import os
import re
import json
import time
import logging
import argparse
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from playwright.sync_api import sync_playwright

PINCODE = "110034"
CATEGORY_URL = "https://www.firstcry.com/hotwheels/5/0/113"

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "smart_state.json"
DISCOVERY_FILE = BASE_DIR / "discovered_products.json"

DELAY = 3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

# Approved castings.
# Set verified_mrp only after checking printed MRP
# or manufacturer-confirmed Indian MRP.

VERIFIED_PRODUCTS = {
    "25045161": {
        "title": "Nissan Skyline GT-R BNR34 Black",
        "series": "HW J-Imports",
        "verified_mrp": None,
        "url": "https://www.firstcry.com/hot-wheels/hot-wheels-nissan-skyline-gt-rbnr34-die-cast-car-from-hw-j-importss-series-199-250-black/25045161/product-detail"
    },
    "25045658": {
        "title": "Mazda RX-3 Turquoise",
        "series": "HW Compact Kings",
        "verified_mrp": None,
        "url": "https://www.firstcry.com/hot-wheels/hot-wheels-mazda-rx-3-hw-compact-kings-series-die-cast-model-turquoise/25045658/product-detail"
    }
}


def load_json(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )
    temp.replace(path)


def product_id(url):
    match = re.search(
        r"/(\d+)/product-detail",
        urlparse(url).path
    )
    return match.group(1) if match else None


def discover_products(page):
    products = {}

    page.goto(
        CATEGORY_URL,
        wait_until="domcontentloaded",
        timeout=60000
    )

    page.wait_for_timeout(3000)

    # Load additional visible catalogue items.
    for _ in range(5):
        page.evaluate(
            "window.scrollTo(0, document.body.scrollHeight)"
        )
        page.wait_for_timeout(1500)

    links = page.locator(
        'a[href*="/product-detail"]'
    ).evaluate_all(
        "(elements) => elements.map(e => e.href)"
    )

    for link in links:
        url = urljoin(CATEGORY_URL, link)

        if urlparse(url).hostname != "www.firstcry.com":
            continue

        if "/hot-wheels/" not in url.lower():
            continue

        pid = product_id(url)

        if pid:
            products[pid] = {
                "url": url.split("?")[0]
            }

    logging.info(
        "Discovered %s unique product IDs",
        len(products)
    )

    return products


def visible(locator):
    return [
        el for el in locator.all()
        if el.is_visible()
    ]


def submit_pincode(page):
    fields = visible(
        page.locator("input.pin_in")
    )

    if fields:
        fields[0].fill(PINCODE)

        buttons = visible(
            page.locator("#pinSubmit")
        )

        if buttons:
            buttons[0].click()
        else:
            fields[0].press("Enter")

        page.wait_for_timeout(3000)

    fields = visible(
        page.locator("input.changepincode")
    )

    if fields:
        field = fields[0]

        if field.input_value() != PINCODE:
            field.fill(PINCODE)

            buttons = visible(
                page.locator(".changepin")
            )

            if buttons:
                buttons[0].click()
                page.wait_for_timeout(3000)
            else:
                return False

        return field.input_value() == PINCODE

    return False


def inspect_product(page, pid, url):
    result = {
        "status": "unknown",
        "price": None,
        "listed_mrp": None,
        "delivery": None,
        "url": url
    }

    try:
        response = page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=60000
        )

        if not response or response.status != 200:
            return result

        page.wait_for_timeout(3000)

        if product_id(page.url) != pid:
            return result

        pin_confirmed = submit_pincode(page)

        cart_buttons = visible(
            page.locator(".add_to_cart")
        )

        active_cart = any(
            button.is_enabled()
            and button.get_attribute("aria-disabled") != "true"
            and "ADD TO CART" in button.inner_text().upper()
            for button in cart_buttons
        )

        notify_buttons = visible(
            page.get_by_text(
                "NOTIFY ME",
                exact=True
            )
        )

        if notify_buttons and not active_cart:
            result["status"] = "out_of_stock"
            return result

        if not pin_confirmed or not active_cart:
            return result

        if notify_buttons:
            return result

        delivery_elements = visible(
            page.locator("p.charges")
        )

        delivery = next(
            (
                el.inner_text().strip()
                for el in delivery_elements
                if "get it by" in el.inner_text().lower()
            ),
            None
        )

        if not delivery:
            return result

        prices = visible(
            page.locator(
                ".mProdprice .prod-price[data-price]"
            )
        )

        mrps = visible(
            page.locator(".mProdprice del")
        )

        if len(prices) != 1 or len(mrps) != 1:
            return result

        price = Decimal(
            prices[0].get_attribute("data-price")
        )

        mrp_text = re.sub(
            r"[^\d.]",
            "",
            mrps[0].inner_text()
        )

        mrp = Decimal(mrp_text)

        if price <= 0 or mrp <= 0:
            return result

        result.update({
            "status": "available",
            "price": str(price),
            "listed_mrp": str(mrp),
            "delivery": delivery
        })

        return result

    except Exception as error:
        logging.warning(
            "Product %s check failed: %s",
            pid,
            type(error).__name__
        )
        return result


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        logging.error("Telegram credentials missing")
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=15
        )

        return (
            response.status_code == 200
            and response.json().get("ok") is True
        )

    except Exception:
        logging.error("Telegram delivery failed")
        return False


def monitor(live=False):
    state = load_json(STATE_FILE)
    discovered = load_json(DISCOVERY_FILE)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        page = browser.new_page(
            viewport={"width": 1440, "height": 1000}
        )

        try:
            found = discover_products(page)

            for pid, details in found.items():
                if pid not in discovered:
                    discovered[pid] = details
                    logging.info(
                        "New catalogue ID: %s", pid
                    )

            save_json(DISCOVERY_FILE, discovered)

        except Exception:
            logging.warning(
                "Catalogue discovery failed"
            )

        for pid, product in VERIFIED_PRODUCTS.items():

            result = inspect_product(
                page,
                pid,
                product["url"]
            )

            logging.info(
                "%s: %s",
                product["title"],
                json.dumps(result)
            )

            if result["status"] == "unknown":
                time.sleep(DELAY)
                continue

            previous = state.get(pid, {})

            if result["status"] == "out_of_stock":
                if live:
                    state[pid] = {
                        "status": "out_of_stock",
                        "notified": False
                    }
                    save_json(STATE_FILE, state)

                time.sleep(DELAY)
                continue

            verified_mrp = product["verified_mrp"]

            eligible = (
                verified_mrp is not None
                and Decimal(result["price"])
                <= Decimal(str(verified_mrp))
                and Decimal(result["price"])
                <= Decimal(result["listed_mrp"])
            )

            if not eligible:
                logging.info(
                    "Skipped: MRP unverified or price too high"
                )
                time.sleep(DELAY)
                continue

            if not previous.get("notified", False):

                event = (
                    "RESTOCK"
                    if previous.get("status") == "out_of_stock"
                    else "AVAILABLE"
                )

                message = (
                    f"HOT WHEELS {event}\n\n"
                    f"{product['title']}\n"
                    f"Series: {product['series']}\n"
                    f"Store: FirstCry\n"
                    f"Price: Rs. {result['price']}\n"
                    f"Verified MRP: Rs. {verified_mrp}\n"
                    f"PIN: {PINCODE}\n"
                    f"Delivery: {result['delivery']}\n"
                    f"Shipping: Not verified\n"
                    f"Product ID: {pid}\n\n"
                    f"{product['url']}"
                )

                if live:
                    if send_telegram(message):
                        state[pid] = {
                            "status": "available",
                            "notified": True
                        }
                        save_json(STATE_FILE, state)
                else:
                    logging.info(
                        "DRY RUN ALERT:\n%s", message
                    )

            time.sleep(DELAY)

        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable real Telegram stock alerts"
    )

    args = parser.parse_args()
    monitor(live=args.live)
